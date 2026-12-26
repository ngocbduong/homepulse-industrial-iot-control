# HomePulse firmware cho họ ESP32

**Trạng thái: biên dịch được cho đúng chip của từng thiết bị. Chưa từng chạy trên board thật.**

Firmware này không phải một bản viết lại. Nó biên dịch **đúng các file** mà bộ mô phỏng và unit test dùng:

| File dùng chung (trong `device-simulator/`) | Vai trò | Kiểm bằng |
|---|---|---|
| `src/fsm.cpp` | Mọi luật an toàn: `step(kind, state, event)` | 29 test trên PC |
| `src/boot_guard.cpp` | Phát hiện vòng lặp khởi động, không cần giờ thực | (trong 29 test trên) |
| `src/sht4x.cpp` | Đổi 6 byte của cảm biến SHT4x thành °C và %, kiểm checksum | 5 test trên PC |
| `src/runtime.cpp` | Lệnh, ACK, hạn dùng, watchdog hub, telemetry | 27 test trên PC |

Chỉ `main/main.cpp` là riêng của chip. Nó không quyết định gì, chỉ nối dây:

| Bộ mô phỏng (Linux) | Firmware (ESP32) |
|---|---|
| Luồng mạng | Task riêng của esp-mqtt |
| `Inbox` (mutex + condition variable) | Queue của FreeRTOS |
| Luồng chính | Task `device`: chủ duy nhất của runtime, gọi `tick()` mỗi 100 ms |
| `MosquittoOutbox` | `esp_mqtt_client_enqueue` (không chặn) |
| File lịch sử boot | 8 byte trong NVS |
| `SimulatedRoom` | `ChipProbe`: SHT4x qua I2C, chân presence, nhiệt kế trong chip |
| (không có gì để điều khiển) | Chân relay, hoặc PWM cho quạt |

## Thiết bị nào, chip nào

Khai báo trong `devices/targets.txt`; `build.sh` đọc file đó.

| Thiết bị | Chip | Vì sao chip này | Phần cứng nối vào |
|---|---|---|---|
| `fan-livingroom-01` | ESP32-C6 | Cần PWM; có sẵn Wi-Fi 6 và sóng 802.15.4 nếu sau này chuyển sang Thread/Matter | Chân output: PWM 1 kHz, 3 mức (33/67/100 %) |
| `light-desk-01` | ESP32-C3 | Chỉ cần một chân bật/tắt; C3 là chip Wi-Fi RISC-V rẻ nhất của họ này | Chân output: mức cao = bật |
| `plug-demo-01` | ESP32-C3 | Cùng lớp chip với ổ cắm thương mại (ESP8685 là C3 đóng gói nhỏ) | Chân output: relay |
| `sensor-livingroom-01`, `-02` | ESP32-C6 | Cần I2C và một chân vào; cấp nguồn qua USB | SHT4x (địa chỉ 0x44), chân presence (PIR/radar) |
| Hub | Raspberry Pi 4/5 hoặc máy Linux ARM64 bất kỳ | Chạy Python, SQLite và Mosquitto trong Docker | Không thuộc thư mục này; xem `docker-compose.yml` |

Hai điều cần nói thẳng về lựa chọn này:

- **Cảm biến chạy pin thì không dùng chip này và không dùng giao thức này.** MQTT qua TLS trên Wi-Fi giữ kết nối
  liên tục, pin không trụ được nhiều tháng. Cảm biến chạy pin trên thị trường dùng Thread hoặc Zigbee trên
  Nordic nRF52840/nRF54L, Silicon Labs EFR32 hoặc ESP32-H2, và ngủ gần hết thời gian. Cảm biến ở đây cắm USB.
- **Ổ cắm 230 V là việc của người có chuyên môn điện.** Firmware chỉ kéo một chân lên mức cao. Mạch relay, cách ly
  và vỏ hộp nằm ngoài phạm vi; khi học hãy nối một đèn LED.

## Mỗi thiết bị đo được gì

Giá trị không đo được đi lên hub là `null`. Firmware không bịa số.

