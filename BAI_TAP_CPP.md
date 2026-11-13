# Bài tập C++ — tự viết lại phần chịu lỗi của thiết bị

Phần C++ trong v0.4 đã được viết sẵn và đang chạy. File này tách nó thành 8 bài tập để bạn **tự viết lại từ bản v0.3**, rồi dùng chính bộ test của v0.4 để chấm.

Lời giải được chia ba lớp: `fsm.cpp` (máy trạng thái thuần), `runtime.cpp` (message và thời gian), `mqtt_device.cpp` (file thực thi mỏng). Bạn có thể làm Bài 1–6 theo cách đơn giản trong một file như v0.3, rồi dùng Bài 7–8 để tách lớp.

## Cách làm

Bộ test của lời giải chính là đề bài: 61 test mô tả chính xác thiết bị phải làm gì. Bạn giữ header và test, xóa phần hiện thực, rồi viết lại cho tới khi mọi test xanh.

1. Tạo thư mục làm bài và xóa phần hiện thực:

   ```bash
   cp -r homepulse-v0.4-clients homepulse-practice
   cd homepulse-practice/device-simulator
   rm src/fsm.cpp src/runtime.cpp src/boot_guard.cpp      # giữ include/ và tests/
   ```

2. Viết lại ba file đó. Build chạy luôn bộ test; test hỏng thì không ra image:

   ```bash
   cd .. && docker compose build fan-device
   ```

   Thứ tự nên làm: `boot_guard.cpp` (Bài 3, nhỏ nhất) → `fsm.cpp` (Bài 7) → `runtime.cpp` (Bài 2, 4, 6, 8). Bài 1 và 5 nằm trong `mqtt_device.cpp`; đọc hiểu là đủ, hoặc xóa thân hàm `Device::run()` và viết lại.

3. Khi 61 test xanh, chạy cả hệ thống và chấm bằng các nút **Break it** trên dashboard (`http://localhost:8080`):

   ```bash
   docker compose down -v && docker compose up -d --build
   ```

4. Bí thì mở lời giải ở `homepulse-v0.4-clients/device-simulator/`. Đọc xong hãy đóng lại và tự gõ, đừng chép.

Muốn thấy mã trước khi sửa, đọc `homepulse-v0.3-mqtt-cpp/device-simulator/src/`. Mục "Vấn đề ở v0.3" trong mỗi bài chỉ vào đúng chỗ đó.

Hợp đồng với hub (không được đổi, vì hub của v0.4 đã viết theo nó):

| Thứ | Giá trị |
|---|---|
| Telemetry | thêm trường `"bootId": <số nguyên>` ở cấp ngoài cùng |
| Lệnh từ hub | có trường `"expires_at_ms"` (mili giây Unix) |
| Topic trạng thái | `homepulse/devices/{id}/status`, payload `{"online": true|false, "bootId": n}`, retained, QoS 1 |
| Nhịp tim của hub | `homepulse/hub/heartbeat`, hub phát mỗi 2 giây khi nó còn sống |
| Lỗi mới | `fault: "boot_loop"` |

---

## Bài 1 — Một luồng duy nhất (sửa data race)

**Vấn đề ở v0.3:** `mosquitto_loop_start()` chạy callback trên luồng thứ hai; luồng chính cũng gọi `device_.sample()`. Hai luồng cùng ghi `device_` không có khóa.

**Việc cần làm:** bỏ `mosquitto_loop_start()`. Trong vòng lặp chính, gọi `mosquitto_loop(client, 100, 1)`; callback khi đó chạy trên chính luồng chính. Dùng `std::chrono::steady_clock` để giữ nhịp telemetry. Khi `mosquitto_loop` trả lỗi: chờ 1 giây rồi `mosquitto_reconnect`.

**Câu hỏi phỏng vấn:** vì sao cách này tốt hơn thêm một `std::mutex`? Khi nào thì buộc phải dùng hai luồng và hàng đợi (gợi ý: một thao tác chặn lâu, hoặc ngắt phần cứng)?

