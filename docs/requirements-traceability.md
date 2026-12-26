# Truy vết yêu cầu — v0.4

Mỗi yêu cầu có một mã, một nơi hiện thực và ít nhất một bằng chứng kiểm chứng. Đây là cách làm của mô hình chữ V: không yêu cầu nào thiếu test, không test nào thiếu yêu cầu.

Cột "Kiểm chứng": **U** = unit test tự động, **I** = đo trên hệ thống Docker thật (ghi trong README), **M** = thử tay qua nút Demo hoặc Break it.

## An toàn thiết bị (SAF)

| Mã | Yêu cầu | Hiện thực | Kiểm chứng |
|---|---|---|---|
| SAF-01 | Thiết bị có điện thì ở trạng thái Off | `fsm.hpp` (giá trị khởi tạo của `State`) | U `fsm_tests.cpp` PowerOnStateIsOff; I mất điện quạt |
| SAF-02 | Quá nhiệt hoặc quá dòng thì quạt khóa lại và ngắt | `step()`, sự kiện `Measurement` | U `fsm_tests.cpp` |
| SAF-03 | Khi đang khóa, mọi lệnh trừ `off` bị từ chối (kể cả `setLevel 0`) | `step()` | U `fsm_tests.cpp` LockoutRefusesEverythingExceptOff; I quạt từ chối "on" khi `boot_loop` |
| SAF-04 | Lệnh có giá trị ngoài khoảng bị từ chối, trạng thái giữ nguyên | `step()` | U `fsm_tests.cpp` (5 giá trị), `runtime_tests.cpp` |
| SAF-05 | 5 lần khởi động liên tiếp, không lần nào chạy ổn định 30 giây, thì thiết bị tự khóa; chỉ lệnh `off` của người có quyền gỡ được | `boot_guard.cpp`, `runtime.cpp` | U `fsm_tests.cpp` (BootGuard), `runtime_tests.cpp`; I "Fan keeps crashing" |
| SAF-06 | Hub im lặng quá hạn: ổ cắm tắt (một lần), quạt và đèn giữ nguyên | `step()` sự kiện `HubSilent`; watchdog trong `runtime.cpp` | U `fsm_tests.cpp`, `runtime_tests.cpp` (3 test); I dừng hub 30 giây |
| SAF-07 | Lệnh quá hạn không được thực thi | `runtime.cpp` `handle_command` bước 3; `expire_commands` | U `runtime_tests.cpp` (3 test), `test_resilience.py`; I mất mạng quạt |
| SAF-08 | Lệnh nhận trùng chỉ được áp dụng một lần | `AckCache` | U `runtime_tests.cpp` RedeliveredCommandGetsTheSameAnswerAndIsAppliedOnce, AckCacheForgetsOnlyTheOldestAnswers |
| SAF-09 | Message hỏng, quá lớn hoặc sai topic bị bỏ, không gây lỗi | `runtime.cpp` | U `runtime_tests.cpp` MalformedMessagesAreDroppedWithoutAnAnswer |

## Chịu lỗi (RES)

| Mã | Yêu cầu | Hiện thực | Kiểm chứng |
|---|---|---|---|
| RES-01 | Thiết bị khởi động lại vẫn được hub nhận | `bootId`, khóa `(device, boot, sequence)` | U `test_resilience.py`; I mất điện quạt |
| RES-02 | Hub biết thiết bị mất kết nối trong vài giây | Last Will, `device_connection_changed` | U `test_resilience.py`; I mất mạng quạt |
| RES-03 | Hub không nhận lệnh cho thiết bị offline | `main.send_command` | U `test_resilience.py`; I mất mạng quạt |
| RES-04 | Cảm biến chính hỏng, hoặc còn online mà không đo được nhiệt độ, thì dùng cảm biến dự phòng | `automation.read_room` | U `test_resilience.py`; I "Main sensor fails" |
| RES-05 | Không còn cảm biến hiện diện: trạng thái nhà đứng yên, quạt giữ nguyên | `automation._run` | U `test_resilience.py` |
| RES-06 | Hub khởi động lại thì coi như nhà trống và cảm nhận lại | `main.py` lúc khởi động | U `test_resilience.py`; I dừng hub |
| RES-07 | Hub và broker tự chạy lại sau sự cố | `restart: unless-stopped` | I "Hub crashes" |
| RES-09 | Telemetry thô chỉ giữ 7 ngày, ổ đĩa không đầy dần | `services.purge_old_telemetry`, `main._purge_watch` | U `test_resilience.py` |
| RES-08 | Thiết bị khởi động lại nhiều lần thì có báo động | `services._device_restarted` | U `test_resilience.py`; I "Fan keeps crashing" |

