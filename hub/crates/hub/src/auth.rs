//! Login and sessions for people: session cookie, role-based permissions. Devices do not speak HTTP at all.
//!
//! A handler that takes an [`Allowed`] argument cannot run without a login that holds the permission. One without it is
//! public by construction and easy to spot in review.
use std::collections::{HashMap, VecDeque};
use std::marker::PhantomData;
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant};

use axum::extract::FromRequestParts;
use axum::http::request::Parts;
use axum::http::{HeaderMap, StatusCode, header};
use base64::prelude::{BASE64_URL_SAFE_NO_PAD, Engine};
use chrono::{TimeDelta, Utc};
use sha2::{Digest, Sha256};

use crate::error::{Error, Result};
use crate::http::{App, blocking};
use crate::model::{Role, User};
use crate::policy::{Permission, allows};
use crate::store::Store;

const SESSION_COOKIE: &str = "hp_session";
const SESSION_TTL: TimeDelta = TimeDelta::hours(12);
const MIN_PASSWORD: usize = 10;
const MAX_LOGIN_FAILURES: usize = 5;
const LOGIN_WINDOW: Duration = Duration::from_secs(300);

// ---- passwords -------------------------------------------------------------------------------------------------------
fn scrypt(password: &str, salt: &[u8]) -> Result<[u8; 32]> {
    let mut digest = [0; 32];
    let params = scrypt::Params::new(14, 8, 1).map_err(|error| Error::Internal(error.to_string()))?;
    scrypt::scrypt(password.as_bytes(), salt, &params, &mut digest).map_err(|e| Error::Internal(e.to_string()))?;
    Ok(digest)
}

pub fn hash_password(password: &str) -> Result<String> {
    let salt = rand::random::<[u8; 16]>();
    Ok(format!("scrypt${}${}", hex::encode(salt), hex::encode(scrypt(password, &salt)?)))
}

pub fn verify_password(password: &str, stored: Option<&str>) -> Result<bool> {
    let known = stored.and_then(|text| {
        let mut parts = text.strip_prefix("scrypt$")?.split('$');
        Some((hex::decode(parts.next()?).ok()?, hex::decode(parts.next()?).ok()?))
    });
    // Hash even when the user does not exist, so response time does not reveal which usernames are real.
    let (salt, digest) = known.clone().unwrap_or_else(|| (vec![0; 16], vec![0; 32]));
    let candidate = scrypt(password, &salt)?;
    let difference = candidate.iter().zip(&digest).fold(0, |all, (a, b)| all | (a ^ b)); // no early exit
    Ok(known.is_some() && digest.len() == candidate.len() && difference == 0)
}

/// Creates the first account. There is no built-in default password (ETSI EN 303 645, provision 5.1).
pub fn bootstrap_owner(store: &Store, username: &str, password: Option<String>) -> Result<()> {
    if store.has_users()? {
        return Ok(());
    }
    let generated = password.is_none();
    let password = password.unwrap_or_else(|| BASE64_URL_SAFE_NO_PAD.encode(rand::random::<[u8; 12]>()));
    if password.chars().count() < MIN_PASSWORD {
        return Err(Error::Internal(format!("HOMEPULSE_OWNER_PASSWORD must be at least {MIN_PASSWORD} characters")));
    }
    store.add_user(username, &hash_password(&password)?, Role::Owner)?;
    if generated {
        println!("[homepulse] First run: created account '{username}' with password: {password}");
        println!("[homepulse] It is shown only this once. Set HOMEPULSE_OWNER_PASSWORD to choose your own.");
    }
    Ok(())
}

pub fn check_new_user(username: &str, password: &str) -> Result<()> {
    let allowed = |c: char| c.is_ascii_alphanumeric() || "_.-".contains(c);
    if !(3..=64).contains(&username.len()) || !username.chars().all(allowed) {
        return Err(Error::InvalidMessage("username: 3 to 64 letters, digits, '_', '.' or '-'".into()));
    }
    if !(MIN_PASSWORD..=256).contains(&password.chars().count()) {
        return Err(Error::InvalidMessage(format!("password: {MIN_PASSWORD} to 256 characters")));
    }
    Ok(())
}

/// Small in-memory brake on password guessing: N failures per (address, username) per window.
#[derive(Default)]
pub struct LoginLimiter(Mutex<HashMap<(String, String), VecDeque<Instant>>>);

