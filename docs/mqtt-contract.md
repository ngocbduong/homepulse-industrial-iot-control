# Hợp đồng MQTT — v0.4

Tài liệu này là thỏa thuận giữa thiết bị (C++) và hub (Python). Hai bên chỉ biết nhau qua những gì viết ở đây. Sơ đồ tổng thể: [ARCHITECTURE.md](ARCHITECTURE.md).

So với v0.3, hợp đồng **chỉ thêm, không đổi tên**: thiết bị v0.3 vẫn nói chuyện được với hub v0.4 (nó chỉ không có các khả năng mới).

## Topic

| Topic | Chiều | QoS | Retained | Ai phát |
|---|---|---|---|---|
| `homepulse/devices/{id}/telemetry` | Thiết bị → hub | 1 | Không | Thiết bị, mỗi 2 giây và ngay sau mỗi lệnh |
| `homepulse/devices/{id}/commands` | Hub → thiết bị | 1 | Không | Hub, ngay khi lệnh được lưu; phát lại mỗi 2 giây tới khi có trả lời hoặc hết hạn |
| `homepulse/devices/{id}/ack` | Thiết bị → hub | 1 | Không | Thiết bị, một lần cho mỗi lệnh (và lặp lại nếu nhận trùng) |
| `homepulse/devices/{id}/status` | Thiết bị → hub | 1 | **Có** | Thiết bị khi kết nối và khi tắt có chủ đích; **broker** khi thiết bị biến mất (Last Will) |
| `homepulse/hub/heartbeat` | Hub → mọi thiết bị | 0 | Không | Hub, mỗi 2 giây, từ chính vòng lặp xử lý lệnh của nó |
| `homepulse/devices/{id}/sim` | Hub → thiết bị | 1 | Không | Chỉ bộ mô phỏng, khi chạy với `--fault-injection on` |

## Payload

### telemetry

```json
{
  "deviceId": "fan-livingroom-01",
  "bootId": 3,
  "sequence": 42,
  "timestampMs": 1794300000000,
  "capability": "deviceState",
  "state": {
    "on": true, "level": 2, "temperatureC": 29.2, "humidityPct": 62.0, "powerW": 21.6,
    "mode": "running", "fault": "none"
  }
}
```

| Trường | Quy tắc |
|---|---|
| `bootId` | Số lần thiết bị đã khởi động, lưu bền, chỉ tăng. Thiếu trường này được hiểu là 0 ("thiết bị không báo số boot") |
| `sequence` | Tăng dần trong một lần boot, bắt đầu lại từ 1 sau khi khởi động lại. Có thể có khoảng trống |
| Khóa duy nhất ở hub | `(deviceId, bootId, sequence)`. Trùng cả ba **và** cùng `timestampMs` thì hub bỏ qua: đó là việc bình thường của QoS 1. Trùng cả ba nhưng khác `timestampMs` nghĩa là thiết bị đã mất bộ đếm boot (xóa flash, thay board): báo cáo được nhận và thay bản cũ |
| `timestampMs` | Trước năm 2020 nghĩa là thiết bị chưa có giờ thực: hub dùng giờ nhận được. Từ 2020 trở đi mà cũ hơn 24 giờ thì bị từ chối |
| `temperatureC` | −40 đến 150, hoặc `null`. Cố ý rộng hơn mọi ngưỡng an toàn, để báo cáo của thiết bị quá nhiệt vẫn tới được hub |
| `mode` | `off`, `starting`, `running`, `fault_lockout`. `starting` kéo dài khoảng 0,3 giây sau lệnh bật; ACK của lệnh bật vì thế báo `starting`, telemetry kế tiếp báo `running` |
| `fault` | `none`, `over_temperature`, `over_current`, `sensor_timeout`, `boot_loop`. `sensor_timeout`: quạt không có số đo dùng được về chính nó (nhiệt độ hoặc công suất không phải là số) nên tự khóa. Thiết bị đang khóa giữ nguyên lỗi **đầu tiên**. `temperatureC` và `humidityPct` là `null` khi thiết bị không đo được (không có cảm biến, hoặc khung dữ liệu sai checksum); thiết bị không bao giờ gửi một con số bịa. `powerW` luôn là số: không đo được thì là 0 và `fault` nói lý do |
| `level` của cảm biến | 1 = có người, 0 = không. (Một trường mang hai nghĩa; nên tách thành `motion` khi đổi sang `hp/v1`) |

Hub coi `bootId` đổi từ một số khác 0 sang số khác là **thiết bị vừa khởi động lại**: ghi sự kiện, và nếu đó là quạt hay cảm biến chính thì đưa trạng thái nhà về "vắng".

### commands

```json
{
  "id": "cmd-3f9a21c07b11", "device_id": "fan-livingroom-01", "command": "setLevel", "level": 2,
  "actor": "automation", "reason": "hot", "status": "pending", "expires_at_ms": 1794300030000
}
```

Thiết bị chỉ đọc `id`, `command`, `level`, `expires_at_ms`. Thứ tự kiểm tra ở thiết bị, **bắt buộc theo đúng thứ tự này**:

1. Hình dạng: phải là JSON object, `id` là chuỗi 1–40 ký tự, `command` là chuỗi, cả gói không quá 1024 byte. Sai thì bỏ, không trả lời (không có `id` để trả lời).
2. Đã thấy `id` này: gửi lại đúng câu trả lời cũ, **không** áp dụng lần hai.
3. Hết hạn: nếu giờ của thiết bị lớn hơn `expires_at_ms` + 2000 ms thì NACK với `reason: "expired"`.
4. Áp dụng vào máy trạng thái, trả ACK hoặc NACK.

