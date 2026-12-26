# Thử trên thiết bị thật — checklist

Hai việc trong tài liệu này **chưa được làm**, vì chúng cần thiết bị vật lý. Mọi thứ khác trong repo đã được chạy; hai việc này thì chưa ai chạy. File này để bạn làm và ghi lại kết quả.

## Phần 1 — Điện thoại thật (khoảng 15 phút)

Đã kiểm: bố cục ở khung 390 px trong Chrome giả lập (không tràn ngang, đủ 3 tab, chữ biểu đồ 13 px).
Chưa kiểm: bất kỳ điều gì trên một chiếc điện thoại.

Chuẩn bị: máy tính và điện thoại cùng mạng Wi-Fi; `docker compose up -d`; tìm IP máy tính (`ipconfig`); tường lửa Windows cho phép cổng 8080.

| # | Việc | Kỳ vọng | Kết quả |
|---|---|---|---|
| 1 | Mở `http://<IP>:8080` trên điện thoại | Trang đăng nhập hiện ra | |
| 2 | Đăng nhập | Thấy thẻ thiết bị, pill "Live" xanh | |
| 3 | Bấm "Turn on" ổ cắm | "Waiting…" rồi "On" trong khoảng 1 giây | |
| 4 | Chạm các nút tốc độ quạt bằng ngón cái | Bấm trúng, không phải phóng to | |
| 5 | Xoay ngang máy | Bố cục không vỡ | |
| 6 | Chuyển tab Activity, More | Nội dung đổi, thanh tab không che nội dung cuối | |
| 7 | Tắt Wi-Fi điện thoại 10 giây rồi bật lại | Băng đỏ "No connection to the hub", rồi tự "Live" lại | |
| 8 | Khóa màn hình 1 phút rồi mở | Tự nối lại, số liệu đúng | |
| 9 | Mở `/3d.html` | Ngôi nhà 3D hiện; xoay bằng một ngón, phóng bằng hai ngón, chạm vào thiết bị thì có thẻ giải thích | |
| 10 | Bấm một nút Demo | Biểu đồ và trạng thái chạy theo | |
| 11 | Safari trên iPhone (nếu có) | Như trên. Đây là trình duyệt có nhiều khác biệt nhất | |

Điều đã biết trước là **không** hoạt động qua HTTP trong mạng LAN: nút "Cài đặt ứng dụng" (PWA) và thông báo hệ thống. Cả hai cần HTTPS. Muốn thử: đặt Caddy phía trước hub với chứng chỉ nội bộ và đặt `HOMEPULSE_COOKIE_SECURE=1`.

## Phần 2 — Phần cứng thật

### Đã có (13/11/2026)

| Việc | Bằng chứng | Chạy lại bằng |
|---|---|---|
| Lõi biên dịch cho ARM Cortex-M0+, M3, M4F, M33, không exception, không RTTI, không phụ thuộc thư viện C++; khoảng 1 KB mã, 0 byte RAM tĩnh | `ok` cho cả bốn họ | `tools/cross-compile-core.sh` (job CI `core-on-microcontrollers`) |
| Firmware của cả năm thiết bị biên dịch cho đúng chip của từng cái (ESP32-C6, ESP32-C3), từ **cùng** các file `fsm.cpp`, `boot_guard.cpp`, `sht4x.cpp`, `runtime.cpp` mà unit test chạy | 5 ảnh firmware, 1,13–1,21 MB | `firmware/esp32/build.sh` (job CI `firmware-esp32`) |
| Bộ canh boot không cần giờ thực: đếm số lần khởi động chưa ổn định, xóa khi đã chạy 30 giây | Unit test + thử trực tiếp trên bộ mô phỏng | `ctest`; nút "Fan keeps crashing" |
| Số đo đi qua interface `Probe`: bộ mô phỏng dùng `SimulatedRoom`, firmware dùng cảm biến thật; không đo được thì gửi `null` | Unit test | `ctest` |
| Cấu trúc hai luồng + hàng đợi của bộ mô phỏng trùng với hai task + queue của firmware | Đọc `mqtt_device.cpp` cạnh `firmware/esp32/main/main.cpp` | — |

### Chưa có

**Chưa có dòng nào của firmware từng chạy trên một con chip.** Biên dịch được nghĩa là kiểu dữ liệu, API và kích
thước khớp. Nó không nói gì về Wi-Fi, TLS, thời gian thực, RAM lúc chạy hay dây nối.

Thiết bị nào dùng chip nào, và vì sao: `firmware/esp32/README.md`.

### Thứ tự thử trên board

1. Mua một board ESP32-C6-DevKitC-1 (hoặc ESP32-C3-DevKitM-1 cho đèn/ổ cắm). Nạp `plug-demo-01` hoặc `light-desk-01`
   trước: ít phần cứng nhất, chỉ một LED.
2. Cấp chứng chỉ thật cho thiết bị và cấp lại chứng chỉ broker có tên mà board gọi được (xem
   `firmware/esp32/main/certs/README.md`). Mở cổng 8883 của máy chạy Docker cho mạng LAN.
