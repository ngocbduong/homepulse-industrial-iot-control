# Bài tập Bước D — tự bảo vệ broker: TLS, chứng chỉ từng thiết bị, ACL

Phần này trong v0.4 đã được làm sẵn và đang chạy. File này tách nó thành 6 bài tập để bạn **tự làm lại từ trạng thái chưa bảo vệ**, rồi dùng công cụ có sẵn để chấm.

Kịch bản cần chặn: một thiết bị trong nhà bị chiếm quyền (hoặc một máy lạ vào được mạng) rồi ra lệnh cho thiết bị khác. Đích đến: kẻ lạ không vào được broker, và thiết bị bị chiếm chỉ làm hại được chính nó.

## Chuẩn bị: quay về trạng thái chưa bảo vệ

```bash
cp -r homepulse-v0.4-clients homepulse-practice-d && cd homepulse-practice-d
rm tools/make-dev-certs.sh mosquitto/acl
```

Rồi sửa tay bốn chỗ để hệ thống chạy lại ở chế độ không bảo vệ:

1. `mosquitto/mosquitto.conf`: thay toàn bộ bằng bốn dòng `listener 1883`, `allow_anonymous true`, `persistence false`, `log_dest stdout`.
2. `docker-compose.yml`: xóa service `certs`, mọi `depends_on: certs`, mọi dòng mount volume `certs`, các tham số `--port 8883 --tls-dir /certs`; ở hub xóa `HOMEPULSE_MQTT_PORT` và `HOMEPULSE_MQTT_TLS_DIR`.
3. `device-simulator/src/mqtt_device.cpp`: xóa khối `if (!config_.tls_dir.empty()) { ... }` trong `Device::run()`.
4. `backend/app/adapters/mqtt.py`: xóa khối `if self._tls_files:` trong `start()`.

Chạy `docker compose down -v && docker compose up -d --build`, mở 3D view, bấm "Run attack drill". Bạn phải thấy hai dòng cuối là **"Went through"** và **"Device refused"**. (Nhớ đổi cả `ports` của broker để hub và thiết bị nối được cổng 1883.) Đó là điểm xuất phát.

Công cụ chấm (giữ nguyên, không sửa): bài diễn tập trong 3D view, và `tools/acl_check.py`.

---

## Bài 1 — Tự làm một CA và cấp chứng chỉ

**Việc cần làm:** viết `tools/make-dev-certs.sh` tạo ra:

- Một CA: khóa riêng `ca.key` và chứng chỉ tự ký `ca.crt`.
- Chứng chỉ cho broker, có `subjectAltName=DNS:mqtt`.
- Một cặp khóa + chứng chỉ cho `hub` và cho từng thiết bị, với **CN bằng đúng ID thiết bị**.

Gợi ý lệnh: `openssl ecparam -name prime256v1 -genkey`, `openssl req -x509 -new` (CA), `openssl req -new` (yêu cầu ký), `openssl x509 -req -CA ... -CAkey ...` (ký).

**Câu hỏi phỏng vấn:**
- Vì sao mỗi thiết bị một khóa riêng thay vì dùng chung một mật khẩu? (Gợi ý: kẻ tấn công mở vỏ một thiết bị và đọc flash thì lấy được gì?)
- Thiếu `subjectAltName` trong chứng chỉ broker thì chuyện gì xảy ra ở phía thiết bị?
- `ca.key` nên nằm ở đâu trong một sản phẩm thật? Ai được chạm vào nó?
- Chứng chỉ hết hạn sau 365 ngày thì thiết bị ngoài hiện trường làm thế nào?

**Cách kiểm:** `openssl verify -CAfile ca.crt fan-livingroom-01/client.crt` in `OK`; `openssl x509 -in broker/server.crt -noout -ext subjectAltName` in ra `DNS:mqtt`.

**Lời giải:** `tools/make-dev-certs.sh`.

## Bài 2 — Mỗi container chỉ thấy khóa của chính nó

**Việc cần làm:** trong `docker-compose.yml`, thêm service chạy script ở Bài 1 một lần vào một volume, và mount cho mỗi container **chỉ thư mục con của nó** (tùy chọn `volume.subpath`). Đặt quyền sở hữu file khóa đúng với user mà từng container chạy.

**Câu hỏi phỏng vấn:** nếu mount cả volume cho mọi container thì ACL ở Bài 4 còn ý nghĩa không? Trên vi điều khiển thật, "thư mục chỉ mình nó thấy" tương ứng với cái gì (secure element, flash encryption)?

**Cách kiểm:** `docker compose exec fan-device ls /certs` chỉ thấy ba file; không có khóa của thiết bị khác, không có `ca.key`.

**Lời giải:** service `certs` và các dòng `subpath` trong `docker-compose.yml`.

## Bài 3 — Broker chỉ nhận TLS có chứng chỉ

**Việc cần làm:** viết lại `mosquitto.conf`: listener 8883 với `cafile`, `certfile`, `keyfile`; bắt buộc client trình chứng chỉ; lấy CN làm username; tắt ẩn danh; bỏ hẳn listener 1883; bỏ dòng `ports` của broker trong compose.

