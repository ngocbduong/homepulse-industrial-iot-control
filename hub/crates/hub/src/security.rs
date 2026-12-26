//! Security observations for the 3D view: what the hub can honestly say about each link.
//!
//! Nothing here is assumed. The broker's status is *measured* by the probes below, which do what an intruder on the
//! network would do first: connect without an identity and try to use a device's command topic. The probes never use the
//! hub's own certificate: they must see the broker the way a stranger does.
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use rumqttc::tokio_rustls::rustls::client::danger::{HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier};
use rumqttc::tokio_rustls::rustls::pki_types::{CertificateDer, ServerName, UnixTime};
use rumqttc::tokio_rustls::rustls::{DigitallySignedStruct, Error as TlsError, SignatureScheme};
use rumqttc::{
    AsyncClient, ConnectionError, Event as Mqtt, Incoming, MqttOptions, QoS, SubscribeReasonCode, TlsConfiguration,
    Transport,
};
use serde_json::{Value, json};

use crate::error::Result;
use crate::model::{Event, Severity};
use crate::mqtt::{Broker, tls_builder};
use crate::store::Store;

struct Verdict {
    outcome: &'static str,
    detail: String,
}

fn verdict(outcome: &'static str, detail: impl Into<String>) -> Verdict {
    Verdict { outcome, detail: detail.into() }
}

/// One attack: subscribe here, send this there, and judge what comes back.
struct Attack {
    client_id: String,
    listen_on: String,
    send_to: String,
    payload: String,
    timeout: Duration,
    refused_by_acl: &'static str,
    silence: &'static str,
    judge: fn(&[u8], &str) -> Option<Verdict>,
}

/// A stranger can still speak TLS: it simply has no certificate to show, and does not care whose the broker shows.
#[derive(Debug)]
struct TrustsAnyone;

impl ServerCertVerifier for TrustsAnyone {
    fn verify_server_cert(
        &self,
        _: &CertificateDer<'_>,
        _: &[CertificateDer<'_>],
        _: &ServerName<'_>,
        _: &[u8],
        _: UnixTime,
    ) -> std::result::Result<ServerCertVerified, TlsError> {
        Ok(ServerCertVerified::assertion())
    }

    fn verify_tls12_signature(
        &self,
        _: &[u8],
        _: &CertificateDer<'_>,
        _: &DigitallySignedStruct,
    ) -> std::result::Result<HandshakeSignatureValid, TlsError> {
        Ok(HandshakeSignatureValid::assertion())
    }

    fn verify_tls13_signature(
        &self,
        _: &[u8],
        _: &CertificateDer<'_>,
        _: &DigitallySignedStruct,
    ) -> std::result::Result<HandshakeSignatureValid, TlsError> {
        Ok(HandshakeSignatureValid::assertion())
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        vec![
            SignatureScheme::ECDSA_NISTP256_SHA256,
            SignatureScheme::ECDSA_NISTP384_SHA384,
            SignatureScheme::ED25519,
            SignatureScheme::RSA_PSS_SHA256,
            SignatureScheme::RSA_PSS_SHA384,
            SignatureScheme::RSA_PSS_SHA512,
            SignatureScheme::RSA_PKCS1_SHA256,
        ]
    }
}

async fn attempt(broker: &Broker, attack: &Attack) -> Verdict {
    let mut options = MqttOptions::new(&attack.client_id, &broker.host, broker.port);
    options.set_keep_alive(Duration::from_secs(10));
    if broker.tls_dir.is_some() {
        let config = match tls_builder() {
            Ok(builder) => builder.dangerous().with_custom_certificate_verifier(Arc::new(TrustsAnyone)),
            Err(error) => return verdict("unreachable", format!("the hub cannot speak TLS ({error})")),
        };
        let config = config.with_no_client_auth();
        options.set_transport(Transport::tls_with_config(TlsConfiguration::Rustls(Arc::new(config))));
    }
    let (client, mut events) = AsyncClient::new(options, 10);
    loop {
        let sent = match events.poll().await {
            Ok(Mqtt::Incoming(Incoming::ConnAck(_))) => client.try_subscribe(&attack.listen_on, QoS::AtLeastOnce),
            Ok(Mqtt::Incoming(Incoming::SubAck(answer))) => {
                if answer.return_codes.contains(&SubscribeReasonCode::Failure) {
                    return verdict("blocked", attack.refused_by_acl);
                }
                client.try_publish(&attack.send_to, QoS::AtLeastOnce, false, attack.payload.clone())
            }
            Ok(Mqtt::Incoming(Incoming::Publish(message))) => match (attack.judge)(&message.payload, &attack.client_id)
            {
                Some(judged) => return judged,
                None => Ok(()),
            },
            Ok(_) => Ok(()),
            Err(ConnectionError::ConnectionRefused(code)) => {
                return verdict("blocked", format!("broker refused the anonymous connection ({code:?})"));
            }
            Err(error) => {
                let detail = format!("the broker closed the connection: no client certificate was presented ({error})");
                return verdict("blocked", detail);
            }
        };
        if let Err(error) = sent {
            return verdict("blocked", format!("the attack could not be sent ({error})"));
        }
    }
}

async fn run_stranger(broker: Option<&Broker>, attack: &Attack) -> Verdict {
    let Some(broker) = broker else {
        return verdict("unreachable", "HOMEPULSE_MQTT_HOST is not set, so the hub cannot reach a broker");
    };
    let address = format!("{}:{}", broker.host, broker.port);
    // First without any protocol: "nobody is listening" must never be reported as "the broker refused the intruder".
    match tokio::time::timeout(attack.timeout, tokio::net::TcpStream::connect(&address)).await {
        Ok(Ok(_)) => {}
        Ok(Err(error)) => return verdict("unreachable", format!("no MQTT listener at {address} ({error})")),
        Err(_) => return verdict("unreachable", format!("no MQTT listener at {address} (no answer)")),
    }
    let attempt = tokio::time::timeout(attack.timeout, attempt(broker, attack));
    attempt.await.unwrap_or_else(|_| verdict("blocked", attack.silence))
}

pub struct SecurityMonitor {
    broker: Option<Broker>,
    last_mqtt_probe: Mutex<Option<Value>>,
}

impl SecurityMonitor {
    pub fn new(broker: Option<Broker>) -> Self {
        Self { broker, last_mqtt_probe: Mutex::new(None) }
    }

