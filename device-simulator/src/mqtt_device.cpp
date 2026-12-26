// HomePulse device: the thin shell around the runtime.
//
// This file owns only what cannot be unit-tested: command-line arguments, the boot-history file,
// the libmosquitto connection and the simulator's fault injection. Every decision lives in
// homepulse_runtime (messages and time) and homepulse_core (the state machine), both tested without
// a broker.
//
// Threading model: TWO threads, ONE owner.
//   network thread  sockets, TLS, keep-alive, reconnecting. Connecting can block for as long as the
//                   operating system waits for an answer, so it must not share a thread with the
//                   safety logic. Its callbacks decide nothing: they put what arrived in the Inbox.
//   main thread     owns the runtime. Takes arrivals out of the Inbox, then calls tick(), at least
//                   every kLoopPeriod whatever the network is doing.
// The runtime is touched by the main thread only, so it needs no lock. The Inbox is the single
// place the two threads meet. On FreeRTOS this is one task per thread and a queue for the Inbox.
#include <fcntl.h>
#include <mosquitto.h>
#include <sys/socket.h>
#include <unistd.h>

#include <atomic>
#include <charconv>
#include <chrono>
#include <condition_variable>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <exception>
#include <iostream>
#include <memory>
#include <mutex>
#include <nlohmann/json.hpp>
#include <stdexcept>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include "homepulse/boot_guard.hpp"
#include "homepulse/runtime.hpp"
#include "homepulse/simulated_room.hpp"

