# HomePulse v0.4 — Dashboard, Mobile PWA và 3D Security View

v0.4 thêm ba client lên trên core của v0.3. Cả ba dùng chung **một API** (REST + WebSocket + đăng nhập) và không cái nào thuộc core.

| Client | Địa chỉ | Dùng để |
|---|---|---|
| Dashboard | `http://localhost:8080/` | Xem và điều khiển thiết bị trên máy tính |
| Mobile (PWA) | cùng địa chỉ, mở trên điện thoại | Cùng trang đó, bố cục một cột + thanh tab dưới; cài được lên màn hình chính |
| 3D security view | `http://localhost:8080/3d.html` | Chỉ đọc: ba vùng tin cậy, từng message là một chấm chạy, và bài diễn tập tấn công |

Kiến trúc theo mô hình C4 (Context, Container, Component, Code), kèm sơ đồ luồng và triển khai: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Hệ thống không dùng cloud IoT; mọi thứ chạy trong nhà.

Bài tập tự làm lại: phần C++ chịu lỗi trong [BAI_TAP_CPP.md](BAI_TAP_CPP.md), phần bảo vệ broker trong [BAI_TAP_BROKER.md](BAI_TAP_BROKER.md).

## Chạy

```bash
python tools/init_env.py        # tạo .env với mật khẩu owner ngẫu nhiên, in mật khẩu ra một lần
docker compose up --build -d
```

Mở `http://localhost:8080`, đăng nhập `owner` với mật khẩu vừa in (cũng nằm trong `.env`). Dừng và xóa dữ liệu: `docker compose down -v`.

Mở trên điện thoại: `http://<IP-máy-tính>:8080` khi cùng mạng Wi-Fi. Lưu ý: trình duyệt chỉ cho **cài PWA** qua HTTPS hoặc `localhost`, nên qua HTTP trong LAN bạn dùng được như trang web nhưng chưa có nút cài đặt. Muốn cài: đặt một reverse proxy TLS (Caddy) phía trước và đặt `HOMEPULSE_COOKIE_SECURE=1`.

## Thay đổi ở hub để phục vụ client

| Thay đổi | File | Sửa lỗi nào của v0.3 |
|---|---|---|
| Đăng nhập, phiên bằng cookie `HttpOnly; SameSite=Strict`, băm scrypt, giới hạn dò mật khẩu | `backend/app/adapters/http_auth.py` | REST không xác thực |
| Ba vai trò `guest < member < owner`, một bảng quyền | `backend/app/domain/policy.py` | — |
| `actor` lấy từ phiên đăng nhập; lưu `requested_by` | `backend/app/main.py` | `actor` do client tự khai |
| Thiết bị không còn nói HTTP; báo cáo chỉ vào hub qua broker | `backend/app/adapters/mqtt.py` | ACK/telemetry giả |
| WebSocket `/ws`, kiểm tra `Origin`, hàng đợi có trần cho mỗi client | `backend/app/adapters/realtime.py` | Dashboard phải hỏi lại mỗi 10 giây |
| Hub giữ `mode` và `fault` của thiết bị | `backend/app/domain/models.py` | FaultLockout không hiện trên giao diện |
| ACK nguyên tử (`UPDATE … WHERE status='pending'`) | `backend/app/adapters/sqlite_store.py` | Hai ACK đồng thời cùng lọt |
| Telemetry không ghi vào audit; đếm cảnh báo bằng SQL theo 24 giờ | `services.py`, `store.py` | Số cảnh báo về 0 |
| Quét offline và tự động hóa tự chạy mỗi 15 giây | `backend/app/main.py` | AUTO-03 chỉ chạy khi bấm nút |
| Giao diện phục vụ cùng origin với API, có CSP, không `innerHTML`, bỏ `?api=` | `main.py`, `frontend/` | XSS qua tham số `?api=` |
| Container chạy user thường; broker chỉ mở trên loopback | `Dockerfile`, `docker-compose.yml` | — |

## Tự động hóa theo người ở nhà và nhiệt độ

Luật nằm trong `backend/app/domain/rules.py` (hai máy trạng thái nhỏ và một hàm quyết định, đều thuần); phần đọc ghi trạng thái nằm trong `backend/app/application/automation.py`.

