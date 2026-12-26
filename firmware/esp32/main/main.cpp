// HomePulse device firmware for the ESP32 family (ESP-IDF, FreeRTOS).
//
// The same shape as device-simulator/src/mqtt_device.cpp, with the chip's parts in place of
// Linux's:
//
//   simulator (Linux)            this file (ESP32)
//   ---------------------------  -------------------------------------------
//   network thread               esp-mqtt's own task (it calls on_mqtt_event)
//   Inbox (mutex + condition)    a FreeRTOS queue
//   main thread                  the "device" task: owns the runtime, calls tick()
//   libmosquitto Outbox          the "sender" task: esp_mqtt_client_publish
//   boot-history file            8 bytes in NVS
//   SimulatedRoom                ChipProbe: SHT4x, presence pin, the chip's own thermometer
//   (nothing to drive)           a relay pin, or PWM for the fan
//
// Every decision is still made by homepulse_core and homepulse_runtime, compiled from the same
// files the unit tests run. Nothing in this file decides anything; it only connects.
//
// STATUS: builds for the targets listed in ../README.md, and runs in Espressif's chip emulator
// (../emulator-test/). It has NOT been run on a board.
#include <array>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <memory>
#include <new>
#include <string>

#include "driver/gpio.h"
#include "driver/i2c_master.h"
#include "driver/ledc.h"
#include "driver/temperature_sensor.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_netif_sntp.h"
#include "esp_task_wdt.h"
#include "esp_transport.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "homepulse/boot_guard.hpp"
#include "homepulse/runtime.hpp"
#include "homepulse/sht4x.hpp"
#include "lwip/sockets.h"
#include "mqtt_client.h"
#include "nvs.h"
#include "nvs_flash.h"
#include "sdkconfig.h"
#include "soc/soc_caps.h"
#include "sys/time.h"

#if CONFIG_HOMEPULSE_NETWORK_EMULATOR
#include "esp_eth.h"
#else
#include "esp_wifi.h"
#endif

