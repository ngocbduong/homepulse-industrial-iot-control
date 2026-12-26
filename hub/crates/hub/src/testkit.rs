//! Compiled only with `--features testkit`: lets the conformance tests move the clock, deliver device messages without a
//! broker, and look at decisions that no screen shows. It bypasses the login, so it must never be in the shipped image.
use std::sync::atomic::Ordering;
use std::sync::{Arc, Mutex, PoisonError};

use axum::Json;
use axum::extract::State;
use rumqttc::QoS;
use serde_json::{Value, json};

use crate::error::{Error, Result};
use crate::http::{App, blocking};
use crate::model::{DeviceState, SENSOR};
use crate::mqtt::{self, Wire};
use crate::store::{Origin, Report};
use crate::{automation, clock, services};

static PUBLISHED: Mutex<Vec<Value>> = Mutex::new(vec![]);

struct Recorder;

impl Wire for Recorder {
    fn publish(&self, topic: &str, payload: String, _: QoS) -> bool {
        PUBLISHED.lock().unwrap_or_else(PoisonError::into_inner).push(json!([topic, payload]));
        true
    }
}

pub async fn operate(State(app): State<Arc<App>>, Json(request): Json<Value>) -> Result<Json<Value>> {
    blocking(&app, move |app| perform(app, &request)).await.map(Json)
}

fn perform(app: &App, request: &Value) -> Result<Value> {
    let hub = &app.hub;
    let text = |name: &str| request[name].as_str().unwrap_or_default();
    let integer = |name: &str| request[name].as_i64().unwrap_or_default();
    Ok(match text("op") {
        "handle" => match mqtt::handle(hub, text("topic"), text("payload").as_bytes()) {
            Ok(commands) => json!({ "commands": commands }),
            Err(error) => json!({ "error": format!("{error:?}"), "status": error.status().as_u16(),
                                  "detail": error.to_string() }),
        },
        "advance" => {
            let milliseconds = (request["seconds"].as_f64().unwrap_or_default() * 1000.0) as i64;
            clock::OFFSET_MS.fetch_add(milliseconds, Ordering::SeqCst);
            Value::Null
        }
        "wanted_commands" => json!(mqtt::wanted_commands(hub)?),
        "command" => json!(hub.store.command(text("id"))?),
        "home" => json!(hub.store.home()?.state.as_str()),
        "last_command_time" => json!(hub.store.last_command_time(text("device"))?.map(clock::iso)),
        "read_room" => {
            let reading = automation::read_room(hub, clock::now())?;
            json!([reading.temperature_c, reading.present, reading.source.device_id()])
        }
        "save_report" => {
            let report = Report {
                device_id: text("device"),
                boot_id: integer("boot"),
                sequence: integer("sequence"),
                timestamp_ms: integer("timestamp"),
                state: &DeviceState::default(),
            };
            json!(hub.store.save_report(&report, Origin::Device)?)
        }
        "purge" => json!(services::purge_old_reports_in_batches(hub, integer("batch").try_into().unwrap_or(1))?),
        "broker" => {
            app.link.attach(request["present"].as_bool().unwrap_or_default().then(|| Arc::new(Recorder) as _));
            Value::Null
        }
        "published" => json!(std::mem::take(&mut *PUBLISHED.lock().unwrap_or_else(PoisonError::into_inner))),
        "demo" => app.demo.start(text("scenario"), text("user"), request["speed"].as_f64().unwrap_or(1.0))?,
        "demo_running" => json!(app.demo.is_running()),
        "live" => {
            let live = hub.live();
            json!({ "realTimeInForce": live.timing == hub.real_timing, "holdEpoch": live.hold_epoch.map(clock::iso),
                    "sensorReleased": live.simulated_sensor != Some(SENSOR), "outbox": hub.store.outbox(1)?.len() })
        }
        _ => return Err(Error::InvalidMessage("unknown testkit operation".into())),
    })
}
