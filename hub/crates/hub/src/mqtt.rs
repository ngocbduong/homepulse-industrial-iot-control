//! The hub's MQTT side: the only code that knows topics and payloads.
//!
//! [`handle`] takes a topic and a payload and returns what happened, without touching the network, so the whole inbound
//! path can be tested without a broker.
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, PoisonError, RwLock};
use std::time::Duration;

use rumqttc::tokio_rustls::rustls::crypto::aws_lc_rs;
use rumqttc::tokio_rustls::rustls::pki_types::{CertificateDer, PrivateKeyDer, pem::PemObject};
use rumqttc::tokio_rustls::rustls::{ClientConfig, ConfigBuilder, Error as TlsError, RootCertStore, WantsVerifier};
use rumqttc::{AsyncClient, Event, Incoming, MqttOptions, NetworkOptions, QoS, TlsConfiguration, Transport};
use serde::Deserialize;
use serde_json::Value;

use crate::automation::{self, Hub};
use crate::error::{Error, Result};
use crate::model::Command;
use crate::services::{self, Answer, Telemetry};

const DEVICE_TOPICS: [&str; 3] =
    ["homepulse/devices/+/telemetry", "homepulse/devices/+/ack", "homepulse/devices/+/status"];
const HEARTBEAT_TOPIC: &str = "homepulse/hub/heartbeat";
const RETRY_EVERY: Duration = Duration::from_secs(2);
/// Messages waiting to be handled. At five reports per two seconds this is minutes of backlog.
const INBOX: usize = 1_000;

#[derive(Clone, Debug)]
pub struct Broker {
    pub host: String,
    pub port: u16,
    /// Folder with ca.crt, client.crt and client.key; `None` for a plaintext broker.
    pub tls_dir: Option<String>,
}

// ---- inbound: device -> hub ------------------------------------------------------------------------------------------
#[derive(Deserialize)]
struct Status {
    online: bool,
}

/// Who sent a message is decided by its TOPIC: the broker's ACL only lets a device publish under its own id. What the
/// payload claims about its sender is never trusted on its own.
pub fn handle(hub: &Hub, topic: &str, payload: &[u8]) -> Result<Vec<Command>> {
    let mut parts = topic.split('/');
    let (Some("homepulse"), Some("devices"), Some(device_id), Some(kind), None) =
        (parts.next(), parts.next(), parts.next(), parts.next(), parts.next())
    else {
        return Err(Error::InvalidMessage("unexpected topic".into()));
    };
    match kind {
        "telemetry" => {
            let telemetry: Telemetry = serde_json::from_slice(payload)?;
            if telemetry.device_id != device_id {
                let claimed = telemetry.device_id.escape_debug().take(80).collect::<String>();
                return Err(Error::InvalidMessage(format!("{device_id} reported as {claimed}")));
            }
            services::ingest_telemetry(hub, &telemetry)?;
            automation::run(hub)
        }
        "ack" => services::acknowledge_command(hub, &serde_json::from_slice::<Answer>(payload)?, device_id),
        "status" => {
            let status: Status = serde_json::from_slice(payload)?;
            services::device_connection_changed(hub, device_id, status.online)?;
            Ok(vec![])
        }
        _ => Err(Error::InvalidMessage("unexpected message kind".into())),
    }
}

// ---- outbound: hub -> device -----------------------------------------------------------------------------------------
/// Something that carries messages: the broker connection, or a recorder in the tests.
pub trait Wire: Send + Sync {
    /// Returns false if the message could not be handed over.
    fn publish(&self, topic: &str, payload: String, qos: QoS) -> bool;
}

#[derive(Default)]
pub struct Link(RwLock<Option<Arc<dyn Wire>>>);

impl Link {
    pub fn attach(&self, wire: Option<Arc<dyn Wire>>) {
        *self.0.write().unwrap_or_else(PoisonError::into_inner) = wire;
    }

    fn publish(&self, topic: &str, payload: String, qos: QoS) -> bool {
        let wire = self.0.read().unwrap_or_else(PoisonError::into_inner).clone();
        wire.is_some_and(|wire| wire.publish(topic, payload, qos))
    }

    /// A command was just stored: send it now. (The periodic retry covers a lost first attempt.)
    pub fn on_store_change(&self, change: &Value) {
        if change["type"] == "command" {
            self.send_command(&change["command"]);
        }
    }

    fn send_command(&self, command: &Value) {
        if let Some(device_id) = command["device_id"].as_str() {
            self.publish(&format!("homepulse/devices/{device_id}/commands"), command.to_string(), QoS::AtLeastOnce);
        }
    }

    pub fn send_to_simulator(&self, device_id: &str, message: &Value) -> bool {
        self.publish(&format!("homepulse/devices/{device_id}/sim"), message.to_string(), QoS::AtLeastOnce)
    }
}

/// Commands still waiting for an answer. Expired ones are cancelled first and never returned.
pub fn wanted_commands(hub: &Hub) -> Result<Vec<Command>> {
    services::expire_commands(hub)?;
    hub.store.pending_commands()
}