namespace {

const char* const kLog = "homepulse";

#if CONFIG_HOMEPULSE_KIND_FAN
constexpr homepulse::Kind kKind = homepulse::Kind::Fan;
#elif CONFIG_HOMEPULSE_KIND_LIGHT
constexpr homepulse::Kind kKind = homepulse::Kind::Light;
#elif CONFIG_HOMEPULSE_KIND_SMART_PLUG
constexpr homepulse::Kind kKind = homepulse::Kind::SmartPlug;
#else
constexpr homepulse::Kind kKind = homepulse::Kind::Sensor;
#endif

constexpr TickType_t kLoopPeriod = pdMS_TO_TICKS(100);  // the longest tick() ever waits
constexpr UBaseType_t kInboxLength = 16;   // messages waiting for the device task; more are dropped
constexpr UBaseType_t kOutboxLength = 16;  // the same, for messages waiting to be sent
constexpr uint32_t kDeviceTaskStack = 8192;  // JSON parsing is the deep part
constexpr uint32_t kSenderTaskStack = 6144;  // encryption is the deep part
constexpr int kKeepAliveS = 10;
constexpr int kReconnectPauseMs = 1000;

// The certificate files, linked into the image by EMBED_TXTFILES (each ends in a zero byte).
extern const char ca_crt[] asm("_binary_ca_crt_start");
extern const char client_crt[] asm("_binary_client_crt_start");
extern const char client_key[] asm("_binary_client_key_start");

homepulse::Instant now() {
  timeval wall{};
  gettimeofday(&wall, nullptr);
  return {std::chrono::steady_clock::now(),
          static_cast<std::int64_t>(wall.tv_sec) * 1000 + wall.tv_usec / 1000};
}

// ---- boot history in NVS ------------------------------------------------------------------------
constexpr const char* kNvsNamespace = "homepulse";
constexpr const char* kNvsBootKey = "boot";

homepulse::BootHistory load_boot_history() {
  homepulse::BootHistory history;
  nvs_handle_t handle = 0;
  if (nvs_open(kNvsNamespace, NVS_READONLY, &handle) != ESP_OK) return history;  // first boot ever
  std::array<std::uint32_t, 2> stored{};
  std::size_t size = sizeof(stored);
  if (nvs_get_blob(handle, kNvsBootKey, stored.data(), &size) == ESP_OK && size == sizeof(stored)) {
    history.boot_count = stored[0];
    history.unstable_boots = stored[1];
  }
  nvs_close(handle);
  return history;
}

// NVS writes a new entry and only then retires the old one, so a power cut leaves either the old
// history or the new one, never half of each. Two writes per boot at most: flash wear is no issue.
void save_boot_history(const homepulse::BootHistory& history) {
  const std::array<std::uint32_t, 2> stored{history.boot_count, history.unstable_boots};
  nvs_handle_t handle = 0;
  esp_err_t result = nvs_open(kNvsNamespace, NVS_READWRITE, &handle);
  if (result == ESP_OK) {
    result = nvs_set_blob(handle, kNvsBootKey, stored.data(), sizeof(stored));
    if (result == ESP_OK) result = nvs_commit(handle);
    nvs_close(handle);
  }
  if (result != ESP_OK) ESP_LOGE(kLog, "could not save boot history: %s", esp_err_to_name(result));
}

// ---- between the MQTT task and the device task --------------------------------------------------
struct Arrival {
  bool connected{false};  // the broker accepted us; topic and payload are then empty
  std::string topic;
  std::string payload;
};

QueueHandle_t inbox = nullptr;
std::atomic<bool> broker_connected{false};

// Takes ownership. A full queue costs the newest message, never the device's memory.
void hand_over(std::unique_ptr<Arrival> arrival) {
  Arrival* raw = arrival.release();
  if (xQueueSend(inbox, &raw, 0) != pdTRUE) delete raw;
}

// ---- the runtime's way out to the broker --------------------------------------------------------
struct Departure {
  std::string topic;
  std::string payload;
  bool retain{false};
};

// Sending may block on a bad network, and the device task must never block. So a task of its own
// sends. esp_mqtt_client_enqueue does not block either, but its messages leave only when esp-mqtt's
// task next wakes up, which on a quiet connection takes up to a second.
class EspOutbox final : public homepulse::Outbox {
 public:
  void begin(esp_mqtt_client_handle_t client) {
    client_ = client;
    waiting_ = xQueueCreate(kOutboxLength, sizeof(Departure*));
    ESP_ERROR_CHECK(waiting_ == nullptr ? ESP_ERR_NO_MEM : ESP_OK);
    const BaseType_t created =
        xTaskCreate(&EspOutbox::send_all, "sender", kSenderTaskStack, this, 5, nullptr);
    ESP_ERROR_CHECK(created == pdPASS ? ESP_OK : ESP_ERR_NO_MEM);
  }

  void publish(const std::string& topic, const std::string& payload, const bool retain) override {
    if (!broker_connected) return;  // QoS 1 cannot help a message never sent
    auto departure = std::make_unique<Departure>(Departure{topic, payload, retain});
    Departure* raw = departure.get();
    if (xQueueSend(waiting_, &raw, 0) == pdTRUE) {
      departure.release();  // the sender task owns it now
    } else {
      ESP_LOGW(kLog, "the network is too slow: dropped a message for %s", topic.c_str());
    }
  }

 private:
  static void send_all(void* context) {
    const auto& self = *static_cast<EspOutbox*>(context);
    for (;;) {
      Departure* raw = nullptr;
      if (xQueueReceive(self.waiting_, &raw, portMAX_DELAY) != pdTRUE) continue;
      const std::unique_ptr<Departure> message(raw);
      if (!broker_connected) continue;  // it waited too long; the next report tells the hub more
      const int id = esp_mqtt_client_publish(self.client_, message->topic.c_str(), message->payload.data(),
                                             static_cast<int>(message->payload.size()), 1, message->retain ? 1 : 0);
      if (id < 0) ESP_LOGW(kLog, "could not send a message for %s", message->topic.c_str());
    }
  }