| Thiết bị | `temperatureC` | `humidityPct` | `powerW` | Presence |
|---|---|---|---|---|
| Quạt, đèn, ổ cắm | Nhiệt độ **của chính chip** (dùng để tự bảo vệ quá nhiệt, không phải nhiệt độ phòng) | `null` | Ước tính theo trạng thái; board không có cảm biến dòng | — |
| Cảm biến | SHT4x; `null` nếu không trả lời hoặc sai checksum | SHT4x; như trên | 0 | Chân vào, mức cao = có người |

Hệ quả cần biết khi chạy với hub: luật "cả hai cảm biến hỏng thì lấy nhiệt độ từ quạt" sẽ nhận nhiệt độ của chip
quạt, thường cao hơn nhiệt độ phòng. Trên bộ mô phỏng không có khác biệt này.

## Build

Cần Docker. Không cần cài ESP-IDF lên máy.

```
docker run --rm -v "${PWD}:/project" -w /project/firmware/esp32 espressif/idf:release-v5.3 bash build.sh
docker run --rm -v "${PWD}:/project" -w /project/firmware/esp32 espressif/idf:release-v5.3 bash build.sh plug-demo-01
```

Chạy từ thư mục gốc của repo (firmware cần cả `device-simulator/`). Lần đầu `build.sh` tạo chứng chỉ **giả** trong
`main/certs/` để link được; broker nào cũng từ chối chúng. Chứng chỉ thật: xem `main/certs/README.md`.

Cấu hình Wi-Fi, địa chỉ broker và số chân: `idf.py -B build/<thiết bị> menuconfig`, mục "HomePulse device".
File `sdkconfig` sinh ra chứa mật khẩu Wi-Fi và không được commit.

## Kết quả build

Đo ngày 13/11/2026 trong image `espressif/idf:release-v5.3` (GCC 13.2), cờ `-Wall -Wextra -Werror` cho mã của
HomePulse, chứng chỉ giả:

| Thiết bị | Chip | Ảnh firmware | Phân vùng ứng dụng còn trống |
|---|---|---|---|
| `fan-livingroom-01` | ESP32-C6 | 1 202 481 byte | 22 % |
| `light-desk-01` | ESP32-C3 | 1 132 500 byte | 26 % |
| `plug-demo-01` | ESP32-C3 | 1 132 500 byte | 26 % |
| `sensor-livingroom-01` | ESP32-C6 | 1 214 893 byte | 21 % |
| `sensor-livingroom-02` | ESP32-C6 | 1 214 893 byte | 21 % |

Gần như toàn bộ 1,1–1,2 MB là Wi-Fi, TLS và thư viện chuẩn; phần lõi của HomePulse khoảng 1 KB. Các số này cho
biết firmware **vừa** flash 4 MB. Chúng không cho biết RAM lúc chạy: phải đo trên board.

## Chưa làm, và phải làm trước khi tin firmware này

1. **Nạp lên board và chạy.** Mọi thứ trong `main.cpp` (Wi-Fi, TLS, NVS, I2C, PWM, watchdog) mới chỉ qua trình biên
   dịch. Thứ tự thử: xem `docs/CHECKLIST_THIET_BI_THAT.md`.
2. **Tên máy của broker.** Chứng chỉ broker của Docker stack cấp cho tên dùng trong mạng Docker. Board thật gọi
   broker bằng tên khác, nên cần cấp lại chứng chỉ có tên đó.
3. **Giờ thực.** Trước khi SNTP trả lời, đồng hồ gần 0: lệnh không bị coi là hết hạn, và hub thay
   `timestampMs` bằng giờ nó nhận được. Bộ canh boot không dùng đồng hồ nên không bị ảnh hưởng.
4. **Bảo mật của sản phẩm thật:** flash encryption, secure boot, cấp chứng chỉ riêng cho từng thiết bị lúc sản xuất,
   cập nhật OTA có chữ ký. Chưa có cái nào.
5. **Dây cứng cho an toàn.** Bảo vệ quá nhiệt và quá dòng ở đây là phần mềm. Thiết bị thật cần cầu chì nhiệt và
   cầu chì dòng độc lập với vi điều khiển.