impl LoginLimiter {
    fn with<T>(&self, address: &str, username: &str, act: impl FnOnce(&mut VecDeque<Instant>) -> T) -> T {
        let mut all = self.0.lock().unwrap_or_else(PoisonError::into_inner);
        for failures in all.values_mut() {
            while failures.front().is_some_and(|at| at.elapsed() > LOGIN_WINDOW) {
                failures.pop_front();
            }
        }
        all.retain(|_, failures| !failures.is_empty()); // guessing with ever new names must not grow this for ever
        act(all.entry((address.into(), username.to_lowercase())).or_default())
    }

    pub fn blocked(&self, address: &str, username: &str) -> bool {
        self.with(address, username, |failures| failures.len() >= MAX_LOGIN_FAILURES)
    }

    pub fn record_failure(&self, address: &str, username: &str) {
        self.with(address, username, |failures| failures.push_back(Instant::now()));
    }

    pub fn reset(&self, address: &str, username: &str) {
        self.with(address, username, VecDeque::clear);
    }
}

// ---- sessions --------------------------------------------------------------------------------------------------------
/// Only the hash is stored: a leaked database does not hand out working sessions.
fn token_hash(token: &str) -> String {
    hex::encode(Sha256::digest(token.as_bytes()))
}

/// Returns the value for the Set-Cookie header.
pub fn create_session(store: &Store, username: &str, encrypted: bool) -> Result<String> {
    let token = BASE64_URL_SAFE_NO_PAD.encode(rand::random::<[u8; 32]>());
    store.add_session(&token_hash(&token), username, Utc::now() + SESSION_TTL)?;
    let secure = if encrypted { "; Secure" } else { "" };
    let max_age = SESSION_TTL.num_seconds();
    Ok(format!("{SESSION_COOKIE}={token}; HttpOnly; Max-Age={max_age}; Path=/; SameSite=Strict{secure}"))
}

/// Returns the value for the Set-Cookie header.
pub fn end_session(store: &Store, headers: &HeaderMap) -> Result<String> {
    if let Some(token) = session_token(headers) {
        store.delete_session(&token_hash(token))?;
    }
    Ok(format!("{SESSION_COOKIE}=; HttpOnly; Max-Age=0; Path=/; SameSite=Strict"))
}

fn session_token(headers: &HeaderMap) -> Option<&str> {
    headers
        .get_all(header::COOKIE)
        .iter()
        .filter_map(|value| value.to_str().ok())
        .flat_map(|value| value.split(';'))
        .find_map(|pair| pair.trim().strip_prefix(SESSION_COOKIE)?.strip_prefix('='))
}

pub fn user_of(store: &Store, headers: &HeaderMap) -> Result<Option<User>> {
    session_token(headers).map_or(Ok(None), |token| store.session_user(&token_hash(token)))
}

// ---- permissions as argument types -----------------------------------------------------------------------------------
pub trait Grant: Send {
    const PERMISSION: Permission;
}

macro_rules! grants {
    ($($name:ident),+) => { $(
        pub struct $name;
        impl Grant for $name { const PERMISSION: Permission = Permission::$name; }
    )+ };
}
grants!(StateRead, CommandSend, MaintenanceRun, UserManage, DrillRun);

/// The logged-in caller, who is known to hold permission `P`.
pub struct Allowed<P> {
    pub user: User,
    permission: PhantomData<P>,
}

impl<P: Grant> FromRequestParts<Arc<App>> for Allowed<P> {
    type Rejection = Error;

    async fn from_request_parts(parts: &mut Parts, app: &Arc<App>) -> Result<Self> {
        let headers = parts.headers.clone();
        let user = blocking(app, move |app| user_of(&app.hub.store, &headers))
            .await?
            .ok_or(Error::Http(StatusCode::UNAUTHORIZED, "login required"))?;
        if !allows(user.role, P::PERMISSION) {
            return Err(Error::NotAllowed(format!("your role ({}) may not do this", user.role.as_str())));
        }
        Ok(Self { user, permission: PhantomData })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn passwords_made_by_the_python_hub_still_open_the_door() {
        // hashlib.scrypt(b"owner-test-password", salt=bytes(range(16)), n=2**14, r=8, p=1, dklen=32)
        let stored = include_str!("../tests/python_password_hash.txt").trim();
        assert!(verify_password("owner-test-password", Some(stored)).expect("scrypt"));
        assert!(!verify_password("owner-test-passwore", Some(stored)).expect("scrypt"));
    }

    #[test]
    fn nonsense_in_the_database_is_a_wrong_password_not_an_open_door() {
        for stored in [None, Some(""), Some("scrypt$$"), Some("scrypt$00$"), Some("plain$00$00"), Some("scrypt$zz$zz")]
        {
            assert!(!verify_password("", stored).expect("scrypt"), "{stored:?}");
        }
    }
}