  esp_mqtt_client_handle_t client_{nullptr};
  QueueHandle_t waiting_{nullptr};
};

// ---- measurements -------------------------------------------------------------------------------
// What this board can really measure. Anything it cannot is left at kNoReading and reaches the hub
// as null; nothing here invents a value.
class ChipProbe final : public homepulse::Probe {
 public:
  void begin() {
#if CONFIG_HOMEPULSE_KIND_SENSOR
    gpio_config_t presence{};
    presence.pin_bit_mask = 1ULL << CONFIG_HOMEPULSE_PRESENCE_GPIO;
    presence.mode = GPIO_MODE_INPUT;
    presence.pull_down_en = GPIO_PULLDOWN_ENABLE;  // an unplugged detector reads "nobody"
    gpio_config(&presence);

    i2c_master_bus_config_t bus{};
    bus.i2c_port = I2C_NUM_0;
    bus.sda_io_num = static_cast<gpio_num_t>(CONFIG_HOMEPULSE_I2C_SDA_GPIO);
    bus.scl_io_num = static_cast<gpio_num_t>(CONFIG_HOMEPULSE_I2C_SCL_GPIO);
    bus.clk_source = I2C_CLK_SRC_DEFAULT;
    bus.glitch_ignore_cnt = 7;
    bus.flags.enable_internal_pullup = 1;
    i2c_master_bus_handle_t bus_handle = nullptr;
    i2c_device_config_t device{};
    device.dev_addr_length = I2C_ADDR_BIT_LEN_7;
    device.device_address = homepulse::kSht4xAddress;
    device.scl_speed_hz = 100000;
    if (i2c_new_master_bus(&bus, &bus_handle) != ESP_OK ||
        i2c_master_bus_add_device(bus_handle, &device, &sht4x_) != ESP_OK) {
      sht4x_ = nullptr;
      ESP_LOGE(kLog, "no I2C bus: temperature and humidity will be reported as missing");
    }
#elif SOC_TEMP_SENSOR_SUPPORTED
    // An actuator's temperature is its OWN temperature (it guards against overheating), and the
    // chip has a thermometer for exactly that. It is not the temperature of the room.
    temperature_sensor_config_t thermometer = TEMPERATURE_SENSOR_CONFIG_DEFAULT(-10, 80);
    if (temperature_sensor_install(&thermometer, &thermometer_) != ESP_OK ||
        temperature_sensor_enable(thermometer_) != ESP_OK) {
      thermometer_ = nullptr;
      ESP_LOGE(kLog, "no chip thermometer: the fan will lock out with sensor_timeout");
    }
#endif
  }

  homepulse::Reading read(const homepulse::State& state, std::chrono::milliseconds) override {
    homepulse::Reading reading;
    // No current sensor on this board: report what the load should draw in this state.
    reading.power_w = homepulse::expected_power_w(kKind, state);
#if CONFIG_HOMEPULSE_KIND_SENSOR
    reading.present = gpio_get_level(static_cast<gpio_num_t>(CONFIG_HOMEPULSE_PRESENCE_GPIO)) != 0;
    homepulse::Climate climate;
    if (read_sht4x(climate)) {
      reading.temperature_c = climate.temperature_c;
      reading.humidity_pct = climate.humidity_pct;
    }
#elif SOC_TEMP_SENSOR_SUPPORTED
    float celsius = 0.0F;
    if (thermometer_ != nullptr && temperature_sensor_get_celsius(thermometer_, &celsius) == ESP_OK) {
      reading.temperature_c = celsius;
    }
#endif
    return reading;
  }

 private:
#if CONFIG_HOMEPULSE_KIND_SENSOR
  // About 12 ms, most of it waiting for the conversion. The device task can afford that once per
  // telemetry period; it could not afford a bus that hangs, hence the short timeouts.
  bool read_sht4x(homepulse::Climate& climate) {
    if (sht4x_ == nullptr) return false;
    constexpr int kTimeoutMs = 20;
    const std::uint8_t command = homepulse::kSht4xMeasureHighPrecision;
    if (i2c_master_transmit(sht4x_, &command, 1, kTimeoutMs) != ESP_OK) return false;
    vTaskDelay(pdMS_TO_TICKS(10) + 1);
    std::array<std::uint8_t, homepulse::kSht4xFrameBytes> frame{};
    if (i2c_master_receive(sht4x_, frame.data(), frame.size(), kTimeoutMs) != ESP_OK) return false;
    return homepulse::decode_sht4x(frame, climate);
  }