**Cách kiểm:** trước khi sửa, build v0.3 với `-fsanitize=thread` và gửi vài lệnh để thấy báo cáo data race. Sau khi sửa, báo cáo biến mất.

**Lời giải:** `src/mqtt_device.cpp`, vòng lặp trong `Device::run()`.

## Bài 2 — Bộ nhớ câu trả lời có trần

**Vấn đề ở v0.3:** `std::map<std::string, json> acknowledgements_` lớn mãi. Ai gửi lệnh với ID ngẫu nhiên là làm thiết bị cạn RAM.

**Việc cần làm:** lớp `AckCache` với `std::array` 32 phần tử, ghi đè phần tử cũ nhất. Từ chối (bỏ qua) ID dài hơn 40 ký tự; **không cắt bớt** ID.

**Câu hỏi phỏng vấn:** vì sao 32 là đủ? (Gợi ý: liên hệ với hạn dùng 30 giây của lệnh ở Bài 4.) Vì sao cắt bớt ID là sai?

**Cách kiểm:** bấm "Run attack drill" ở 3D view nhiều lần; bộ nhớ tiến trình thiết bị không tăng (`docker stats`).

**Lời giải:** `src/runtime.cpp`, lớp `AckCache`. Test: `AckCacheForgetsOnlyTheOldestAnswers`.

## Bài 3 — Số boot lưu bền và tự khóa khi khởi động lặp

**Vấn đề ở v0.3:** khởi động lại thì `sequence` về 1 và hub từ chối mọi telemetry. Thiết bị hỏng kiểu khởi động lại liên tục thì cứ thế chạy mãi.

**Việc cần làm:**
1. Viết hàm thuần `bool register_boot(BootHistory&)` trong thư viện core: tăng bộ đếm boot và bộ đếm "lần khởi động chưa ổn định", trả `true` nếu bộ đếm thứ hai chạm 5. Không đọc đồng hồ, không đọc file trong hàm này. Viết thêm `mark_stable(BootHistory&)` đưa bộ đếm thứ hai về 0.
2. Trong runtime: đọc lịch sử từ file lúc khởi động, gọi `register_boot`, ghi lại file. Ghi bằng cách tạo file tạm rồi `rename` đè lên.
3. Nếu là boot loop: `device_.lock_out(FaultCode::BootLoop)`. Thiết bị vẫn kết nối và báo cáo, nhưng từ chối mọi lệnh trừ `off`.
4. Khi thiết bị đã chạy 30 giây mà không bị khóa, hoặc khi `off` gỡ được khóa: gọi `mark_stable` và ghi lại (giữ bộ đếm boot).
5. Gửi `bootId` trong telemetry.

**Câu hỏi phỏng vấn:** vì sao vào chế độ an toàn mà không tắt hẳn thiết bị? Vì sao phải ghi file tạm rồi `rename`? Vì sao đếm số lần khởi động hỏng thay vì so sánh thời điểm boot (gợi ý: vi điều khiển biết gì về giờ thực lúc vừa cấp điện)? Vì sao thiết bị đang bị khóa không được tính là "ổn định" dù nó chạy cả ngày? Trên ESP32 dữ liệu này nằm ở đâu, và ghi mỗi lần boot có làm mòn flash không?

**Cách kiểm:** nút "Fan loses power" → thẻ quạt quay lại online, trạng thái Off. Nút "Fan keeps crashing" → thẻ quạt hiện "Fault lockout", nút bật bị từ chối, "Clear fault" mở khóa.

**Lời giải:** `include/homepulse/boot_guard.hpp`, `src/boot_guard.cpp`, phần đầu của `Device::run()` trong `mqtt_device.cpp`, và sự kiện `LockOut` trong `fsm.cpp`.

## Bài 4 — Từ chối lệnh hết hạn

**Vấn đề ở v0.3:** lệnh gửi lúc mất mạng được thực thi khi có mạng lại, dù đã cũ bao lâu.