namespace {

using json = nlohmann::json;
using SteadyClock = std::chrono::steady_clock;

constexpr int kKeepAliveS = 10;  // the broker announces us offline ~15 s after we vanish
constexpr auto kLoopPeriod = std::chrono::milliseconds(100);  // the longest tick() ever waits
constexpr auto kReconnectPause = std::chrono::seconds(1);
constexpr auto kGoodbyeTimeout = std::chrono::seconds(2);
constexpr std::size_t kInboxLimit = 64;  // messages waiting for the main thread; more are dropped

volatile std::sig_atomic_t keep_running = 1;

void handle_signal(int) { keep_running = 0; }

homepulse::Instant now() {
  return {SteadyClock::now(), std::chrono::duration_cast<std::chrono::milliseconds>(
                                  std::chrono::system_clock::now().time_since_epoch())
                                  .count()};
}

// ---- command line ------------------------------------------------------------------------------
struct Config {
  std::string device_id;
  std::string kind_name;
  homepulse::Kind kind{homepulse::Kind::Fan};
  std::string broker{"mqtt"};
  std::string state_dir{"/var/lib/homepulse"};
  // Holds ca.crt, client.crt and client.key. Empty = plain MQTT, for experiments only.
  std::string tls_dir;
  int port{1883};
  int interval_ms{2000};
  int warm_after{4};
  int occupancy_after{6};
  int hub_timeout_s{900};
  bool fault_injection{false};
};

homepulse::Kind parse_kind(const std::string& kind) {
  if (kind == "fan") return homepulse::Kind::Fan;
  if (kind == "light") return homepulse::Kind::Light;
  if (kind == "smart_plug") return homepulse::Kind::SmartPlug;
  if (kind == "sensor") return homepulse::Kind::Sensor;
  throw std::invalid_argument("--kind must be fan, light, smart_plug, or sensor");
}

// The whole text must be a number inside the range: "12abc" and "99999999999" are mistakes, not 12.
int parse_int(const std::string& name, const std::string& text, const int lowest,
              const int highest) {
  int value = 0;
  const char* const end = text.data() + text.size();
  const auto [stopped, error] = std::from_chars(text.data(), end, value);
  if (error != std::errc{} || stopped != end || value < lowest || value > highest) {
    throw std::invalid_argument(name + " must be a whole number from " + std::to_string(lowest) +
                                " to " + std::to_string(highest) + ", got '" + text + "'");
  }
  return value;
}

bool parse_switch(const std::string& name, const std::string& text) {
  if (text == "on") return true;
  if (text == "off") return false;
  throw std::invalid_argument(name + " must be on or off");
}

Config parse_args(const int argc, char** argv) {
  constexpr int kNoLimit = 1'000'000;
  Config config;
  for (int index = 1; index < argc; ++index) {
    const std::string argument = argv[index];
    if (index + 1 >= argc) throw std::invalid_argument("missing value for " + argument);
    const std::string value = argv[++index];
    if (argument == "--id") {
      config.device_id = value;
    } else if (argument == "--kind") {
      config.kind = parse_kind(value);
      config.kind_name = value;
    } else if (argument == "--broker") {
      config.broker = value;
    } else if (argument == "--state-dir") {
      config.state_dir = value;
    } else if (argument == "--tls-dir") {
      config.tls_dir = value;
    } else if (argument == "--port") {
      config.port = parse_int(argument, value, 1, 65535);
    } else if (argument == "--interval-ms") {
      config.interval_ms = parse_int(argument, value, 100, kNoLimit);
    } else if (argument == "--warm-after") {
      config.warm_after = parse_int(argument, value, 1, kNoLimit);
    } else if (argument == "--occupancy-after") {
      config.occupancy_after = parse_int(argument, value, 0, kNoLimit);
    } else if (argument == "--hub-timeout-s") {
      config.hub_timeout_s = parse_int(argument, value, 5, kNoLimit);
    } else if (argument == "--fault-injection") {
      config.fault_injection = parse_switch(argument, value);
    } else {
      throw std::invalid_argument("unknown argument: " + argument);
    }
  }
  if (config.device_id.empty() || config.kind_name.empty()) {
    throw std::invalid_argument(
        "usage: homepulse_mqtt_device --id <device-id> --kind <fan|light|smart_plug|sensor>");
  }
  return config;
}

// ---- boot history on disk: the simulator's stand-in for flash/NVS ------------------------------
// One line: "v2 <boot_count> <unstable_boots>". A file written before v2 starts with the boot count
// and goes on with boot times; its count is kept, because the hub must never see a bootId go
// backwards, and the times are dropped.
homepulse::BootHistory load_boot_history(const std::string& path) {
  homepulse::BootHistory history;
  std::unique_ptr<std::FILE, int (*)(std::FILE*)> file(std::fopen(path.c_str(), "r"), &std::fclose);
  char first[16] = {};
  if (file == nullptr || std::fscanf(file.get(), "%15s", first) != 1) return history;
  const std::string head = first;
  unsigned count = 0;
  unsigned unstable = 0;
  if (head == "v2") {
    // Damaged file: start counting again rather than refuse to boot.
    if (std::fscanf(file.get(), "%u %u", &count, &unstable) != 2) return history;
  } else {
    const auto [end, error] = std::from_chars(head.data(), head.data() + head.size(), count);
    if (error != std::errc{} || end != head.data() + head.size()) return history;
  }
  history.boot_count = count;
  history.unstable_boots = unstable;
  return history;
}

// Losing power mid-write must not leave half a record, so: write a new file, force it onto the
// disk, and only then rename it over the old one. Without the fsync the rename can reach the disk
// before the bytes do, and the "new" file is empty after the power comes back.
void save_boot_history(const std::string& path, const homepulse::BootHistory& history) {
  const std::string text = "v2 " + std::to_string(history.boot_count) + ' ' +
                           std::to_string(history.unstable_boots) + '\n';
  const std::string temporary = path + ".tmp";
  const int file = ::open(temporary.c_str(), O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0600);
  bool written = file >= 0;
  if (written) {
    const ssize_t count = ::write(file, text.data(), text.size());
    written = count == static_cast<ssize_t>(text.size()) && ::fsync(file) == 0;
    written = ::close(file) == 0 && written;
  }
  if (!written || std::rename(temporary.c_str(), path.c_str()) != 0) {
    std::cerr << "Could not save boot history to " << path << '\n';
  }
}

// ---- between the two threads -------------------------------------------------------------------
struct Message {
  std::string topic;
  std::string payload;
};

struct Arrivals {
  bool connected{false};  // the broker accepted us since the last look
  std::vector<Message> messages;
};

// Filled by the network thread, emptied by the main thread. Bounded: a flood of messages costs the
// newest ones, never the device's memory.
class Inbox {
 public:
  void connected() {
    {
      const std::lock_guard<std::mutex> lock(mutex_);
      waiting_.connected = true;
    }
    changed_.notify_one();
  }