  i2c_master_dev_handle_t sht4x_{nullptr};
#elif SOC_TEMP_SENSOR_SUPPORTED
  temperature_sensor_handle_t thermometer_{nullptr};
#endif
};

// ---- the output pin -----------------------------------------------------------------------------
#if !CONFIG_HOMEPULSE_KIND_SENSOR
constexpr auto kOutputPin = static_cast<gpio_num_t>(CONFIG_HOMEPULSE_OUTPUT_GPIO);
constexpr ledc_timer_bit_t kPwmBits = LEDC_TIMER_10_BIT;
constexpr uint32_t kPwmFull = (1U << 10U) - 1U;

void output_begin() {
#if CONFIG_HOMEPULSE_KIND_FAN
  ledc_timer_config_t timer{};
  timer.speed_mode = LEDC_LOW_SPEED_MODE;
  timer.duty_resolution = kPwmBits;
  timer.timer_num = LEDC_TIMER_0;
  timer.freq_hz = 1000;
  timer.clk_cfg = LEDC_AUTO_CLK;
  ESP_ERROR_CHECK(ledc_timer_config(&timer));
  ledc_channel_config_t channel{};
  channel.gpio_num = kOutputPin;
  channel.speed_mode = LEDC_LOW_SPEED_MODE;
  channel.channel = LEDC_CHANNEL_0;
  channel.timer_sel = LEDC_TIMER_0;
  channel.duty = 0;  // a device that has just received power is off
  ESP_ERROR_CHECK(ledc_channel_config(&channel));
#else
  gpio_config_t output{};
  output.pin_bit_mask = 1ULL << CONFIG_HOMEPULSE_OUTPUT_GPIO;
  output.mode = GPIO_MODE_OUTPUT;
  ESP_ERROR_CHECK(gpio_config(&output));
  gpio_set_level(kOutputPin, 0);
#endif
}

// Makes the pin say what the state machine says. Called after every step of the device task, so
// the pin can never be left behind by a path somebody forgot.
void output_apply(const homepulse::State& state) {
#if CONFIG_HOMEPULSE_KIND_FAN
  const auto level = static_cast<uint32_t>(homepulse::is_on(state) ? state.level : 0);
  const uint32_t duty = kPwmFull * level / static_cast<uint32_t>(homepulse::kMaxLevel);
  ledc_set_duty(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_0, duty);
  ledc_update_duty(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_0);
#else
  gpio_set_level(kOutputPin, homepulse::is_on(state) ? 1 : 0);
#endif
}
#else
void output_begin() {}
void output_apply(const homepulse::State&) {}
#endif

// ---- network and time ---------------------------------------------------------------------------
#if CONFIG_HOMEPULSE_NETWORK_EMULATOR
// The chip emulator has no radio, but it has a wired network card. Only ../emulator-test uses this.
void link_begin() {
  const esp_netif_config_t netif_config = ESP_NETIF_DEFAULT_ETH();
  esp_netif_t* netif = esp_netif_new(&netif_config);
  const eth_mac_config_t mac_config = ETH_MAC_DEFAULT_CONFIG();
  eth_phy_config_t phy_config = ETH_PHY_DEFAULT_CONFIG();
  phy_config.autonego_timeout_ms = 100;
  const esp_eth_config_t config =
      ETH_DEFAULT_CONFIG(esp_eth_mac_new_openeth(&mac_config), esp_eth_phy_new_dp83848(&phy_config));
  esp_eth_handle_t card = nullptr;
  ESP_ERROR_CHECK(esp_eth_driver_install(&config, &card));
  ESP_ERROR_CHECK(esp_netif_attach(netif, esp_eth_new_netif_glue(card)));
  ESP_ERROR_CHECK(esp_eth_start(card));
}
#else
void on_wifi_event(void*, esp_event_base_t base, int32_t id, void*) {
  // Start connecting, and keep trying for ever: a device that gives up on Wi-Fi is a brick.
  const bool begin = base == WIFI_EVENT && id == WIFI_EVENT_STA_START;
  const bool lost = base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED;
  if (begin || lost) esp_wifi_connect();
}

void link_begin() {
  esp_netif_create_default_wifi_sta();
  const wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
  ESP_ERROR_CHECK(esp_wifi_init(&init));
  ESP_ERROR_CHECK(esp_event_handler_instance_register(WIFI_EVENT, ESP_EVENT_ANY_ID, &on_wifi_event,
                                                      nullptr, nullptr));
  wifi_config_t wifi{};
  std::strncpy(reinterpret_cast<char*>(wifi.sta.ssid), CONFIG_HOMEPULSE_WIFI_SSID,
               sizeof(wifi.sta.ssid) - 1);
  std::strncpy(reinterpret_cast<char*>(wifi.sta.password), CONFIG_HOMEPULSE_WIFI_PASSWORD,
               sizeof(wifi.sta.password) - 1);
  wifi.sta.threshold.authmode = WIFI_AUTH_WPA2_PSK;  // never join an open network of the same name
  ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
  ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &wifi));
  // By default the radio sleeps between beacons, and a command waits at the access point until it
  // wakes. These devices have mains or USB power: stay awake.
  ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));
  ESP_ERROR_CHECK(esp_wifi_start());
}
#endif

