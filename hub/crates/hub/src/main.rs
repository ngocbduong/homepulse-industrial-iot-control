//! HomePulse control hub: one process that owns the home's state, decides, and talks to devices, people and the cloud.
mod auth;
mod automation;
mod clock;
mod cloud;
mod demo;
mod error;
mod http;
mod kafka;
mod model;
mod mqtt;
mod policy;
mod security;
mod services;
mod store;
#[cfg(feature = "testkit")]
mod testkit;

use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;

use homepulse_rules::Timing;

use crate::automation::Hub;
use crate::http::App;
use crate::model::Event;
use crate::store::Store;

type Failure = Box<dyn std::error::Error>;

const OFFLINE_AFTER_S: i64 = 120;
/// Password hashing takes 16 MB each; this also bounds how many can run at once.
const BLOCKING_THREADS: usize = 32;

fn setting(name: &str) -> Option<String> {
    std::env::var(name).ok().filter(|value| !value.is_empty())
}

fn number<T: std::str::FromStr>(name: &str, default: T) -> Result<T, Failure> {
    setting(name).map_or(Ok(default), |text| text.parse().map_err(|_| format!("{name}: '{text}' is not valid").into()))
}

/// Runs `work` for ever. A failed pass is reported and must not end the loop; the next pass retries.
pub fn every(period: Duration, name: &'static str, work: impl Fn() -> error::Result<()> + Send + Sync + 'static) {
    let work = Arc::new(work);
    tokio::spawn(async move {
        let mut ticks = tokio::time::interval(period);
        ticks.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
        loop {
            ticks.tick().await;
            let work = work.clone();
            match tokio::task::spawn_blocking(move || work()).await {
                Ok(Ok(())) => {}
                Ok(Err(error)) => println!("[homepulse] {name}: {error}"),
                Err(panic) => println!("[homepulse] {name}: {panic}"),
            }
        }
    });
}

fn main() -> Result<(), Failure> {
    let mut runtime = tokio::runtime::Builder::new_multi_thread();
    runtime.enable_all().max_blocking_threads(BLOCKING_THREADS).build()?.block_on(run())
}

async fn run() -> Result<(), Failure> {
    let brokers = setting("HOMEPULSE_KAFKA_BROKERS");
    let store = Store::open(&setting("HOMEPULSE_DB").unwrap_or("data/homepulse.db".into()), brokers.is_some())
        .map_err(|error| error.to_string())?;
    let timing = Timing::real(number("HOMEPULSE_DWELL_S", 300.0)?, number("HOMEPULSE_HOLD_S", 300.0)?);
    let hub = Arc::new(Hub::new(store, timing));
    let link = Arc::new(mqtt::Link::default());
    let (realtime, _) = tokio::sync::broadcast::channel(http::REALTIME_BACKLOG);

    // Every change in the store goes to the browsers, and new commands go straight to the devices.
    let (to_browsers, to_devices) = (realtime.clone(), link.clone());
    hub.store.observe(move |change| {
        to_devices.on_store_change(&change);
        let _ = to_browsers.send(change.to_string().into()); // an error only means that nobody is watching
    });
    prepare(&hub).map_err(|error| error.to_string())?;

    let broker = setting("HOMEPULSE_MQTT_HOST")
        .map(|host| {
            let port = number("HOMEPULSE_MQTT_PORT", 1883)?;
            Ok::<_, Failure>(mqtt::Broker { host, port, tls_dir: setting("HOMEPULSE_MQTT_TLS_DIR") })
        })
        .transpose()?;
    if let Some(broker) = &broker {
        mqtt::start(&hub, &link, broker)?;
    }
    if let Some(brokers) = brokers {
        let home = setting("HOMEPULSE_HOME_ID").unwrap_or("home-01".into());
        tokio::spawn(kafka::publish_outbox(hub.clone(), kafka::Cloud { brokers, home }));
    }
    // The conformance tests jump minutes ahead at once. A timer that fires in between would see silent devices everywhere.
    if !cfg!(feature = "testkit") {
        start_timers(&hub);
    }

    let app = Arc::new(App {
        demo: demo::Runner::new(hub.clone()),
        hub: hub.clone(),
        link,
        security: security::SecurityMonitor::new(broker),
        limiter: auth::LoginLimiter::default(),
        realtime,
        cookie_secure: setting("HOMEPULSE_COOKIE_SECURE").as_deref() == Some("1"),
        offline_after_s: OFFLINE_AFTER_S,
    });
    let frontend = setting("HOMEPULSE_FRONTEND").unwrap_or("frontend".into());
    let service = http::router(app.clone(), &frontend).into_make_service_with_connect_info::<SocketAddr>();
    let listener = tokio::net::TcpListener::bind(setting("HOMEPULSE_LISTEN").unwrap_or("0.0.0.0:8000".into())).await?;
    println!("[homepulse] listening on {}", listener.local_addr()?);
    tokio::select! {
        served = axum::serve(listener, service) => served?,
        () = asked_to_stop() => {}
    }
    app.demo.stop();
    hub.store.close();
    Ok(())
}

fn prepare(hub: &Hub) -> error::Result<()> {
    let owner = setting("HOMEPULSE_OWNER_USER").unwrap_or("owner".into());
    auth::bootstrap_owner(&hub.store, &owner, setting("HOMEPULSE_OWNER_PASSWORD"))?;
    // The hub has just started, perhaps after a power cut. Who is home is not remembered: it is sensed again.
    automation::reset_home(hub)?;
    let message = "Hub started: the home is treated as empty until the sensor says otherwise";
    hub.store.add_event(&Event::new("hub_started", message))
}

fn start_timers(hub: &Arc<Hub>) {
    let timer = hub.clone();
    every(Duration::from_secs(1), "command expiry", move || services::expire_commands(&timer));
    let timer = hub.clone();
    every(Duration::from_secs(15), "offline scan", move || {
        services::scan_offline_devices(&timer, OFFLINE_AFTER_S)?;
        // Time alone changes the picture (dwell elapsed, nobody sensed any more), so automation also runs here.
        automation::run(&timer).map(drop)
    });
    let timer = hub.clone();
    every(Duration::from_secs(3600), "telemetry clean-up", move || {
        let deleted = services::purge_old_reports(&timer)?;
        if deleted > 0 {
            println!("[homepulse] removed {deleted} old telemetry reports");
        }
        Ok(())
    });
}

async fn asked_to_stop() {
    let interrupt = tokio::signal::ctrl_c();
    #[cfg(unix)]
    {
        use tokio::signal::unix::{SignalKind, signal};
        if let Ok(mut terminate) = signal(SignalKind::terminate()) {
            tokio::select! { _ = interrupt => {}, _ = terminate.recv() => {} }
            return;
        }
    }
    let _ = interrupt.await;
}