Hai chi tiết của bước 3 và 4:

- `level` và `expires_at_ms` phải là số nguyên nằm trong 64 bit có dấu. `level` được kiểm khoảng 0–3 **trước** khi thu về `int`, nên 4294967298 bị từ chối chứ không thành 2. `expires_at_ms` không đọc được thì coi như lệnh không có hạn.
- `off` là lệnh duy nhất gỡ khóa lỗi, với **mọi** loại thiết bị. Cảm biến từ chối mọi lệnh khác (`sensor is read-only`), nhưng một cảm biến bị bộ canh boot khóa vẫn nhận `off` để người dùng gỡ được.

Bước 2 đứng trước bước 3 vì một lệnh đã thực thi xong mà hub gửi lại muộn phải nhận lại ACK cũ, không phải NACK "expired".

Chỉ có lệnh **tuyệt đối** (`on`, `off`, `setLevel n`). Không có lệnh tương đối kiểu "tăng một mức", vì lệnh tương đối không an toàn khi bị gửi lặp.

### ack

```json
{ "commandId": "cmd-3f9a21c07b11", "accepted": false, "reason": "expired",
  "state": { "on": false, "level": 0, "mode": "off", "fault": "none", "temperatureC": 29.2, "humidityPct": 62.0, "powerW": 0.0 } }
```

`state` là trạng thái thật của thiết bị sau khi xử lý, kể cả khi từ chối. Hub chỉ cập nhật trạng thái thiết bị từ ACK được chấp nhận.

### status

```json
{ "online": true, "bootId": 3 }
```

- Thiết bị đăng ký Last Will `{"online": false, ...}` **trước** khi kết nối, keep-alive 10 giây. Broker phát Will khi kết nối đứt mà không có lời chào, hoặc sau khoảng 15 giây im lặng.
- Vì là retained, hub khởi động sau vẫn biết ngay thiết bị nào đang online.
- Hub nhận `online: false` thì đánh dấu offline ngay, ghi cảnh báo, và **từ chối lệnh mới** cho thiết bị đó (HTTP 409) thay vì xếp hàng.

### heartbeat

Nội dung không quan trọng; chỉ sự có mặt của nó có nghĩa. Thiết bị ghi lại thời điểm nhận gần nhất. Quá `--hub-timeout-s` (mặc định 900 giây) không thấy thì chuyển sang trạng thái không người giám sát:

| Loại thiết bị | Khi hub im lặng quá hạn |
|---|---|
| Ổ cắm | Tắt (không tính là lỗi) |
| Quạt, đèn | Giữ nguyên |
| Cảm biến | Không có gì để đổi |

"Còn nối với broker" không đủ để kết luận hub còn sống, nên thiết bị theo dõi nhịp tim chứ không theo dõi kết nối.

## Hạn dùng của lệnh: hai lớp

| Lớp | Ở đâu | Làm gì |
|---|---|---|
| Hub | `services.expire_commands`, chạy mỗi giây và trước mỗi lần phát lại | Chuyển lệnh quá 30 giây sang `timed_out`, không bao giờ publish nó nữa |
| Thiết bị | `process_command`, bước 3 | Từ chối lệnh quá hạn đã lọt tới nơi (ví dụ nằm sẵn ở broker) |

Lớp ở thiết bị cần đồng hồ đúng trong khoảng vài giây. Trên phần cứng thật điều đó nghĩa là NTP, hoặc đổi hợp đồng sang "thời gian sống tính từ lúc nhận".

## Danh tính và quyền

Kết nối: TLS trên cổng 8883, cả hai bên trình chứng chỉ do CA của hệ thống ký. Broker lấy **CN của chứng chỉ làm username**, nên client không tự chọn được mình là ai. Không có kết nối ẩn danh, không có cổng không mã hóa.

| Danh tính (CN) | Được ghi | Được đọc |
|---|---|---|
| `hub` | `devices/+/commands`, `hub/heartbeat`, `devices/+/sim` | `devices/+/telemetry`, `devices/+/ack`, `devices/+/status` |
| ID của một thiết bị | `telemetry`, `ack`, `status` **của chính nó** | `commands`, `sim` **của chính nó**; `hub/heartbeat` |

Hệ quả cho hợp đồng:

- **Topic là danh tính đáng tin, payload thì không.** Hub (`adapters/mqtt.py`) lấy ID thiết bị từ topic. Telemetry có `deviceId` khác với topic bị bỏ. ACK được hub đối chiếu với thiết bị mà lệnh đã gửi tới; lệch thì hub trả 403 và ghi sự kiện mức nghiêm trọng.
- Khi ACL chặn một lệnh publish, broker **không báo lỗi** cho client; message lặng lẽ biến mất. Đừng thiết kế thiết bị dựa trên việc nhận được thông báo từ chối.
- Last Will cũng đi qua ACL với danh tính của thiết bị đã đăng ký nó.

Còn lại cần biết:

- `--fault-injection on` và topic `sim` chỉ dành cho bộ mô phỏng.
- Một thiết bị bị chiếm vẫn báo sai được số đo của chính nó; hợp đồng này không phát hiện điều đó.
- Lớp cuối cùng trước một lệnh lạ vẫn là chính thiết bị: nó kiểm hình dạng, hạn dùng và khoảng giá trị trước khi làm bất cứ điều gì.