void network_begin() {
  ESP_ERROR_CHECK(esp_netif_init());
  ESP_ERROR_CHECK(esp_event_loop_create_default());
  link_begin();
  // Real time arrives whenever the server answers. Until then the clock reads near zero: commands
  // are not treated as expired (the comparison in the runtime needs our clock to be AHEAD of the
  // deadline), and the boot guard does not use the clock at all.
  const esp_sntp_config_t sntp = ESP_NETIF_SNTP_DEFAULT_CONFIG(CONFIG_HOMEPULSE_NTP_SERVER);
  esp_netif_sntp_init(&sntp);
}

// ---- MQTT ---------------------------------------------------------------------------------------
struct Topics {
  std::string commands;
  std::string status;
};
Topics topics;

// Send small messages at once. Otherwise TCP holds the answer to a command back until the broker has
// confirmed the receipt that went out just before it. A new connection is a new socket, so this runs
// after every connect.
void send_at_once(esp_transport_handle_t transport) {
  const int yes = 1;
  const int socket = esp_transport_get_socket(transport);
  if (socket < 0 || setsockopt(socket, IPPROTO_TCP, TCP_NODELAY, &yes, sizeof(yes)) != 0) {
    ESP_LOGE(kLog, "could not set TCP_NODELAY: answers will be slow");
  }
}

// Runs in esp-mqtt's task. Decides nothing: it subscribes, and hands what arrived to the device
// task. Nothing may unwind into the C library, so the body is wrapped.
void on_mqtt_event(void*, esp_event_base_t, int32_t id, void* data) {
  const auto* event = static_cast<esp_mqtt_event_handle_t>(data);
  try {
    static esp_transport_handle_t transport = nullptr;
    switch (static_cast<esp_mqtt_event_id_t>(id)) {
      case MQTT_EVENT_BEFORE_CONNECT:  // the only moment at which esp-mqtt allows this call
        transport = esp_mqtt_client_get_transport(event->client, const_cast<char*>(MQTT_OVER_SSL_SCHEME));
        break;
      case MQTT_EVENT_CONNECTED: {
        send_at_once(transport);
        broker_connected = true;
        esp_mqtt_client_subscribe_single(event->client, topics.commands.c_str(), 1);
        esp_mqtt_client_subscribe_single(event->client, homepulse::kHeartbeatTopic, 1);
        auto arrival = std::make_unique<Arrival>();
        arrival->connected = true;
        hand_over(std::move(arrival));
        break;
      }
      case MQTT_EVENT_DISCONNECTED:
        broker_connected = false;
        break;
      case MQTT_EVENT_DATA: {
        // A message split over several events is larger than anything this device understands.
        const bool whole = event->current_data_offset == 0 && event->data_len == event->total_data_len;
        const auto size = static_cast<std::size_t>(event->data_len);
        if (!whole || size == 0 || size > homepulse::kMaxPayloadBytes) break;
        auto arrival = std::make_unique<Arrival>();
        arrival->topic.assign(event->topic, static_cast<std::size_t>(event->topic_len));
        arrival->payload.assign(event->data, size);
        hand_over(std::move(arrival));
        break;
      }
      default:
        break;
    }
  } catch (...) {
    ESP_LOGE(kLog, "dropped an MQTT event (out of memory?)");
  }
}