## Tự động hóa (AUT)

| Mã | Yêu cầu | Hiện thực | Kiểm chứng |
|---|---|---|---|
| AUT-01 | Có người mới về: chờ 5 phút rồi mới tự động | `next_home_state` | U `test_automation.py`; M "Comes home and stays" |
| AUT-02 | Về rồi đi trong 2 phút: không bật gì | `next_home_state` | U `test_automation.py`; M "Comes in, leaves" |
| AUT-03 | Ở nhà và từ 29 °C: quạt ít nhất mức 2 | `desired_fan_level` | U `test_automation.py` |
| AUT-04 | Từ 27 °C trở xuống: quạt về mức 1, không tắt | `desired_fan_level` | U `test_automation.py`; M "Comes home and stays" |
| AUT-05 | Người dùng tắt tay: tự động hóa không đụng tới khi mọi người rời nhà | `record_user_command` | U `test_automation.py`; M "Switches the fan off by hand" |
| AUT-06 | Nhà trống 10 phút: quạt tắt | `fan_level_when_nobody_home` | U `test_automation.py`; M "Everyone leaves" |
| AUT-10 | Bật tay khi nhà trống mà 30 phút không có ai: tự động hóa nắm lại, quạt tắt | `automation._end_unattended_run` | U `test_automation.py` (4 test) |
| AUT-07 | Sau mọi lệnh tới quạt: 5 phút không đổi tự động | `MIN_HOLD_S` | U `test_automation.py` |
| AUT-08 | Không gửi lệnh cho quạt đang khóa hoặc offline, không lặp lệnh bị từ chối | `desired_fan_level` | U `test_automation.py` |
| AUT-09 | Không quyết định theo số đo cũ hơn 60 giây | `read_room` | U `test_automation.py` |

## Bảo mật (SEC)

| Mã | Yêu cầu | Hiện thực | Kiểm chứng |
|---|---|---|---|
| SEC-01 | Mọi endpoint người dùng cần đăng nhập | `http_auth.require` | U `test_api.py` (10 endpoint); I diễn tập tấn công |
| SEC-02 | Không thể giả làm thiết bị qua HTTP: hub không có endpoint nào cho thiết bị | `main.py` (không có route); báo cáo chỉ vào qua `adapters/mqtt.py` | U `test_api.py` (5 đường dẫn trả 404/405); I diễn tập tấn công |
| SEC-03 | Không có mật khẩu mặc định | `auth.bootstrap_owner`, `tools/init_env.py` | Xem code |
| SEC-04 | Dò mật khẩu bị chặn sau 5 lần sai | `auth.LoginLimiter` | U `test_api.py` |
| SEC-05 | Ba vai trò với quyền tăng dần | `policy.py` | U `test_api.py` |
| SEC-14 | Kịch bản demo không gỡ được khóa lỗi, dù ai chạy | `demo._user_switches_fan_off` đi qua `services.request_command` | U `test_demo.py` |
| SEC-06 | Người ra lệnh lấy từ phiên, không từ nội dung request | `main.send_command` | U `test_api.py` |
| SEC-07 | WebSocket từ trang khác bị từ chối | `main.realtime` | U `test_api.py` |
| SEC-08 | Giao diện không chạy script hay tải tài nguyên từ nơi khác | CSP trong `main.py`; không dùng `innerHTML` | U `test_api.py` (header); kiểm tra bằng trình duyệt |
| SEC-09 | Broker chỉ nhận kết nối TLS có chứng chỉ do CA riêng ký | `mosquitto/mosquitto.conf`, `tools/make-dev-certs.sh` | I diễn tập tấn công: 4/4 "Blocked"; I `acl-check` phép 1 |
| SEC-10 | Một thiết bị không ra lệnh, không nghe lén, không giả danh được thiết bị khác | `mosquitto/acl` | I `docker compose run --rm acl-check` (6/6, mỗi phép có đối chứng) |
| SEC-11 | Mỗi thành phần chỉ giữ khóa riêng của chính nó | `subpath` trong `docker-compose.yml` | Xem cấu hình; `docker compose exec fan-device ls /certs` |
| SEC-12 | Chỉ thiết bị được gửi lệnh mới trả lời được lệnh đó; thiết bị không báo cáo được dưới tên khác | `services.acknowledge_command`, `MqttAdapter.handle` | U `test_resilience.py`, `test_mqtt_adapter.py` |
| SEC-13 | Kết nối trình duyệt tới hub được mã hóa | **Chưa làm** (Bước G) | 3D view báo "Weak" |