```mermaid
stateDiagram-v2
  [*] --> away
  away --> arriving: cảm biến thấy có người
  arriving --> home: vẫn có người sau 5 phút
  arriving --> away: 2 phút không thấy ai (về rồi đi luôn)
  home --> away: 10 phút không thấy ai
```

| Tình huống | Hệ thống làm gì |
|---|---|
| Có người vừa về | Chờ 5 phút. Chưa bật gì. |
| Ở lại quá 5 phút, phòng ≥ 29 °C | Quạt lên ít nhất mức 2 |
| Phòng nguội xuống ≤ 27 °C | Quạt giảm về mức 1, **không tắt** |
| Nhiệt độ giữa 27 và 29 °C | Giữ nguyên (hai ngưỡng để quạt không đổi mức liên tục) |
| Bạn **tắt** quạt bằng tay | Tự động hóa không đụng vào quạt cho tới khi mọi người rời nhà. Có nút "Resume now" nếu đổi ý. |
| Bạn **bật** quạt bằng tay | Tự động hóa điều chỉnh quạt theo nhiệt độ ngay, không cần chờ 5 phút |
| Mọi người rời nhà | Quạt tắt, các lựa chọn bằng tay bị xóa; lần về sau bắt đầu lại từ đầu |
| Vừa có một lệnh tới quạt (tay hoặc tự động) | Không đổi gì trong 5 phút kế tiếp |
| Quạt đang FaultLockout hoặc offline | Không gửi lệnh |
| Thiết bị từ chối lệnh | Không gửi lại trong 5 phút (trước đây: gửi lại mỗi 2 giây) |
| Cảm biến im lặng quá 60 giây | Không quyết định theo nhiệt độ; ghi một cảnh báo |

### Demo bấm nút

Dashboard và 3D view đều có hàng nút **Demo**. Bấm một nút là kịch bản chạy từ đầu; bấm lại để chạy lại, **Stop** để dừng.

| Nút | Thời lượng | Điều cần thấy |
|---|---|---|
| Comes home and stays | 42 s | Chờ → quạt lên mức 2 → nhiệt độ xuống dưới 27 °C → quạt giảm về mức 1 |
| Comes in, leaves after 2 minutes | 20 s | Người vào rồi ra; không có gì được bật |
| Switches the fan off by hand | 76 s | Quạt tự bật, bị tắt tay, giữ tắt dù phòng nóng lại; người rời đi rồi quay lại thì tự động hóa chạy lại |
| Everyone leaves | 54 s | Quạt đang chạy, người rời đi, sau "10 phút" quạt tắt |

Cái gì là thật, cái gì là mô phỏng (`backend/app/demo.py`):

- **Mô phỏng:** căn phòng. Trong lúc demo, hub thay số đo của cảm biến bằng một mô hình nhiệt nhỏ (phòng tự nóng lên, nguội đi theo tốc độ quạt) và một người đi theo kịch bản.
- **Thật:** mọi quyết định (`automation.run`), lệnh đi qua MQTT tới quạt C++, và mô hình nhiệt đọc tốc độ mà quạt thật báo về.
- **Thời gian nén 30 lần:** 5 phút chờ = 10 giây, 2 phút = 4 giây, 10 phút vắng nhà = 20 giây. Đồng hồ không bị chỉnh nên giờ trong nhật ký vẫn đúng.

Khi demo kết thúc, cảm biến thật nắm lại quyền và trạng thái nhà quay về "vắng" để hệ thống tự đếm 5 phút thật.

Thử với thời gian thật rút ngắn (không qua demo): `HOMEPULSE_DWELL_S=20 HOMEPULSE_HOLD_S=20 docker compose up -d`.

Ba điều cần biết:

- "Có người" hiện chỉ đến từ **cảm biến chuyển động**. Quy tắc cũ "bật đèn bàn = có người" đã bỏ, vì app có thể được dùng từ xa. Cảm biến không phân biệt chủ nhà với người khác; nhận diện đúng người (điện thoại vào Wi-Fi, nút "Tôi về rồi") chưa làm.
- Cảm biến chuyển động không thấy người ngồi yên. Ngồi im quá 10 phút sẽ bị coi là vắng nhà và quạt tắt. Muốn khác thì đổi `AWAY_AFTER_S` hoặc dùng cảm biến hiện diện (mmWave).
- Bộ mô phỏng C++ luôn báo 29,2 °C và luôn có người, nên trên Docker bạn chỉ thấy được: chờ → bật mức 2 → tắt tay → tôn trọng → Resume. Các nhánh nguội dần và rời nhà được kiểm bằng test với đồng hồ giả (`backend/tests/test_automation.py`).