**Câu hỏi phỏng vấn:** `require_certificate true` khác gì so với TLS thông thường của một trang web? Vì sao `use_identity_as_username` quan trọng cho bước ACL? Vì sao bỏ hẳn cổng 1883 thay vì "để lại cho tiện debug"?

**Cách kiểm:** sau bước này mọi thiết bị sẽ **mất kết nối** (chúng chưa có TLS). Đó là dấu hiệu đúng. Bài diễn tập: dòng thứ ba chuyển sang "Blocked".

**Lời giải:** `mosquitto/mosquitto.conf`.

## Bài 4 — ACL: mỗi danh tính chỉ được đúng phần của mình

**Việc cần làm:** viết `mosquitto/acl`:

- `hub`: đọc telemetry, ack, status của mọi thiết bị; ghi commands và heartbeat.
- Mọi thiết bị (dùng `pattern` với `%u`): ghi telemetry, ack, status **của chính nó**; đọc commands **của chính nó** và heartbeat.

**Câu hỏi phỏng vấn:** vì sao thiết bị không được ghi vào topic `commands` của chính nó? Thiết bị bị chiếm còn làm được những gì sau khi có ACL này? (Trả lời thật: nó vẫn báo sai số đo của chính nó. ACL thu hẹp thiệt hại, không xóa được.) Broker có báo lỗi cho client khi ACL chặn một lệnh publish không?

**Cách kiểm:** chưa kiểm được cho tới khi xong Bài 5.

**Lời giải:** `mosquitto/acl`.

## Bài 5 — Thiết bị và hub trình chứng chỉ

**Việc cần làm:**
- C++: thêm tham số `--tls-dir`; gọi `mosquitto_tls_set(client, ca, nullptr, cert, key, nullptr)` **trước** `mosquitto_connect`. Tải không được thì thoát với thông báo rõ ràng.
- Hub (adapter MQTT, Python): `client.tls_set(ca_certs=..., certfile=..., keyfile=...)`.
- Compose: thêm `--port 8883 --tls-dir /certs`.

**Câu hỏi phỏng vấn:** thiết bị kiểm tra điều gì ở chứng chỉ của broker, và điều đó chặn kiểu tấn công nào? Bắt tay TLS tốn bao nhiêu RAM trên một vi điều khiển, và vì sao chọn khóa EC P-256 thay vì RSA?

**Cách kiểm:** dashboard hiện lại 5/5 thiết bị online. Log broker in `u'fan-livingroom-01'` cho từng client. Bài diễn tập: cả bốn dòng "Blocked", hai liên kết broker chuyển "Protected".

**Lời giải:** `device-simulator/src/mqtt_device.cpp` (`Device::run()`), `backend/app/adapters/mqtt.py` (`start()`), `backend/app/adapters/security.py` (`hub_tls_files()`).

## Bài 6 — Chứng minh bằng phép thử âm

Bảo mật không có phép thử là bảo mật theo niềm tin. Bài diễn tập chỉ đóng vai **kẻ lạ**; bài này đóng vai **thiết bị bị chiếm**.

**Việc cần làm:** tự viết lại `tools/acl_check.py` (đừng đọc lời giải trước). Dùng chứng chỉ thật của đèn bàn để thử ba việc, mỗi việc kèm một phép đối chứng:

1. Đèn publish lệnh vào topic của quạt. Nhân chứng: một client dùng chứng chỉ của quạt, subscribe topic đó.
2. Đèn subscribe telemetry của mọi thiết bị.
3. Đèn publish telemetry dưới tên quạt.

**Vấn đề cần tự giải:** broker không báo lỗi khi ACL chặn một publish; nó lặng lẽ bỏ. Vậy làm sao khẳng định "không có gì tới"? Chờ bao lâu là đủ? Và vì sao mỗi phép thử cần một phép đối chứng chứng minh rằng đường đó *có* hoạt động với danh tính đúng?

**Cách kiểm:** `docker compose run --rm acl-check` in `6 of 6 checks passed`. Thử cố ý phá ACL (đổi một `pattern write` thành `topic write homepulse/#`) và xem phép thử có bắt được không; nếu không bắt được thì phép thử của bạn chưa đủ.

**Lời giải:** `tools/acl_check.py`.

---

## Phần mở rộng (chưa có lời giải)

- **Thu hồi chứng chỉ:** một thiết bị bị mất cắp. Làm sao để chứng chỉ của nó hết hiệu lực trước ngày hết hạn? (Tìm hiểu `crlfile` của Mosquitto.)
- **Cấp chứng chỉ lúc sản xuất:** thiết bị tự sinh khóa riêng trong chip và chỉ gửi yêu cầu ký ra ngoài, để khóa riêng không bao giờ rời thiết bị.
- **Đổi tên topic sang `hp/v1/...`** và viết lại ACL theo tên mới.
- **Chặn topic `sim`:** hiện `hub` được ghi vào topic gây sự cố của bộ mô phỏng. Trên phần cứng thật, cả topic lẫn quyền này phải biến mất.
- **TLS cho HTTP:** liên kết "You ↔ Hub" vẫn là "Weak". Đặt Caddy phía trước hub.
