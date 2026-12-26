//! The cloud side: turns the stream of reports into long-term history. The hub keeps raw reports for a week; this keeps
//! one line per device and hour for as long as you like, for any number of homes.
//!
//! `homepulse-cloud-history` follows Kafka for ever. `homepulse-cloud-history report [home]` prints the last day.
//!
//! Kafka delivers at least once, and the hub may send a report again after a crash. Each home numbers its reports, all of
//! one home's reports arrive in order, and the highest number seen is stored in the same transaction as the history: a
//! repeat is recognised and counts once, whoever caused it.
mod history;

use rdkafka::ClientConfig;
use rdkafka::Message;
use rdkafka::consumer::{CommitMode, Consumer, StreamConsumer};
use rdkafka::error::KafkaError;

use crate::history::{History, Outcome};

type Failure = Box<dyn std::error::Error>;

const TOPICS: [&str; 2] = ["homepulse.telemetry", "homepulse.events"];

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<(), Failure> {
    let path = std::env::var("CLOUD_HISTORY_DB").unwrap_or("data/history.db".into());
    let mut history = History::open(&path)?;
    let mut arguments = std::env::args().skip(1);
    match arguments.next().as_deref() {
        Some("report") => {
            let since_ms = chrono::Utc::now().timestamp_millis() - 86_400_000;
            print!("{}", history.report(arguments.next().as_deref(), since_ms)?);
            Ok(())
        }
        Some(other) => Err(format!("unknown command '{other}'; use: report [home]").into()),
        None => {
            tokio::select! {
                failed = follow(&mut history) => failed,
                () = asked_to_stop() => Ok(()),
            }
        }
    }
}

async fn follow(history: &mut History) -> Result<(), Failure> {
    let brokers = std::env::var("KAFKA_BROKERS").map_err(|_| "KAFKA_BROKERS is not set")?;
    let consumer: StreamConsumer = ClientConfig::new()
        .set("bootstrap.servers", &brokers)
        .set("group.id", "cloud-history")
        .set("enable.auto.commit", "false")
        .set("auto.offset.reset", "earliest")
        .set("session.timeout.ms", "10000") // how long a crashed instance keeps its share of the work
        .set("topic.metadata.refresh.interval.ms", "10000") // the hub creates the topics, perhaps after we start
        .create()?;
    consumer.subscribe(&TOPICS)?;
    println!("[history] following {} on {brokers}", TOPICS.join(", "));
    let mut trouble = String::new();
    loop {
        let message = match consumer.recv().await {
            Ok(message) => message,
            Err(fatal @ KafkaError::MessageConsumptionFatal(_)) => return Err(fatal.into()),
            Err(error) => {
                // The client reconnects by itself; waiting here as well would only delay the reports that follow.
                let error = error.to_string();
                if trouble != error {
                    println!("[history] {error}");
                    trouble = error;
                }
                continue;
            }
        };
        trouble.clear();
        // A storage error ends the process: going on would commit past reports that were never kept.
        if let Outcome::Unreadable(reason) = history.record(message.topic(), message.payload().unwrap_or_default())? {
            // Waiting cannot repair a message, and one bad one must not stop everybody's history.
            println!("[history] skipped {}/{}@{}: {reason}", message.topic(), message.partition(), message.offset());
        }
        if let Err(error) = consumer.commit_message(&message, CommitMode::Async) {
            println!("[history] position not saved, some reports will come again: {error}");
        }
    }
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