3. `idf.py -B build/<thiết bị> menuconfig`: Wi-Fi, địa chỉ broker, số chân. Rồi `flash monitor`.
4. Thiết bị phải hiện "online" trên dashboard. Bấm bật/tắt: LED phải theo.
5. Rút nguồn: hub phải báo offline trong khoảng 15 giây. Cắm lại: thiết bị trở lại ở trạng thái tắt, số boot tăng 1.
6. Rút và cắm 5 lần liên tiếp, mỗi lần dưới 30 giây: thiết bị phải tự khóa với `boot_loop`.
7. Với ổ cắm: tắt hub 15 phút (hoặc đặt `HOMEPULSE_HUB_TIMEOUT_S` nhỏ): relay phải tự nhả.
8. Sau cùng mới tới quạt (PWM) và cảm biến (SHT4x, chân presence).

### Điều cần đo và ghi lại

| Phép đo | Vì sao |
|---|---|
| RAM tự do nhỏ nhất sau một giờ chạy (`esp_get_minimum_free_heap_size`) | Bắt tay TLS và JSON là hai khoản tốn RAM lớn nhất; `std::string` có thể làm phân mảnh heap |
| Mức dùng stack cao nhất của task `device` (`uxTaskGetStackHighWaterMark`) | 8 KB là ước lượng, chưa đo |
| Thời gian từ cấp điện tới message `status online` đầu tiên | So với giả định "khởi động lại trong 0,5 giây" của bộ mô phỏng; Wi-Fi + TLS thật mất vài giây |
| Thời gian từ rút dây tới khi hub báo offline | Kiểm keep-alive 10 giây và Last Will trên Wi-Fi thật |
| Chu kỳ dài nhất giữa hai lần `tick()` | Lời hứa "logic an toàn chạy mỗi 100 ms dù mạng làm gì" phải được đo, không chỉ được thiết kế |
| Nhiệt độ chip so với nhiệt độ phòng khi quạt chạy | Ngưỡng 60 °C đang áp vào nhiệt độ chip; cần biết nó cách nhiệt độ thật bao xa |

## Phần 3 — Chip nào cho loại thiết bị nào (ngoài phạm vi HomePulse)

Sóng vô tuyến quyết định chip:

| Loại thiết bị | Sóng | Chip thường gặp | Hệ điều hành / SDK |
|---|---|---|---|
| Ổ cắm, quạt, đèn, thiết bị cắm điện | Wi-Fi (+ BLE để cài đặt) | Espressif ESP32-C3 / C6 (RISC-V), ESP32-S3 (Xtensa); hàng giá rẻ: Beken BK7231, Realtek RTL87xx | FreeRTOS (ESP-IDF) |
| Cảm biến chạy pin, công tắc, khóa | Thread / Zigbee / BLE (IEEE 802.15.4) | Nordic nRF52840, nRF54L; Silicon Labs EFR32MG24; ESP32-H2 / C6; TI CC2652 | Zephyr (Nordic), FreeRTOS, SDK của hãng |
| Thiết bị gia dụng, công nghiệp | CAN, RS-485, Ethernet | STM32 (G0, F4, H7), NXP, Renesas RA, Infineon | FreeRTOS, Zephyr, ThreadX |
| Ô tô | CAN, LIN, Ethernet | Infineon AURIX, NXP S32K, Renesas RH850 | AUTOSAR; chuẩn MISRA |
| Hub, gateway, border router | Wi-Fi/Ethernet + radio 802.15.4 | ARM Cortex-A: Raspberry Pi, NXP i.MX, STM32MP1 | Linux |

Chuẩn chung của ngành cho thiết bị bán lẻ mới là **Matter** (chạy trên Wi-Fi hoặc Thread). HomePulse dùng
MQTT + TLS, phổ biến ở hệ tự xây và công nghiệp.

Mã của HomePulse khớp tới đâu với từng nhóm:

| Lớp | ESP32-C3 / C6 | nRF / EFR32 (Thread, pin) | STM32 nhỏ (Cortex-M0+) | Linux ARM64 |
|---|---|---|---|---|
| `homepulse_core` | Biên dịch và link trong firmware | Biên dịch (M4F, M33) | Biên dịch (M0+, M3) | Chạy |
| `homepulse_runtime` | Biên dịch và link trong firmware | Chưa thử; JSON và `std::string` tốn pin và RAM, nên đổi sang CBOR | Không khớp: cần bộ đệm tĩnh, bỏ `nlohmann::json` | Chạy |
| Lớp vỏ | `firmware/esp32/main/main.cpp` | Chưa viết (Zephyr, MQTT-SN hoặc Matter) | Chưa viết | `mqtt_device.cpp` |

Năm quy tắc giữ cho mã tương thích, đang được CI kiểm ở mức biên dịch:

1. `homepulse_core` không heap, không exception, không RTTI, không `<iostream>`, không `<string>`.
2. Kiểu có độ rộng cố định (`std::int64_t`, `std::uint32_t`) ở mọi thứ được lưu hoặc gửi đi.
3. `float` chứ không `double` trong lõi: FPU của Cortex-M4F chỉ có độ chính xác đơn.
4. Thời gian, mạng và số đo luôn được truyền vào (`Instant`, `Outbox`, `Probe`), không gọi trực tiếp.
5. Không gọi hàm chặn trong luồng (task) chạy logic an toàn.