## Bài diễn tập tấn công (3D view → "Run attack drill")

Bốn lần thử **thật** vào chính hệ thống đang chạy. Kết quả đo được trên v0.4 như sau:

| Lần thử | Kết quả | Vì sao |
|---|---|---|
| Gửi lệnh không đăng nhập | Bị chặn (401) | `http_auth.require` |
| Giả ACK của thiết bị qua HTTP | Bị chặn (404) | Endpoint đó không còn tồn tại: thiết bị không nói HTTP |
| Đặt lệnh thẳng vào broker, bỏ qua hub | Bị chặn | Broker đòi chứng chỉ; kẻ lạ không có |
| Gửi `setLevel 9` thẳng tới quạt, bỏ qua hub | Bị chặn | Như trên. Trước Bước D: tới được quạt và quạt tự từ chối |

Lần thử thứ tư là phiên bản thu nhỏ của các vụ tủ đông siêu thị châu Âu bị đặt lên 50 °C (11/2026): một giá trị không ai vận hành lại chọn, gửi tới bộ điều khiển qua kênh điều khiển. Giờ có hai lớp chặn nó: broker không cho kẻ lạ vào, và nếu lớp đó thủng thì FSM của thiết bị vẫn từ chối giá trị ngoài khoảng.

Hai dòng cuối đã tự chuyển từ "Went through" và "Device refused" sang "Blocked" sau khi làm Bước D, không cần sửa giao diện: trang này đo, không giả định.

### Bảo vệ broker (Bước D)

| Lớp | Cấu hình | Tác dụng |
|---|---|---|
| Mã hóa và danh tính | Broker chỉ nghe TLS trên 8883, bắt buộc chứng chỉ do CA riêng ký. Không còn cổng 1883, không cổng nào mở ra máy chủ | Kẻ lạ không kết nối được |
| Mỗi thiết bị một khóa | `tools/make-dev-certs.sh` cấp 7 chứng chỉ lần chạy đầu; mỗi container chỉ được mount thư mục khóa của chính nó | Lấy được một thiết bị chỉ lấy được một danh tính |
| ACL theo topic | `mosquitto/acl`: thiết bị chỉ ghi báo cáo của mình và đọc lệnh của mình | Thiết bị bị chiếm không ra lệnh, không nghe lén, không giả danh thiết bị khác |
| Hub kiểm người trả lời | Hub lấy ID thiết bị từ topic, không từ payload; từ chối ACK đến từ thiết bị khác | Thiết bị A không xác nhận hộ lệnh của thiết bị B |

Bài diễn tập đóng vai kẻ lạ. Để đóng vai **thiết bị bị chiếm**, chạy:

```bash
docker compose run --rm acl-check     # 6 phép thử, mỗi phép có đối chứng
```

Giới hạn: đây là chứng chỉ phát triển. Khóa của CA nằm trong volume Docker, chứng chỉ hết hạn sau 365 ngày, chưa có cơ chế thu hồi. Thiết bị bị chiếm vẫn báo sai được số đo của chính nó.

## Kiểm thử

Hub (106 test, gồm test canh ranh giới các lớp và test adapter MQTT không cần broker):

```bash
cd backend
pip install -r requirements.txt -r requirements-dev.txt
PYTHONPATH=. pytest -q
```

Thiết bị C++ (61 test GoogleTest: 29 cho máy trạng thái và bộ canh boot, 5 cho phép tính của cảm biến SHT4x, 27 cho runtime với đồng hồ giả): chạy ngay trong lúc build image (`docker compose build`); test hỏng thì không ra image. Các bước chất lượng của CI (clang-format, cppcheck, clang-tidy với cảnh báo là lỗi) đều qua trên Ubuntu 24.04.

## Khi có sự cố: mất mạng, mất điện, hỏng cảm biến

Dashboard và 3D view có hàng nút **Break it** (cần quyền owner). Mỗi nút gây một sự cố **thật** trên hệ thống đang chạy; phản ứng bạn thấy là của hệ thống, không phải kịch bản.