  void message(Message message) {
    {
      const std::lock_guard<std::mutex> lock(mutex_);
      if (waiting_.messages.size() >= kInboxLimit) return;
      waiting_.messages.push_back(std::move(message));
    }
    changed_.notify_one();
  }

  // Waits for something to arrive, but never longer than `longest`: the caller has a tick to run.
  Arrivals take(const std::chrono::milliseconds longest) {
    std::unique_lock<std::mutex> lock(mutex_);
    changed_.wait_for(lock, longest,
                      [this] { return waiting_.connected || !waiting_.messages.empty(); });
    return std::exchange(waiting_, {});
  }

 private:
  std::mutex mutex_;
  std::condition_variable changed_;
  Arrivals waiting_;
};

// The runtime's way out to the broker. Called by the main thread; libmosquitto's publish is safe to
// call while the network thread runs its loop (see mosquitto_threaded_set below).
class MosquittoOutbox final : public homepulse::Outbox {
 public:
  void attach(mosquitto* client) noexcept { client_ = client; }
  void set_connected(const bool connected) noexcept { connected_ = connected; }
  [[nodiscard]] bool connected() const noexcept { return connected_; }

  void publish(const std::string& topic, const std::string& payload, const bool retain) override {
    if (client_ == nullptr || !connected_) return;  // QoS 1 cannot help a message never handed over
    const int result =
        mosquitto_publish(client_, nullptr, topic.c_str(), static_cast<int>(payload.size()),
                          payload.data(), 1, retain);
    if (result != MOSQ_ERR_SUCCESS) {
      std::cerr << "MQTT publish failed: " << mosquitto_strerror(result) << '\n';
    }
  }

 private:
  mosquitto* client_{nullptr};
  std::atomic<bool> connected_{false};
};

class Device {
 public:
  explicit Device(Config config)
      : config_(std::move(config)),
        boot_path_(config_.state_dir + "/" + config_.device_id + ".boot"),
        room_(config_.kind, std::chrono::milliseconds(config_.interval_ms), config_.warm_after,
              config_.occupancy_after) {
    mosquitto_lib_init();
  }

  // libmosquitto and the boot-history callback both hold a pointer to this object.
  Device(const Device&) = delete;
  Device& operator=(const Device&) = delete;

  ~Device() {
    stop_network();
    if (client_ != nullptr) mosquitto_destroy(client_);
    mosquitto_lib_cleanup();
  }

  int run() {
    boot_ = load_boot_history(boot_path_);
    const bool boot_loop = homepulse::register_boot(boot_);
    save_boot_history(boot_path_, boot_);
    if (boot_loop) std::cerr << "boot loop detected: safe mode until an explicit off command\n";
    std::cout << "boot=" << boot_.boot_count << " device=" << config_.device_id << '\n';

    homepulse::RuntimeConfig runtime_config;
    runtime_config.device_id = config_.device_id;
    runtime_config.kind = config_.kind;
    runtime_config.telemetry_interval = std::chrono::milliseconds(config_.interval_ms);
    runtime_config.hub_timeout = std::chrono::seconds(config_.hub_timeout_s);
    runtime_ = std::make_unique<homepulse::DeviceRuntime>(runtime_config, outbox_, room_,
                                                          boot_.boot_count, boot_loop, now());
    runtime_->on_stable = [this] {
      homepulse::mark_stable(boot_);  // this start held, or a person released the lockout
      save_boot_history(boot_path_, boot_);
    };
    // Built before the network thread exists, so that thread only ever reads them.
    commands_topic_ = runtime_->topic("commands");
    status_topic_ = runtime_->topic("status");
    sim_topic_ = runtime_->topic("sim");

    if (!connect_setup()) return EXIT_FAILURE;
    network_ = std::thread([this] { network_loop(); });

    while (keep_running != 0) {
      const Arrivals arrivals = inbox_.take(kLoopPeriod);
      if (arrivals.connected) runtime_->on_connected();
      for (const Message& message : arrivals.messages) {
        if (config_.fault_injection && message.topic == sim_topic_) {
          inject_fault(message.payload);
        } else {
          runtime_->on_message(message.topic, message.payload, now());
        }
      }
      runtime_->tick(now());
    }

    say_goodbye();
    stop_network();
    mosquitto_disconnect(client_);
    mosquitto_loop(client_, 100, 1);  // the network thread is gone: send the DISCONNECT ourselves
    return EXIT_SUCCESS;
  }