## Kiến trúc (ARC)

| Mã | Yêu cầu | Hiện thực | Kiểm chứng |
|---|---|---|---|
| ARC-01 | Luật tự động không phụ thuộc web, database, MQTT hay đồng hồ | Crate `hub/crates/rules`: `no_std`, không có thư viện nào | Trình biên dịch |
| ARC-02 | Đường vào từ thiết bị test được không cần broker | `mqtt::handle(topic, payload)` | U `test_mqtt_adapter.py` |
| ARC-03 | Logic an toàn của thiết bị là hàm thuần, không I/O, không heap, không exception | `fsm.hpp`: `step()` là `noexcept`, không include gì ngoài `<cstdint>` | U `fsm_tests.cpp`; xem code |
| ARC-04 | Hành vi của thiết bị với message và thời gian test được không cần mạng hay đồng hồ thật | `DeviceRuntime` nhận `Outbox` và `Instant` từ ngoài | U `runtime_tests.cpp` |

## Cloud (CLD)

| Mã | Yêu cầu | Hiện thực | Kiểm chứng |
|---|---|---|---|
| CLD-01 | Sự có mặt, tài khoản, địa chỉ và nội dung sự kiện không rời nhà | `cloud.rs`: danh sách những gì **được** gửi | U `presence_and_people_stay_at_home` |
| CLD-02 | Mất Kafka không ảnh hưởng điều khiển trong nhà | Bảng `outbox`; `kafka.rs` chạy riêng | Tắt Kafka trong Docker: lệnh vẫn có ACK sau khoảng 0,1 giây |
| CLD-03 | Không mất, không đếm trùng báo cáo khi hub, Kafka hoặc phía nhận bị giết | Xóa khỏi outbox sau khi có xác nhận; `progress.seq` ghi cùng giao dịch | U `a_report_that_comes_twice_counts_once`; Docker: 531 báo cáo, Kafka giữ 541 bản, lịch sử đếm 531 |
| CLD-04 | Hub Rust hành xử như hub Python | `hub/crates/hub` | 116 test viết cho hub Python, chạy trên hub Rust: `hub/conformance/tests` |

Tên hàm và file Python ở các bảng trên có bản Rust tương ứng cùng tên trong `hub/crates/hub/src/`; các test đó nằm ở `hub/conformance/tests` và chạy trên hub Rust.

## Những gì chưa được kiểm chứng tự động

- File thực thi mỏng `mqtt_device.cpp` (libmosquitto, file boot, tham số) chỉ được kiểm qua Docker. Hai thư viện bên dưới nó có 61 unit test.
- Giao diện không có test tự động trong repo. Các lần kiểm bằng trình duyệt được làm thủ công với script ngoài repo.
- Chưa có bài test nào chạy trong CI với broker thật; `acl-check` và phòng thí nghiệm sự cố chạy tay trên Docker.

## Giới hạn an toàn

HomePulse chỉ dùng với thiết bị mô phỏng hoặc phần cứng điện áp thấp đã được chứng nhận. Không điều khiển thiết bị điện lưới, sưởi, khóa cửa, thiết bị y tế hay bất kỳ tải nào liên quan tới an toàn.