esp_mqtt_client_handle_t mqtt_begin(const std::string& will) {
  static const std::string client_id = std::string("homepulse-") + CONFIG_HOMEPULSE_DEVICE_ID;
  static const std::string last_will = will;  // "offline", published by the broker if we vanish
  esp_mqtt_client_config_t config{};
  config.broker.address.uri = CONFIG_HOMEPULSE_BROKER_URI;
  config.broker.verification.certificate = ca_crt;  // the only authority this device trusts
  config.credentials.client_id = client_id.c_str();
  config.credentials.authentication.certificate = client_crt;  // who this device is
  config.credentials.authentication.key = client_key;
  config.session.keepalive = kKeepAliveS;
  config.session.last_will.topic = topics.status.c_str();
  config.session.last_will.msg = last_will.c_str();
  config.session.last_will.msg_len = static_cast<int>(last_will.size());
  config.session.last_will.qos = 1;
  config.session.last_will.retain = 1;
  // The first attempt always fails: the network is still coming up. The default pause is 10 s.
  config.network.reconnect_timeout_ms = kReconnectPauseMs;
  config.buffer.size = 2048;  // one whole command (at most 1024 bytes) plus its topic
  esp_mqtt_client_handle_t client = esp_mqtt_client_init(&config);
  ESP_ERROR_CHECK(client == nullptr ? ESP_FAIL : ESP_OK);
  ESP_ERROR_CHECK(esp_mqtt_client_register_event(client, MQTT_EVENT_ANY, &on_mqtt_event, nullptr));
  ESP_ERROR_CHECK(esp_mqtt_client_start(client));  // connects, and reconnects, from its own task
  return client;
}

// ---- the device task: the only code that touches the runtime ------------------------------------
void device_task(void* context) {
  auto& runtime = *static_cast<homepulse::DeviceRuntime*>(context);
  // If this loop ever stops turning, the watchdog restarts the chip, and the boot guard counts it.
  ESP_ERROR_CHECK(esp_task_wdt_add(nullptr));
  for (;;) {
    Arrival* raw = nullptr;
    if (xQueueReceive(inbox, &raw, kLoopPeriod) == pdTRUE) {
      const std::unique_ptr<Arrival> arrival(raw);
      if (arrival->connected) {
        runtime.on_connected();
      } else {
        runtime.on_message(arrival->topic, arrival->payload, now());
      }
    }
    runtime.tick(now());
    output_apply(runtime.state());
    esp_task_wdt_reset();
  }
}

}  // namespace

extern "C" void app_main() {
  // 1. Count this boot BEFORE anything that might crash, or the crash is not counted.
  esp_err_t nvs = nvs_flash_init();
  if (nvs == ESP_ERR_NVS_NO_FREE_PAGES || nvs == ESP_ERR_NVS_NEW_VERSION_FOUND) {
    ESP_ERROR_CHECK(nvs_flash_erase());
    nvs = nvs_flash_init();
  }
  ESP_ERROR_CHECK(nvs);
  static homepulse::BootHistory boot = load_boot_history();
  const bool boot_loop = homepulse::register_boot(boot);
  save_boot_history(boot);
  ESP_LOGI(kLog, "boot=%u device=%s", static_cast<unsigned>(boot.boot_count),
           CONFIG_HOMEPULSE_DEVICE_ID);
  if (boot_loop) ESP_LOGE(kLog, "boot loop detected: safe mode until an explicit off command");

  // 2. The output is off before anything else is alive.
  output_begin();

  // 3. The runtime, with this chip's parts plugged in. These objects live for ever.
  static EspOutbox outbox;
  static ChipProbe probe;
  probe.begin();
  homepulse::RuntimeConfig config;
  config.device_id = CONFIG_HOMEPULSE_DEVICE_ID;
  config.kind = kKind;
  config.hub_timeout = std::chrono::seconds(CONFIG_HOMEPULSE_HUB_TIMEOUT_S);
  static homepulse::DeviceRuntime runtime(config, outbox, probe, boot.boot_count, boot_loop, now());
  runtime.on_stable = [] {
    homepulse::mark_stable(boot);  // this start held, or a person released the lockout
    save_boot_history(boot);
  };
  topics.commands = runtime.topic("commands");
  topics.status = runtime.topic("status");

  // 4. The network. Nothing below this line can block the device task.
  inbox = xQueueCreate(kInboxLength, sizeof(Arrival*));
  ESP_ERROR_CHECK(inbox == nullptr ? ESP_ERR_NO_MEM : ESP_OK);
  network_begin();
  outbox.begin(mqtt_begin(runtime.status_payload(false)));

  // 5. From here on, only the device task touches the runtime.
  const BaseType_t created =
      xTaskCreate(&device_task, "device", kDeviceTaskStack, &runtime, 5, nullptr);
  ESP_ERROR_CHECK(created == pdPASS ? ESP_OK : ESP_ERR_NO_MEM);
}