 private:
  bool connect_setup() {
    const std::string client_id = "homepulse-" + config_.device_id;
    client_ = mosquitto_new(client_id.c_str(), true, this);
    if (client_ == nullptr) {
      std::cerr << "Could not create MQTT client\n";
      return false;
    }
    // We run the loop on a thread of our own (so that ANY failure is retried, which the library's
    // own thread does not do) and publish from another: the library has to be told.
    mosquitto_threaded_set(client_, true);
    // Send small messages at once. Otherwise TCP holds the answer to a command back, for about
    // 40 ms, until the broker has confirmed the receipt that went out just before it.
    mosquitto_int_option(client_, MOSQ_OPT_TCP_NODELAY, 1);
    outbox_.attach(client_);
    mosquitto_connect_callback_set(client_, &Device::on_connect_static);
    mosquitto_message_callback_set(client_, &Device::on_message_static);
    mosquitto_publish_callback_set(client_, &Device::on_publish_static);
    // Last Will: if this device vanishes without saying goodbye, the broker publishes "offline" for
    // it.
    const std::string will = runtime_->status_payload(false);
    mosquitto_will_set(client_, status_topic_.c_str(), static_cast<int>(will.size()), will.data(),
                       1, true);
    if (config_.tls_dir.empty()) {
      std::cerr << "WARNING: no --tls-dir, using plain MQTT: nothing is encrypted or verified\n";
      return true;
    }
    // This device's identity. The broker takes the certificate's common name as the username, so
    // the device cannot claim to be another one, and the ACL confines it to its own topics.
    const std::string ca = config_.tls_dir + "/ca.crt";
    const std::string certificate = config_.tls_dir + "/client.crt";
    const std::string key = config_.tls_dir + "/client.key";
    const int tls =
        mosquitto_tls_set(client_, ca.c_str(), nullptr, certificate.c_str(), key.c_str(), nullptr);
    if (tls != MOSQ_ERR_SUCCESS) {
      std::cerr << "Could not load the device certificate from " << config_.tls_dir << ": "
                << mosquitto_strerror(tls) << '\n';
      return false;
    }
    return true;
  }

  // ---- network thread --------------------------------------------------------------------------
  [[nodiscard]] bool silenced() const { return SteadyClock::now() < silent_until_.load(); }

  void network_loop() {
    // A failed connect is not fatal, the first time or any later time: pause, try again.
    mosquitto_connect(client_, config_.broker.c_str(), config_.port, kKeepAliveS);
    while (!stop_network_) {
      if (silenced()) {
        std::this_thread::sleep_for(kLoopPeriod);
      } else if (mosquitto_loop(client_, 100, 1) != MOSQ_ERR_SUCCESS) {
        outbox_.set_connected(false);
        std::this_thread::sleep_for(kReconnectPause);
        if (!silenced() && !stop_network_) mosquitto_reconnect(client_);
      }
    }
  }

  void stop_network() {
    stop_network_ = true;
    if (network_.joinable()) network_.join();
  }

  void on_connect(const int result) {
    if (result != 0) {
      std::cerr << "MQTT connection refused: " << mosquitto_connack_string(result) << '\n';
      return;
    }
    outbox_.set_connected(true);
    subscribe(commands_topic_);
    subscribe(homepulse::kHeartbeatTopic);
    if (config_.fault_injection) subscribe(sim_topic_);
    inbox_.connected();  // the main thread announces "online"
    std::cout << "connected device=" << config_.device_id << " kind=" << config_.kind_name << '\n';
  }

  void subscribe(const std::string& topic) {
    const int result = mosquitto_subscribe(client_, nullptr, topic.c_str(), 1);
    if (result != MOSQ_ERR_SUCCESS) {
      std::cerr << "MQTT subscribe failed: " << mosquitto_strerror(result) << '\n';
    }
  }