    /// Connects without an identity, subscribes to a command topic and publishes to it. The topic belongs to a device id
    /// that does not exist, so no real device can react.
    /// Outcomes: "open" (message went through), "blocked" (broker refused), "unreachable" (nothing listening).
    pub async fn probe_anonymous(&self) -> Value {
        let id = format!("drill-{}", hex::encode(rand::random::<[u8; 4]>()));
        let topic = format!("homepulse/devices/{id}/commands");
        let attack = Attack {
            client_id: id,
            listen_on: topic.clone(),
            send_to: topic,
            payload: json!({ "id": "drill", "command": "on" }).to_string(),
            timeout: Duration::from_secs(3),
            refused_by_acl: "connected anonymously, but the ACL refused the command topic",
            silence: "no answer from broker within the time limit",
            judge: |_, _| {
                Some(verdict("open", "no credentials needed: connected, subscribed and injected a command message"))
            },
        };
        let Verdict { outcome, detail } = run_stranger(self.broker.as_ref(), &attack).await;
        json!({ "outcome": outcome, "detail": detail, "checkedAt": chrono::Utc::now().timestamp_millis() })
    }

    pub fn record_anonymous(&self, store: &Store, requested_by: &str, probe: Value) -> Result<Value> {
        self.last_mqtt_probe.lock().unwrap_or_else(PoisonError::into_inner).replace(probe.clone());
        let severity = if probe["outcome"] == "open" { Severity::Critical } else { Severity::Info };
        let outcome = probe["outcome"].as_str().unwrap_or_default().to_uppercase();
        let message = format!("Attack drill: anonymous MQTT command injection is {outcome}");
        let details = with_context(&probe, "mqtt-anonymous", requested_by);
        store.add_event(&Event::new("security_drill", message).severity(severity).details(details))?;
        Ok(probe)
    }