| Sự cố | Hệ thống phản ứng (đo trên Docker) | Cơ chế |
|---|---|---|
| **Quạt mất điện** | Broker báo offline ngay; 0,5 giây sau quạt nối lại, ở trạng thái Off, số boot tăng 1. Hub ghi "Restarted" và đưa trạng thái nhà về "vắng" để cảm nhận lại từ đầu | `bootId` lưu bền; Last Will |
| **Quạt mất mạng 25 giây** | Vài giây sau thẻ quạt chuyển Offline. Lệnh gửi lúc này bị từ chối (409), không xếp hàng. Có mạng lại thì quạt tự nối, không lệnh cũ nào chạy | Last Will; hub không nhận lệnh cho thiết bị offline; lệnh hết hạn sau 30 giây ở cả hub và thiết bị |
| **Cảm biến chính hỏng 45 giây** | Tự động hóa chuyển sang cảm biến dự phòng, ghi cảnh báo; cảm biến chính trở lại thì dùng lại | Chuỗi nguồn đo trong `automation.read_room()` |
| **Cả hai cảm biến hỏng** | Lấy nhiệt độ từ cảm biến tích hợp của quạt. "Có người hay không" là **không biết**: trạng thái nhà đứng yên, quạt giữ nguyên | Như trên (kiểm bằng test, chưa có nút) |
| **Hub im lặng** | Sau 15 phút không thấy nhịp tim của hub: ổ cắm tự tắt, quạt và đèn giữ nguyên | Nhịp tim `homepulse/hub/heartbeat`; sự kiện `HubSilent` trong `fsm.cpp` |
| **Hub sập** | Tự khởi động lại trong vài giây; dữ liệu và phiên đăng nhập còn nguyên; trạng thái nhà về "vắng" | `restart: unless-stopped`; SQLite trên volume |
| **Quạt khởi động lại liên tục** | Lần khởi động thứ 5 liên tiếp mà không lần nào chạy nổi 30 giây, quạt tự khóa (`boot_loop`) và từ chối bật; khởi động lại không gỡ được khóa. Hub báo động mức nghiêm trọng. Owner bấm "Clear fault" để mở | `register_boot()` trong core C++ |

Thay đổi trong hợp đồng message (chỉ thêm, không đổi tên topic): telemetry có `bootId`; lệnh có `expires_at_ms`; topic mới `homepulse/devices/{id}/status` (retained, có Last Will) và `homepulse/hub/heartbeat`.

Vì database đổi cấu trúc, lần đầu chạy bản này cần `docker compose down -v`. Từ đó về sau, khởi động lại hay tạo lại container thiết bị **không** cần xóa dữ liệu nữa.

Thông báo cho người dùng: thiết bị offline hiện thành băng đỏ trên dashboard; mất kết nối tới hub cũng vậy. Trong "Rules and account" có nút bật thông báo hệ thống cho các cảnh báo, hoạt động khi trang đang mở. Thông báo khi đã đóng trang cần Web Push, mà trình duyệt chỉ cho phép qua HTTPS.

Giới hạn còn lại:

- Các nút Break it gửi lệnh mô phỏng tới thiết bị (`--fault-injection on` trong compose); ACL chỉ cho `hub` ghi vào topic đó. Trên phần cứng thật phải bỏ cả topic lẫn quyền này.
- Khi mất mạng, thiết bị không tự chạy luật nhiệt độ: luật vẫn nằm ở hub. Muốn chạy cục bộ thật sự cần công nghệ ở mục "Chạy cục bộ khi mất Wi-Fi" bên dưới.
- Cảm biến dự phòng ở đây là tiến trình thứ hai cùng loại. Hai cảm biến thật cùng hãng, cùng nguồn điện có thể hỏng cùng lúc.

### Chạy cục bộ khi mất Wi-Fi: các lựa chọn

HomePulse hiện phụ thuộc Wi-Fi nhà giữa thiết bị và hub. Các hướng để bớt phụ thuộc:

