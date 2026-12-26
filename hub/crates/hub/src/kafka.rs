//! Carries the outbox to Kafka. The home never waits for this: if the cloud is away, reports pile up in the outbox (up to
//! its limit) and leave later, in order.
//!
//! A report is deleted only after Kafka has confirmed it. A crash in between sends it again, which the receiver
//! recognises by (`home`, `stream`, `seq`). Keyed by home, so one home's reports stay in one partition and in order.
use std::sync::Arc;
use std::time::Duration;

use rdkafka::ClientConfig;
use rdkafka::admin::{AdminClient, AdminOptions, NewTopic, TopicReplication};
use rdkafka::client::DefaultClientContext;
use rdkafka::error::{KafkaError, RDKafkaErrorCode};
use rdkafka::producer::{FutureProducer, FutureRecord};
use serde_json::Value;

use crate::automation::Hub;
use crate::cloud::{EVENTS_TOPIC, TELEMETRY_TOPIC};

const BATCH: u32 = 500;
const IDLE: Duration = Duration::from_secs(2);
const RETRY: Duration = Duration::from_secs(5);
const PARTITIONS: i32 = 3;
const SCHEMA: u32 = 1;

pub struct Cloud {
    pub brokers: String,
    pub home: String,
}

type Failure = Box<dyn std::error::Error + Send + Sync>;

pub async fn publish_outbox(hub: Arc<Hub>, cloud: Cloud) {
    let mut away = false;
    loop {
        // Every failure starts over with a new producer: whatever the old one still had in flight is sent again.
        if let Err(error) = publish_until_failure(&hub, &cloud, &mut away).await {
            if !away {
                println!("[kafka] cloud not reachable, reports are kept for later: {error}");
            }
            away = true;
        }
        let hub = hub.clone();
        let trimmed = tokio::task::spawn_blocking(move || hub.store.trim_outbox()).await;
        if let Ok(Ok(dropped @ 1..)) = trimmed {
            println!("[kafka] outbox full: the {dropped} oldest reports were dropped");
        }
        tokio::time::sleep(RETRY).await;
    }
}

async fn publish_until_failure(hub: &Arc<Hub>, cloud: &Cloud, away: &mut bool) -> Result<(), Failure> {
    let mut config = ClientConfig::new();
    config.set("bootstrap.servers", &cloud.brokers).set("client.id", "homepulse-hub");
    config.set_log_level(rdkafka::config::RDKafkaLogLevel::Critical); // this module says once that the cloud is away
    create_topics(&config).await?;
    let producer: FutureProducer = config
        .set("enable.idempotence", "true") // the client's own retries neither duplicate nor reorder
        .set("compression.type", "lz4")
        .set("linger.ms", "50")
        .set("message.timeout.ms", "30000")
        .create()?;
    let stream = with_store(hub, |hub| hub.store.outbox_stream()).await?;
    println!("[kafka] connected; sending reports as {} (stream {stream})", cloud.home);
    *away = false;
    loop {
        let batch = with_store(hub, |hub| hub.store.outbox(BATCH)).await?;
        let mut confirmations = Vec::with_capacity(batch.len());
        for (seq, topic, mut payload) in batch {
            address(&mut payload, &cloud.home, &stream, seq);
            let payload = payload.to_string();
            let sent = producer.send_result(FutureRecord::to(&topic).key(&cloud.home).payload(&payload));
            confirmations.push((seq, sent.map_err(|(error, _)| error)?));
        }
        let Some(&(last, _)) = confirmations.last() else {
            tokio::time::sleep(IDLE).await;
            continue;
        };
        for (_, confirmation) in confirmations {
            confirmation.await?.map_err(|(error, _)| error)?;
        }
        with_store(hub, move |hub| hub.store.delete_outbox_through(last)).await?;
    }
}

/// Who is speaking, and which of its reports this is.
fn address(payload: &mut Value, home: &str, stream: &str, seq: i64) {
    payload["schema"] = SCHEMA.into();
    payload["home"] = home.into();
    payload["stream"] = stream.into();
    payload["seq"] = seq.into();
}

async fn create_topics(config: &ClientConfig) -> Result<(), Failure> {
    let admin: AdminClient<DefaultClientContext> = config.create()?;
    let topics =
        [TELEMETRY_TOPIC, EVENTS_TOPIC].map(|name| NewTopic::new(name, PARTITIONS, TopicReplication::Fixed(1)));
    let options = AdminOptions::new().request_timeout(Some(Duration::from_secs(10)));
    for result in admin.create_topics(&topics, &options).await? {
        match result {
            Ok(_) | Err((_, RDKafkaErrorCode::TopicAlreadyExists)) => {}
            Err((topic, code)) => return Err(format!("{topic}: {}", KafkaError::AdminOp(code)).into()),
        }
    }
    Ok(())
}

async fn with_store<T: Send + 'static>(
    hub: &Arc<Hub>,
    work: impl FnOnce(&Hub) -> crate::error::Result<T> + Send + 'static,
) -> Result<T, Failure> {
    let hub = hub.clone();
    tokio::task::spawn_blocking(move || work(&hub)).await?.map_err(|error| error.to_string().into())
}
