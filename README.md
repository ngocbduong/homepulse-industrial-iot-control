# HomePulse v0.4: Local-First AIoT Device Control System

HomePulse is a local-first IoT device control system built with a Python (FastAPI) hub, C++17 device firmware/simulators, and an mTLS-authenticated MQTT broker. Three web clients share a single authenticated API (REST + WebSocket) without relying on any external IoT cloud:

| Client | URL | Purpose |
|---|---|---|
| Dashboard | `http://localhost:8080/` | Monitor and control devices on desktop |
| Mobile (PWA) | Same URL on mobile | Single-column layout with bottom navigation bar; installable to home screen |
| 3D Security View | `http://localhost:8080/3d.html` | Read-only visualization of three trust zones, live message flows, and live attack drills |

- **Video Demo:** [YouTube Demo](https://youtu.be/q4Zxw7C2hjk)
- **Architecture:** C4 model (Context, Container, Component, Code), sequence flows, and deployment diagrams in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Everything runs locally on the home network with no cloud dependency.

## Quick Start

```bash
python tools/init_env.py        # generates .env with a random owner password (printed once)
docker compose up --build -d
```

Open `http://localhost:8080` and sign in as `owner` with the generated password (also saved in `.env`). To stop and remove volumes: `docker compose down -v`.

To open on a mobile phone on the same Wi-Fi network, visit `http://<host-LAN-IP>:8080`. Note that browsers only allow PWA installation over HTTPS or `localhost`; to install on LAN, place a TLS reverse proxy (such as Caddy) in front and set `HOMEPULSE_COOKIE_SECURE=1`.

## Hub Architecture & Security Hardening (v0.4)

| Change | File | Issue Addressed from v0.3 |
|---|---|---|
| Session login with `HttpOnly; SameSite=Strict` cookies, scrypt password hashing, brute-force rate limiting | `backend/app/adapters/http_auth.py` | Unauthenticated REST endpoints |
| Three roles (`guest < member < owner`) with a single permission table | `backend/app/domain/policy.py` | Role-based access control |
| `actor` derived from authenticated session; stored in `requested_by` | `backend/app/main.py` | Client-supplied `actor` spoofing |
| Devices communicate only through the MQTT broker (no device HTTP endpoints) | `backend/app/adapters/mqtt.py` | Forged HTTP ACK/telemetry |
| WebSocket `/ws` with `Origin` validation and bounded per-client queues | `backend/app/adapters/realtime.py` | 10-second polling on dashboard |
| Hub tracks device `mode` and `fault` state | `backend/app/domain/models.py` | `FaultLockout` not visible in UI |
| Atomic ACK update (`UPDATE ... WHERE status='pending'`) | `backend/app/adapters/sqlite_store.py` | Concurrent duplicate ACKs |
| Telemetry excluded from audit log; 24-hour alert count queried via SQL | `services.py`, `store.py` | Alert counter resetting to 0 |
| Background offline sweep and automation loop running every 15 seconds | `backend/app/main.py` | `AUTO-03` only ran on manual click |
| Frontend served same-origin with API, CSP enabled, no `innerHTML`, `?api=` removed | `main.py`, `frontend/` | XSS via `?api=` query parameter |
| Containers run as non-root users; broker bound to loopback only | `Dockerfile`, `docker-compose.yml` | Least-privilege container hardening |

## Presence & Temperature Automation

Automation rules live in `backend/app/domain/rules.py` (two pure finite-state machines and a pure decision function); state persistence and orchestration live in `backend/app/application/automation.py`.

```mermaid
stateDiagram-v2
  [*] --> away
  away --> arriving: motion sensor detects presence
  arriving --> home: presence still detected after 5 min
  arriving --> away: no presence for 2 min (brief return)
  home --> away: no presence for 10 min
```

| Scenario | System Behavior |
|---|---|
| Someone just arrived | Wait 5 minutes. Do not turn anything on yet. |
| Home > 5 minutes and room >= 29 °C | Set fan to at least level 2 |
| Room cools to <= 27 °C | Reduce fan to level 1 (do not turn off) |
| Temperature between 27 and 29 °C | Hold current level (hysteresis band prevents rapid switching) |
| User manually turns the fan **off** | Automation respects manual override until everyone leaves; "Resume now" button re-enables automation immediately |
| User manually turns the fan **on** | Automation immediately regulates speed by temperature without waiting 5 minutes |
| User turns the fan **on** while nobody is home, and nobody arrives for 30 minutes | Automation takes over again and turns the fan off; each new command restarts the 30 minutes |
| Everyone leaves | Fan turns off and manual overrides clear; next arrival starts fresh |
| Command just sent to fan (manual or auto) | Hold state for the next 5 minutes |
| Fan in `FaultLockout` or offline | Do not send commands |
| Device rejects a command | Back off for 5 minutes (prevents retry storms) |
| Sensor silent for > 60 seconds | Stop temperature-based decisions and log an alert |

### Interactive Demo Scenarios

Both the Dashboard and 3D Security View provide a **Demo** bar. Click a scenario to run it from the start, click again to replay, or click **Stop** to exit.

| Scenario | Duration | Expected Behavior |
|---|---|---|
| Comes home and stays | 42 s | Wait -> fan ramps to level 2 -> room cools below 27 °C -> fan drops to level 1 |
| Comes in, leaves after 2 minutes | 20 s | Brief entry and exit; no devices activate |
| Switches the fan off by hand | 76 s | Fan starts automatically, is turned off manually, stays off even as room warms; everyone leaves and returns -> automation resumes |
| Everyone leaves | 54 s | Fan running, occupancy clears, fan turns off after simulated 10-minute timeout |

What is real vs. simulated during demo mode (`backend/app/application/demo.py`):

- **Simulated:** The room environment (a lightweight thermal model that heats up and cools down based on actual fan speed, plus a scripted occupant).
- **Real:** Every automation decision (`automation.run`), MQTT command delivery to the C++ fan process, and thermal feedback driven by the speed reported back by the real fan process.
- **30x time compression:** 5 min wait = 10 s, 2 min = 4 s, 10 min away timeout = 20 s. System wall clocks remain untouched so audit timestamps stay accurate.

To test with shortened real timers outside demo mode: `HOMEPULSE_DWELL_S=20 HOMEPULSE_HOLD_S=20 docker compose up -d`.

Notes on current sensing limitations:
- Presence currently relies on a **motion sensor** (the older "desk lamp on = occupied" rule was removed because lamps can be toggled remotely).
- Standard PIR motion sensors cannot detect a completely stationary person; sitting still for > 10 minutes triggers `away`. Adjust `AWAY_AFTER_S` or substitute an mmWave presence sensor if needed.
- The default C++ simulator reports a fixed 29.2 °C with continuous presence; cooling and departure branches are verified via deterministic fake-clock tests in `backend/tests/test_automation.py`.

## Live Attack Drill (3D View -> "Run attack drill")

Four **live** probes executed against the running stack. Measured outcomes in v0.4:

| Probe | Result | Enforcement Mechanism |
|---|---|---|
| Unauthenticated REST command | Blocked (401) | `http_auth.require` |
| Forged device ACK over HTTP | Blocked (404) | Endpoint removed; devices never speak HTTP |
| Direct command published to broker, bypassing hub | Blocked | Broker requires mutual TLS client certificate |
| Out-of-range `setLevel 9` sent directly to fan | Blocked | Blocked at broker mTLS; even if bypassed, device FSM rejects out-of-range values |

The fourth probe models real-world operational safety incidents where out-of-range setpoints are injected onto a control bus. Defense in depth blocks it at two independent layers: broker mTLS authentication and device-side FSM bounds checking.

### Broker Security (mTLS & Topic ACLs)

| Layer | Configuration | Protection |
|---|---|---|
| Transport encryption & identity | Broker listens only on TLS port 8883 with mandatory private-CA client certs; port 1883 disabled and no ports exposed to host | Unauthenticated clients cannot connect |
| Per-device credentials | `tools/make-dev-certs.sh` issues 7 individual certificates on first boot; each container mounts only its own key directory | Compromising one device yields only one identity |
| Topic-level ACLs | `mosquitto/acl` restricts each device to publishing its own telemetry and subscribing only to its own command topic | Compromised device cannot issue commands, eavesdrop, or impersonate peers |
| Hub-side sender verification | Hub derives device ID from the authenticated MQTT topic rather than the payload; rejects mismatched ACKs | Device A cannot acknowledge commands for Device B |

To test the **compromised-device** threat model against broker ACLs:

```bash
docker compose run --rm acl-check     # 6 ACL tests with control checks
```

*Limitation:* Development certificates are stored in a Docker volume with 365-day validity and no CRL/revocation yet. A compromised device can still report falsified readings for its own sensor.

## Verification & Testing

**Python Hub (119 Pytest tests**, including architecture boundary tests and broker-free MQTT adapter tests):

```bash
cd backend
pip install -r requirements.txt -r requirements-dev.txt
PYTHONPATH=. pytest -q
```

**C++17 Device Core (61 GoogleTest tests:** 29 for FSM and boot guard, 5 for SHT4x sensor math, 27 for deterministic fake-clock runtime): executed automatically during `docker compose build` (build fails if any test fails). Static analysis and formatting checks (`clang-format`, `cppcheck`, `clang-tidy` with warnings as errors) pass on Ubuntu 24.04.

## Fault Tolerance & Recovery ("Break it" Panel)

Both the Dashboard and 3D View include a **Break it** fault-injection bar (requires `owner` role). Each button injects a **real** fault into the running stack:

| Fault | Observed Behavior (Docker Stack) | Mechanism |
|---|---|---|
| **Fan power loss** | Broker marks offline immediately; fan reconnects after 0.5 s in `Off` state with `bootId` incremented. Hub logs "Restarted" and resets occupancy to `away` | Persistent `bootId`; MQTT Last Will |
| **Fan network outage (25 s)** | Card switches to Offline within seconds. Commands return 409 (never queued). On reconnect, stale commands are never executed | MQTT Last Will; hub rejects offline targets; 30 s command TTL (`expires_at_ms`) |
| **Primary sensor failure (45 s)** | Automation fails over to backup sensor and logs an alert; reverts automatically when primary recovers | Sensor fallback chain in `automation.read_room()` |
| **Main sensor online but not measuring** (reports `null`) | Temperature comes from the backup sensor; occupancy still comes from the main sensor | Same fallback chain (verified in unit tests) |
| **Both sensors fail** | Falls back to fan's onboard temperature sensor; occupancy becomes unknown, holding current state safely | Same fallback chain (verified in unit tests) |
| **Hub silent (> 15 min)** | Smart plug shuts down safely; fan and light hold current state | `homepulse/hub/heartbeat`; `HubSilent` event in `fsm.cpp` |
| **Hub crash** | Container restarts within seconds; SQLite state and sessions persist; occupancy resets to `away` | `restart: unless-stopped`; persistent SQLite volume |
| **Fan boot loop** | After 5 consecutive restarts failing within 30 s, fan locks itself out (`boot_loop`) and refuses power-on across reboots. Hub raises critical alert; `owner` must click "Clear fault" | `register_boot()` in C++ core |

Raw telemetry is kept for 7 days (`TELEMETRY_KEPT_FOR` in `backend/app/application/services.py`) and cleaned up at start and every hour; the event log is kept. The database file does not shrink afterwards, its free space is reused. SQLite runs in WAL mode: stop the hub before copying the `.db` file by hand, or the part still in `.db-wal` will be missing.

*Note:* The fault-injection topic (`--fault-injection on` in compose) is restricted by ACL to `hub` only and must be disabled on production hardware.

### Local Operation Without Wi-Fi (Design Trade-offs)

| Option | Concept | Trade-offs |
|---|---|---|
| **Thread + Matter** | Local mesh network independent of Internet | Requires powered border router; some ecosystems still mark devices unavailable offline |
| **Zigbee** | Dedicated local mesh via coordinator | Mature and low-cost; requires coordinator hardware |
| **On-device fallback rules** | Minimal local safety/cooling rules on the MCU | Zero network dependency; cleanest extension of the existing `HubSilent` branch in `step()` |
| **Direct device-to-device binding** | Switch controls light directly without hub | Behavior during border-router power loss requires hardware validation |
| **BLE fallback** | Direct phone-to-device control | Unverified reliability for continuous control |

## Design Decisions

- **`fault.reset` restricted to `owner` only** (rationale documented in `backend/app/domain/policy.py`).
- **Empty home turns fan off completely** (rationale documented in `fan_level_when_nobody_home()`, `backend/app/application/automation.py`).

## Documentation

| File | Contents |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | C4 architecture diagrams, sequence flows, deployment topology |
| [docs/mqtt-contract.md](docs/mqtt-contract.md) | MQTT topics, JSON payloads, and device-hub protocol rules |
| [docs/requirements-traceability.md](docs/requirements-traceability.md) | Requirements mapped to implementation modules and verifying tests |
| [firmware/esp32/README.md](firmware/esp32/README.md) | ESP-IDF firmware for all five devices (ESP32-C6 / ESP32-C3); compiles cleanly from shared C++ core |

## Known Limitations & Roadmap

- Browser-to-hub HTTP is currently unencrypted on LAN (flagged as "Weak" in the 3D Security View; place behind Caddy/TLS for production).
- Development certificates lack revocation (CRL/OCSP) and production provisioning.
- Web Push notifications (when the browser tab is closed) and native mobile client are planned for a future milestone.
- ESP-IDF firmware builds cleanly for ESP32-C6/C3 from the same C++ core as the simulator and unit tests, awaiting full physical hardware validation.

## Safety Notice

For use only with simulated devices or low-voltage educational/prototyping hardware. Do not use to control mains-powered appliances, heaters, door locks, or medical equipment.

Three.js (`frontend/vendor/`) is licensed under the MIT License; see `frontend/vendor/THREE-LICENSE`.