    /// Sends an out-of-range setting straight to a real device, bypassing the hub, and reports what happened.
    ///
    /// This is the supermarket-freezer attack in miniature: someone who reaches the control channel asks the device for a
    /// value no operator would choose. `setLevel 9` is outside the fan's 0..3 range, so a correct device must refuse and
    /// keep its state. Outcomes: "blocked" (never reached the device), "refused_by_device", "accepted", "unreachable".
    pub async fn probe_setpoint(&self, device_id: &str) -> Value {
        let id = format!("drill-{}", hex::encode(rand::random::<[u8; 6]>()));
        let attack = Attack {
            listen_on: format!("homepulse/devices/{device_id}/ack"),
            send_to: format!("homepulse/devices/{device_id}/commands"),
            payload: json!({ "id": id, "command": "setLevel", "level": 9 }).to_string(),
            client_id: id,
            timeout: Duration::from_secs(4),
            refused_by_acl: "the ACL refused access to the device's topics",
            silence: "the command never produced an answer from the device",
            judge: |payload, command_id| {
                let answer: Value = serde_json::from_slice(payload).ok()?;
                if answer["commandId"] != command_id {
                    return None;
                }
                Some(if answer["accepted"] == true {
                    verdict("accepted", "the device OBEYED an out-of-range setting sent without credentials")
                } else {
                    let reason = &answer["reason"];
                    verdict("refused_by_device", format!("the command reached the device, which refused it: {reason}"))
                })
            },
        };
        let Verdict { outcome, detail } = run_stranger(self.broker.as_ref(), &attack).await;
        json!({ "outcome": outcome, "detail": detail, "deviceId": device_id })
    }

    pub fn record_setpoint(&self, store: &Store, requested_by: &str, device_id: &str, probe: Value) -> Result<Value> {
        let severity = match probe["outcome"].as_str() {
            Some("accepted") => Severity::Critical,
            Some("refused_by_device") => Severity::Warning,
            _ => Severity::Info,
        };
        let outcome = probe["outcome"].as_str().unwrap_or_default().replace('_', " ").to_uppercase();
        let message = format!("Attack drill: out-of-range setting sent past the hub was {outcome}");
        let details = with_context(&probe, "setpoint-tamper", requested_by);
        let event = Event::new("security_drill", message).severity(severity).device(device_id).details(details);
        store.add_event(&event)?;
        Ok(probe)
    }

    pub fn posture(&self, client_encrypted: bool) -> Value {
        let probe = self.last_mqtt_probe.lock().unwrap_or_else(PoisonError::into_inner).clone();
        let tls = self.broker.as_ref().is_some_and(|broker| broker.tls_dir.is_some());
        let measured = probe.as_ref();
        let broker_status = match measured.and_then(|probe| probe["outcome"].as_str()) {
            Some("open") => "open",
            Some("blocked") => "protected",
            _ => "unknown",
        };
        let not_measured = json!("Not measured yet. Run the attack drill.");
        let broker_note = measured.map_or(&not_measured, |probe| &probe["detail"]);
        let choose = |yes: &'static str, no: &'static str, condition: bool| if condition { yes } else { no };
        json!({
            "links": [
                { "id": "client-hub", "from": "client", "to": "hub", "zone": "user",
                  "protocol": choose("HTTPS + WSS", "HTTP + WS", client_encrypted),
                  "identity": "login session (HttpOnly cookie), role-based permissions",
                  "encrypted": client_encrypted, "status": choose("protected", "weak", client_encrypted),
                  "note": choose("Encrypted.", "Login is enforced, but traffic is not encrypted. Put a TLS reverse proxy \
                                 in front before using this outside a trusted network.", client_encrypted) },
                { "id": "hub-broker", "from": "hub", "to": "broker", "zone": "hub",
                  "protocol": choose("MQTT over TLS", "MQTT", tls),
                  "identity": choose("certificate CN=hub; ACL: reads device reports, writes commands",
                                     "none towards the broker", tls),
                  "encrypted": tls, "status": broker_status, "note": broker_note },
                { "id": "broker-devices", "from": "broker", "to": "devices", "zone": "device",
                  "protocol": choose("MQTT over TLS, QoS 1", "MQTT QoS 1", tls),
                  "identity": choose("one certificate per device; ACL: each device only its own topics",
                                     "none: devices are not authenticated", tls),
                  "encrypted": tls, "status": broker_status, "note": broker_note },
            ],
            "mqttProbe": probe,
        })
    }
}

fn with_context(probe: &Value, drill: &str, requested_by: &str) -> Value {
    let mut details = probe.clone();
    details["drill"] = drill.into();
    details["requestedBy"] = requested_by.into();
    details
}