fn retry_pass(hub: &Hub, link: &Link) -> Result<()> {
    for command in wanted_commands(hub)? {
        link.send_command(&serde_json::to_value(command)?);
    }
    // Publishing this proves the hub's own loop is alive, which a broker connection alone would not.
    link.publish(HEARTBEAT_TOPIC, "1".into(), QoS::AtMostOnce);
    Ok(())
}

// ---- connection ------------------------------------------------------------------------------------------------------
struct BrokerWire {
    client: AsyncClient,
    connected: AtomicBool,
}

impl Wire for BrokerWire {
    fn publish(&self, topic: &str, payload: String, qos: QoS) -> bool {
        // Nothing is queued while the broker is away: heartbeats and commands from the past help nobody.
        self.connected.load(Ordering::Relaxed) && self.client.try_publish(topic, qos, false, payload).is_ok()
    }
}

/// Also used by the attack drills, which must differ from the hub in who they are, not in how they speak TLS.
pub fn tls_builder() -> std::result::Result<ConfigBuilder<ClientConfig, WantsVerifier>, TlsError> {
    ClientConfig::builder_with_provider(Arc::new(aws_lc_rs::default_provider())).with_safe_default_protocol_versions()
}

/// The hub's identity towards the broker (CN=hub). The broker's certificate is checked against our own CA.
fn tls_with_identity(folder: &str) -> std::result::Result<ClientConfig, Box<dyn std::error::Error>> {
    let mut roots = RootCertStore::empty();
    for certificate in CertificateDer::pem_file_iter(format!("{folder}/ca.crt"))? {
        roots.add(certificate?)?;
    }
    let chain =
        CertificateDer::pem_file_iter(format!("{folder}/client.crt"))?.collect::<std::result::Result<_, _>>()?;
    let key = PrivateKeyDer::from_pem_file(format!("{folder}/client.key"))?;
    Ok(tls_builder()?.with_root_certificates(roots).with_client_auth_cert(chain, key)?)
}

/// Starts the connection, the worker that handles what arrives, and the periodic retry.
pub fn start(hub: &Arc<Hub>, link: &Arc<Link>, broker: &Broker) -> std::result::Result<(), Box<dyn std::error::Error>> {
    let mut options = MqttOptions::new("homepulse-hub", &broker.host, broker.port);
    options.set_keep_alive(Duration::from_secs(30));
    if let Some(folder) = &broker.tls_dir {
        let config = tls_with_identity(folder).map_err(|error| format!("hub identity in {folder}: {error}"))?;
        options.set_transport(Transport::tls_with_config(TlsConfiguration::Rustls(Arc::new(config))));
    }
    let (client, mut events) = AsyncClient::new(options, 200);
    // Send small messages at once. Otherwise TCP holds a command back, for about 40 ms, until the broker has confirmed
    // whatever the hub sent just before it.
    let mut network = NetworkOptions::new();
    network.set_tcp_nodelay(true);
    events.set_network_options(network);
    let wire = Arc::new(BrokerWire { client, connected: AtomicBool::new(false) });
    link.attach(Some(wire.clone()));

    // One worker, in order: a device's reports must not overtake each other, and SQLite must not block the network loop.
    let (inbox, mut arrived) = tokio::sync::mpsc::channel::<rumqttc::Publish>(INBOX);
    let worker_hub = hub.clone();
    std::thread::Builder::new().name("mqtt-inbox".into()).spawn(move || {
        while let Some(message) = arrived.blocking_recv() {
            match handle(&worker_hub, &message.topic, &message.payload) {
                Err(error) if !error.is_redelivery() => println!("[mqtt] dropped {}: {error}", message.topic),
                _ => {}
            }
        }
    })?;

    tokio::spawn(async move {
        loop {
            match events.poll().await {
                Ok(Event::Incoming(Incoming::ConnAck(_))) => {
                    for topic in DEVICE_TOPICS {
                        if let Err(error) = wire.client.try_subscribe(topic, QoS::AtLeastOnce) {
                            println!("[mqtt] could not subscribe to {topic}: {error}");
                        }
                    }
                    wire.connected.store(true, Ordering::Relaxed);
                    println!("[mqtt] connected; listening to device reports");
                }
                Ok(Event::Incoming(Incoming::Publish(message))) => {
                    if inbox.try_send(message).is_err() {
                        println!("[mqtt] inbox full: a message was dropped");
                    }
                }
                Ok(_) => {}
                Err(error) => {
                    if wire.connected.swap(false, Ordering::Relaxed) {
                        println!("[mqtt] connection lost: {error}");
                    }
                    tokio::time::sleep(Duration::from_secs(1)).await;
                }
            }
        }
    });

    let (hub, link) = (hub.clone(), link.clone());
    crate::every(RETRY_EVERY, "mqtt retry", move || retry_pass(&hub, &link));
    Ok(())
}