  void on_message(const mosquitto_message* message) {
    if (message->payloadlen <= 0) return;
    const auto size = static_cast<std::size_t>(message->payloadlen);
    if (size > homepulse::kMaxPayloadBytes) return;  // the runtime would drop it; do not copy it
    inbox_.message({message->topic, std::string(static_cast<const char*>(message->payload), size)});
  }

  // Nothing may unwind into the C library, so each callback ends in a catch-all.
  static void on_connect_static(mosquitto*, void* context, const int result) {
    try {
      static_cast<Device*>(context)->on_connect(result);
    } catch (...) {
      std::cerr << "Connect handling failed\n";
    }
  }

  static void on_message_static(mosquitto*, void* context, const mosquitto_message* message) {
    try {
      static_cast<Device*>(context)->on_message(message);
    } catch (...) {
      std::cerr << "Dropped a message\n";
    }
  }

  static void on_publish_static(mosquitto*, void* context, const int message_id) {
    static_cast<Device*>(context)->delivered_ = message_id;
  }

  // ---- main thread -----------------------------------------------------------------------------
  // A deliberate shutdown says "offline" itself; the Last Will is only for the times it cannot.
  // The message must really leave before we disconnect: a clean disconnect cancels the Last Will,
  // so an unsent goodbye would leave this device "online" on the hub for ever.
  void say_goodbye() {
    if (!outbox_.connected()) return;
    const std::string goodbye = runtime_->status_payload(false);
    int message_id = 0;
    const int result = mosquitto_publish(client_, &message_id, status_topic_.c_str(),
                                         static_cast<int>(goodbye.size()), goodbye.data(), 1, true);
    if (result != MOSQ_ERR_SUCCESS) return;
    const auto deadline = SteadyClock::now() + kGoodbyeTimeout;
    while (delivered_ != message_id && SteadyClock::now() < deadline) {
      std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    if (delivered_ != message_id) std::cerr << "The broker did not confirm the goodbye in time\n";
  }

  // Simulator only (enabled with --fault-injection on): lets the demo cause real failures on
  // request.
  void inject_fault(const std::string& payload) {
    const json message = json::parse(payload, nullptr, false);
    if (!message.is_object() || !message.contains("action") || !message["action"].is_string()) {
      return;
    }
    const std::string action = message["action"].get<std::string>();
    if (action == "reboot") {
      std::cerr << "fault injection: power cut\n";
      std::_Exit(EXIT_FAILURE);  // no goodbye and no cleanup, exactly like losing power
    }
    if (action == "silence") {
      constexpr int kLongestSilenceS = 3600;
      int seconds = 20;
      if (message.contains("seconds") && message["seconds"].is_number_integer()) {
        const auto asked = message["seconds"].get<std::int64_t>();
        if (asked >= 1 && asked <= kLongestSilenceS) seconds = static_cast<int>(asked);
      }
      std::cerr << "fault injection: network lost for " << seconds << " s\n";
      silent_until_ = SteadyClock::now() + std::chrono::seconds(seconds);
      outbox_.set_connected(false);
      const int socket = mosquitto_socket(client_);
      if (socket >= 0) shutdown(socket, SHUT_RDWR);  // the cable is pulled; no DISCONNECT is sent
    }
  }

  Config config_;
  std::string boot_path_;
  std::string commands_topic_;
  std::string status_topic_;
  std::string sim_topic_;
  homepulse::BootHistory boot_{};
  MosquittoOutbox outbox_;
  homepulse::SimulatedRoom room_;
  Inbox inbox_;
  std::unique_ptr<homepulse::DeviceRuntime> runtime_;
  mosquitto* client_{nullptr};
  std::thread network_;
  std::atomic<bool> stop_network_{false};
  std::atomic<int> delivered_{0};  // id of the last message the broker confirmed
  std::atomic<SteadyClock::time_point> silent_until_{SteadyClock::time_point{}};
};

}  // namespace

int main(const int argc, char** argv) {
  std::signal(SIGINT, handle_signal);
  std::signal(SIGTERM, handle_signal);
  try {
    return Device(parse_args(argc, argv)).run();
  } catch (const std::exception& error) {
    std::cerr << "homepulse_mqtt_device error: " << error.what() << '\n';
    return EXIT_FAILURE;
  }
}