| Công nghệ | Ý tưởng | Lưu ý |
|---|---|---|
| **Thread + Matter** | Thiết bị tạo mạng lưới riêng (mesh), điều khiển cục bộ không cần Internet | Cần border router còn điện; một số hệ sinh thái vẫn báo thiết bị "unavailable" khi mất Internet, tùy cách hub hiện thực |
| **Zigbee** | Mesh riêng qua một coordinator cục bộ | Trưởng thành, rẻ; cần coordinator |
| **Luật chạy ngay trên thiết bị** | Thiết bị giữ một bản luật tối thiểu (ví dụ quạt tự giảm khi nguội) | Không cần mạng; đây là hướng hợp nhất với kiến trúc hiện tại, mở rộng từ nhánh `HubSilent` của `step()` |
| **Liên kết trực tiếp thiết bị–thiết bị** (binding) | Công tắc điều khiển đèn không qua hub | Có báo cáo thực tế rằng liên kết ngừng hoạt động khoảng một phút sau khi border router mất điện; phải tự thử trước khi tin |
| **BLE dự phòng** | Điện thoại nối thẳng thiết bị khi mạng hỏng | Tôi không tìm được nguồn tin cậy xác nhận cách này hoạt động ổn định; coi là chưa kiểm chứng |

## Hai quyết định đã chốt

- `fault.reset` → chỉ `owner` (lý do ghi trong `backend/app/policy.py`).
- Nhà trống → quạt tắt hẳn (lý do ghi trong `fan_level_when_nobody_home()`, `backend/app/automation.py`).

Cả hai test liên quan đọc thẳng bảng quyền và hàm quyết định, nên nếu bạn đổi ý, chỉ cần sửa một dòng và test vẫn đúng.

Câu hỏi còn mở: `off` vừa là "tắt" vừa là "xóa lỗi". Có nên tách thành hai lệnh không? Nếu tách, phải sửa FSM C++ (Bước A của hướng dẫn).

## Tài liệu

| File | Nội dung |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Kiến trúc theo C4, sơ đồ luồng, triển khai, câu hỏi về cloud |
| [docs/mqtt-contract.md](docs/mqtt-contract.md) | Topic, payload và các quy tắc giữa thiết bị và hub |
| [docs/requirements-traceability.md](docs/requirements-traceability.md) | Từng yêu cầu, nơi hiện thực, và test chứng minh |
| [BAI_TAP_CPP.md](BAI_TAP_CPP.md) | 6 bài tập tự viết lại phần C++ |
| [BAI_TAP_BROKER.md](BAI_TAP_BROKER.md) | 6 bài tập tự làm lại phần bảo vệ broker |
| [docs/CHECKLIST_THIET_BI_THAT.md](docs/CHECKLIST_THIET_BI_THAT.md) | Các bước thử trên điện thoại thật, việc đã làm và chưa làm cho phần cứng thật, chip nào cho loại thiết bị nào |
| [firmware/esp32/README.md](firmware/esp32/README.md) | Firmware ESP-IDF của năm thiết bị: thiết bị nào dùng chip nào, cách build, kích thước. Biên dịch được, **chưa chạy trên board** |
| `../HUONG_DAN_CODE_CORE_HOMEPULSE_A_Z.md` | Lộ trình học từ A đến Z và kiến trúc đích |

## Chưa làm (vẫn thuộc lộ trình trong file hướng dẫn)

- HTTP giữa trình duyệt và hub chưa mã hóa: đây là liên kết yếu nhất còn lại ("Weak" trong 3D view).
- Chứng chỉ mới ở mức phát triển: chưa có thu hồi, chưa có cấp phát lúc sản xuất.
- Thông báo đẩy khi đã đóng trang và ứng dụng Flutter chưa làm (Bước G).
- Trong hub: `store` vẫn được tạo lúc import, ID của quạt và cảm biến vẫn là hằng số, luật tự động chưa là dữ liệu (Bước E, F).
- Firmware cho ESP32-C6/C3 biên dịch được từ cùng mã nguồn với bộ mô phỏng, nhưng chưa chạy trên phần cứng thật; giao diện chưa thử trên điện thoại thật: xem [docs/CHECKLIST_THIET_BI_THAT.md](docs/CHECKLIST_THIET_BI_THAT.md).

## Giới hạn an toàn

Chỉ dùng với thiết bị mô phỏng hoặc phần cứng điện áp thấp. Không điều khiển thiết bị điện lưới, sưởi, khóa cửa, thiết bị y tế.

Three.js (`frontend/vendor/`) theo giấy phép MIT, xem `frontend/vendor/THREE-LICENSE`.