**Việc cần làm:** trong `process_command`, sau khi kiểm tra "đã thấy ID này chưa" và trước khi áp dụng: nếu `now_ms() > expires_at_ms + 2000` thì trả NACK với `reason: "expired"`.

**Câu hỏi phỏng vấn:** vì sao kiểm tra "đã thấy" phải đứng **trước** kiểm tra hạn dùng? (Gợi ý: lệnh đã thực thi xong, hub gửi lại sau 31 giây vì mất ACK.) 2000 ms sai số để làm gì? Thiết bị không có đồng hồ đúng thì làm thế nào?

**Cách kiểm:** hub hiện đã không gửi lệnh quá hạn, nên phải thử trực tiếp: dùng `mosquitto_pub` gửi một lệnh có `expires_at_ms` trong quá khứ vào topic lệnh của quạt, xem log quạt in `accepted=false`.

**Lời giải:** `src/runtime.cpp`, `handle_command()`, bước 3. Test: ba test có chữ `Expire`/`Skew` trong `runtime_tests.cpp`.

## Bài 5 — Last Will và topic trạng thái

**Vấn đề ở v0.3:** hub chỉ biết thiết bị mất kết nối sau 120 giây.

**Việc cần làm:** gọi `mosquitto_will_set` **trước** `mosquitto_connect`, với payload offline, retained. Trong `on_connect`: publish online, retained. Khi tắt có chủ đích (SIGTERM): publish offline trước khi ngắt. Đặt keep-alive 10 giây.

**Câu hỏi phỏng vấn:** vì sao message phải retained? Tắt có chủ đích thì broker có gửi Will không? Keep-alive ngắn hơn thì đánh đổi gì trên thiết bị chạy pin?

**Cách kiểm:** nút "Fan loses its network (25 s)" → trong vài giây thẻ quạt chuyển "Offline" và các nút điều khiển bị khóa.

**Lời giải:** `src/mqtt_device.cpp`, `Device::run()` và `on_connect()`; nội dung message ở `DeviceRuntime::status_payload()`.

## Bài 6 — Trạng thái an toàn khi hub im lặng

**Vấn đề ở v0.3:** mất hub thì thiết bị giữ trạng thái cuối vô thời hạn.

**Việc cần làm:**
1. Trong core: `bool Device::on_hub_silent()`. Ổ cắm đang bật thì tắt (không phải fault); quạt và đèn giữ nguyên. Trả `true` nếu trạng thái đổi.
2. Trong runtime: subscribe `homepulse/hub/heartbeat`, ghi thời điểm nhận gần nhất. Quá `--hub-timeout-s` (mặc định 900) không thấy thì gọi `on_hub_silent()` **một lần**; nhận lại nhịp tim thì cho phép kích hoạt lại lần sau.

**Câu hỏi phỏng vấn:** vì sao "còn nối với broker" chưa đủ để kết luận "hub còn sống"? Vì sao quy định khác nhau theo loại thiết bị? Máy sưởi thì nên thế nào?

**Cách kiểm:**

```bash
HOMEPULSE_HUB_TIMEOUT_S=20 docker compose up -d      # rút 15 phút còn 20 giây
# bật ổ cắm trên dashboard, rồi:
docker compose stop control-plane && sleep 30 && docker compose logs --since 35s plug-device
docker compose start control-plane                    # ổ cắm phải hiện Off
```

**Lời giải:** `src/fsm.cpp` (sự kiện `HubSilent`), `src/runtime.cpp` (`tick()`). Test: ba test có chữ `Hub` trong `runtime_tests.cpp`.

---

## Bài 7 — Máy trạng thái là một hàm thuần

**Vấn đề ở v0.3:** `Device` là class có trạng thái; lệnh là chuỗi đi tới tận FSM; `sample()` vừa đo vừa đổi trạng thái; `Starting` bị ghi đè ngay nên không ai thấy được.

**Việc cần làm:** viết `Decision step(Kind, const State&, const Event&) noexcept` trong thư viện core:

- Không `std::string`, không `new`, không exception, không đọc đồng hồ. Header chỉ include `<cstdint>`.
- Mọi thứ xảy ra với thiết bị là một `Event`: ba lệnh, `StartupDone`, `Measurement`, `HubSilent`, `LockOut`.
- `Starting` là trạng thái thật: `on` đưa về `Starting`; chỉ `StartupDone` mới đưa sang `Running`.

Ba quyết định bạn phải tự đưa ra (lời giải chọn phương án trong ngoặc, bạn có thể chọn khác nếu lý giải được):

1. `on` khi đang chạy ở mức 3: giữ nguyên hay về mức 1? (Giữ nguyên, vì lệnh có thể bị gửi lặp.)
2. `setLevel 0` khi đang khóa lỗi: có xóa lỗi không? (Không. Chỉ `off` xóa lỗi, vì đó phải là hành động có chủ đích.)
3. `StartupDone` đến khi đã tắt: lỗi hay bỏ qua? (Bỏ qua.)

**Câu hỏi phỏng vấn:** vì sao hàm thuần dễ chứng minh đúng hơn class có trạng thái? `noexcept` cam kết điều gì và vì sao quan trọng trên vi điều khiển? Vì sao phép đo được xử lý trước mọi lệnh?

**Cách kiểm:** `tests/fsm_tests.cpp` (26 test) chạy khi build. Thử xóa một dòng trong `step()` và xem test nào bắt được.

**Lời giải:** `include/homepulse/fsm.hpp`, `src/fsm.cpp`.

## Bài 8 — Tách runtime khỏi mạng để test được

**Vấn đề:** logic xử lý message nằm chung file với libmosquitto, nên muốn test "lệnh trùng chỉ áp dụng một lần" phải dựng cả broker.

**Việc cần làm:**

1. Khai báo interface `Outbox` với một hàm `publish(topic, payload, retain)`.
2. Viết `DeviceRuntime` nhận `Outbox&`, và nhận thời gian qua tham số (`Instant` gồm đồng hồ đơn điệu và giờ thực) thay vì tự đọc đồng hồ. Hai lối vào: `on_message(topic, payload, now)` và `tick(now)`.
3. `mqtt_device.cpp` chỉ còn: đọc tham số, file boot, kết nối, và chuyển message cùng thời gian vào runtime.
4. Viết test với một `Outbox` giả ghi lại mọi thứ được gửi, và một đồng hồ bạn tự tua.

**Câu hỏi phỏng vấn:** kỹ thuật này tên là gì (dependency injection, "ports and adapters")? Vì sao truyền thời gian vào làm tham số tốt hơn gọi `now()` bên trong? Trên FreeRTOS, `tick()` tương ứng với cái gì?

**Bẫy thật mà lời giải đã dính:** trong class test, đồng hồ giả phải được khai báo **trước** `DeviceRuntime`, vì C++ khởi tạo thành viên theo thứ tự khai báo. Khai báo sau thì runtime đọc đồng hồ chưa khởi tạo và test chết ngẫu nhiên.

**Cách kiểm:** `tests/runtime_tests.cpp` (19 test).

**Lời giải:** `include/homepulse/runtime.hpp`, `src/runtime.cpp`, `tests/runtime_tests.cpp`.

---

## Sau khi xong cả 8 bài

So file của bạn với lời giải bằng `diff`. Chỗ nào bạn làm khác mà vẫn qua mọi cách kiểm, hãy ghi lại lý do: đó là chất liệu tốt nhất cho buổi phỏng vấn.

Trước khi đẩy code, chạy đúng các bước của CI (clang-format, cppcheck, clang-tidy với cảnh báo là lỗi); lời giải qua cả ba trên Ubuntu 24.04. Việc chưa có trong lời giải: chuyển `homepulse_core` và `homepulse_runtime` lên ESP32 với FreeRTOS, xem `docs/CHECKLIST_THIET_BI_THAT.md`.
