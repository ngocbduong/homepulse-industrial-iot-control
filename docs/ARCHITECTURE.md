# HomePulse v0.5 — Kiến trúc hệ thống (mô hình C4)

Tài liệu này mô tả hệ thống **đúng như code đang chạy**, theo bốn mức phóng to của mô hình C4, cộng thêm ba sơ đồ động và một sơ đồ triển khai.

Cách xem sơ đồ: GitHub hiển thị Mermaid sẵn. Trong VS Code cần cài extension "Markdown Preview Mermaid Support".

Cách đọc C4: mỗi mức trả lời một câu hỏi.

| Mức | Câu hỏi | Mục |
|---|---|---|
| 1. Context | Hệ thống này là gì, ai dùng, nó nói chuyện với ai bên ngoài? | [1](#1-mức-1--system-context) |
| 2. Container | Nó gồm những tiến trình và kho dữ liệu nào, nối nhau bằng giao thức gì? | [2](#2-mức-2--container) |
| 3. Component | Bên trong một tiến trình có những khối nào? | [3](#3-mức-3--component) |
| 4. Code | Các khối quan trọng nhất hoạt động ra sao? | [4](#4-mức-4--code-các-máy-trạng-thái) |

Quy ước ô: **Tên** / `[loại: công nghệ]` / việc nó làm. Đường nét đứt là ranh giới; đường xanh lá là kết nối có mã hóa và danh tính hai chiều.

---

## 0. Hệ thống có dùng cloud IoT không?

**Có, nhưng chỉ để lưu lịch sử.** HomePulse vẫn là hệ *local-first*: hub, broker và thiết bị chạy trong nhà, và không có quyết định nào chờ cloud. Từ v0.5, hub gửi thêm một bản báo cáo đã lược bỏ thông tin riêng tư sang Kafka, nơi `cloud-history` gộp thành lịch sử theo giờ.

| Câu hỏi | Trả lời |
|---|---|
| Kafka mất thì nhà có chạy không? | Có. Báo cáo nằm chờ trong bảng `outbox` của SQLite, tối đa 700.000 bản (khoảng ba ngày), rồi gửi tiếp đúng thứ tự |
| Lệnh điều khiển có đi qua Kafka không? | Không. Kafka chỉ có một chiều: từ nhà ra |
| Có dùng AWS IoT Core, Azure IoT Hub hay dịch vụ tương tự không? | Không. Trong Compose, "cloud" là hai container trên cùng máy, ở một mạng riêng |
| Dữ liệu "có người ở nhà" đi đâu? | Chỉ vào file SQLite trên máy bạn. Bộ lọc ở `hub/crates/hub/src/cloud.rs`, có test canh |
| Tắt phần cloud thế nào? | Bỏ dòng `HOMEPULSE_KAFKA_BROKERS` trong `docker-compose.yml` |
| Giao diện có tải gì từ CDN không? | Không. Three.js nằm sẵn trong `frontend/vendor/`; chính sách CSP chỉ cho phép tải từ chính hub |
| Khi nào hệ thống cần Internet? | Chỉ lúc **build**: tải image Docker và các thư viện. Build xong có thể rút dây mạng |

Vì sao chọn như vậy:

- **Bề mặt tấn công nhỏ.** Các vụ tấn công hàng loạt vào thiết bị nối mạng thường đi qua một dịch vụ dùng chung hoặc một cổng mở ra Internet. Ở đây không có cả hai.
- **Mất Internet vẫn chạy.** Mọi luật tự động nằm ở hub trong nhà.
- **Sự có mặt, tài khoản và nội dung sự kiện không rời nhà.** Số đo điện năng thì có, và nó vẫn nói lên phần nào thói quen sinh hoạt; người vận hành phía cloud cần biết điều này.

Cái giá phải trả, và khi nào cloud trở nên cần thiết:

| Nhu cầu | Không cloud thì làm thế nào | Khi nào nên thêm cloud |
|---|---|---|
| Điều khiển từ ngoài nhà | VPN về nhà (WireGuard, Tailscale) | Khi người dùng không tự cài được VPN |
| Thông báo đẩy tới điện thoại đã khóa màn hình | Chưa có. Hiện chỉ thông báo khi trang đang mở | Gần như bắt buộc: thông báo đẩy trên iOS và Android đi qua dịch vụ của Apple và Google |
| Cập nhật firmware (OTA) cho nhiều thiết bị | Tự phát từ hub | Khi có hàng trăm thiết bị ở nhiều nhà |
| Quản lý cả đội thiết bị, giám sát tập trung | Không có | Khi bán sản phẩm, không còn là hệ trong một nhà |

Nếu sau này thêm cloud, điểm nối tự nhiên là một **bridge từ Mosquitto** lên dịch vụ MQTT của nhà cung cấp, chỉ đẩy lên những topic được chọn. Thiết bị vẫn chỉ nói chuyện với broker trong nhà, nên phần còn lại của kiến trúc không đổi. Lưu ý khi chọn nhà cung cấp: Google Cloud IoT Core đã ngừng hoạt động từ tháng 8/2023.

---

## 1. Mức 1 — System Context

```mermaid
flowchart TB
  owner["<b>Owner</b><br/>[Người]<br/>Quản lý thiết bị, tài khoản,<br/>xóa lỗi, chạy diễn tập"]
  member["<b>Member</b><br/>[Người]<br/>Xem và điều khiển thiết bị"]
  guest["<b>Guest</b><br/>[Người]<br/>Chỉ xem"]

  hp["<b>HomePulse</b><br/>[Hệ thống phần mềm]<br/>Theo dõi và điều khiển thiết bị trong nhà,<br/>tự động theo người ở nhà và nhiệt độ,<br/>chịu được mất mạng, mất điện, hỏng cảm biến"]

  room["<b>Căn phòng</b><br/>[Thế giới vật lý]<br/>Nhiệt độ, người ra vào, nguồn điện.<br/>Trong bản này được mô phỏng"]

  owner -->|"Trình duyệt, HTTP + WebSocket,<br/>đăng nhập bằng phiên"| hp
  member -->|"Trình duyệt hoặc PWA trên điện thoại"| hp
  guest -->|"Trình duyệt, chỉ đọc"| hp
  hp -->|"Bật, tắt, đổi tốc độ"| room
  room -->|"Nhiệt độ, có người, công suất"| hp

  classDef person fill:#08427b,stroke:#052e56,color:#fff
  classDef system fill:#1168bd,stroke:#0b4884,color:#fff
  classDef world fill:#6b7280,stroke:#4b5563,color:#fff
  class owner,member,guest person
  class hp system
  class room world
```

Điều đáng chú ý ở mức này là **thứ không có trên hình**: không có hệ thống bên ngoài nào. Không cloud, không dịch vụ đăng nhập của bên thứ ba, không API thời tiết.

---

## 2. Mức 2 — Container

"Container" trong C4 nghĩa là một thứ chạy được hoặc lưu được dữ liệu, không nhất thiết là Docker container (dù ở đây chúng trùng nhau).

```mermaid
flowchart TB
  user["<b>Người dùng</b><br/>[Owner, Member, Guest]"]

  subgraph browser["Trình duyệt của người dùng"]
    dash["<b>Dashboard và PWA</b><br/>[JavaScript thuần]<br/>Thẻ thiết bị, biểu đồ 2 phút,<br/>nút demo và gây sự cố"]
    view3d["<b>3D view</b><br/>[JavaScript + Three.js]<br/>Ngôi nhà 3D: thiết bị, người ra vào,<br/>message dạng lá thư, diễn tập tấn công"]
  end

  subgraph home["HomePulse — chạy trong nhà, một máy"]
    hub["<b>Hub</b><br/>[Rust: axum, rumqttc, rusqlite, rdkafka]<br/>MỘT tiến trình: API, đăng nhập,<br/>tự động hóa, MQTT, gửi Kafka"]
    db[("<b>Database</b><br/>[SQLite, 1 file]<br/>Thiết bị, telemetry, lệnh, sự kiện,<br/>tài khoản, phiên, trạng thái nhà")]
    broker["<b>Message Broker</b><br/>[Eclipse Mosquitto 2.0]<br/>Trung chuyển message, giữ Last Will,<br/>kiểm chứng chỉ và ACL"]
    dev["<b>Device x5</b><br/>[C++17, libmosquitto]<br/>2 cảm biến, quạt, đèn, ổ cắm.<br/>Tự quyết nhận hay từ chối lệnh"]
    boot[("<b>Boot history</b><br/>[File trên volume]<br/>Số lần khởi động của từng thiết bị")]
    certs[("<b>Chứng chỉ</b><br/>[Volume, mỗi danh tính một thư mục]<br/>CA riêng; mỗi container chỉ thấy<br/>khóa của chính nó")]
  end

  subgraph cloud["Cloud — mạng riêng, chỉ hub nối được cả hai bên"]
    kafka["<b>Kafka</b><br/>[Apache Kafka, 1 node]<br/>homepulse.telemetry, homepulse.events"]
    history["<b>Cloud history</b><br/>[Rust]<br/>Gộp theo giờ, nhận ra bản tin trùng"]
    hdb[("<b>History</b><br/>[SQLite]")]
  end

  user --> dash
  user --> view3d
  dash -->|"REST + WebSocket, JSON<br/>cookie phiên, cổng 8080"| hub
  view3d -->|"REST + WebSocket, JSON"| hub
  hub -->|"Đọc và ghi, SQL"| db
  hub <-->|"MQTT qua TLS, cổng 8883<br/>chứng chỉ CN=hub"| broker
  dev <-->|"MQTT qua TLS, QoS 1<br/>mỗi thiết bị một chứng chỉ"| broker
  dev -->|"Đọc lúc khởi động, ghi lại"| boot
  certs -.->|"Đọc lúc khởi động"| broker
  hub -->|"Bảng outbox, đã lọc riêng tư"| kafka
  kafka --> history
  history --> hdb

  classDef person fill:#08427b,stroke:#052e56,color:#fff
  classDef container fill:#438dd5,stroke:#2e6295,color:#fff
  classDef store fill:#438dd5,stroke:#2e6295,color:#fff
  class user person
  class dash,view3d,hub,broker,dev,kafka,history container
  class db,boot,certs,hdb store
  linkStyle 5,6 stroke:#16a34a,stroke-width:2px
```

Sáu điều cần nhớ ở mức này:

1. **Người dùng không bao giờ chạm vào broker.** Mọi thứ đi qua hub, nơi có đăng nhập và phân quyền.
2. **Thiết bị không nói HTTP.** Đường duy nhất từ thiết bị vào hub là qua broker. Hub không còn endpoint REST nào cho thiết bị, nên không có gì để giả mạo ở phía đó.
3. **Hub là một tiến trình.** Trước Bước E có thêm một tiến trình "gateway" hỏi hub mỗi 0,5 giây; nay phần đó là một adapter bên trong hub và lệnh được publish ngay lúc nó được lưu.
4. **Hai đường xanh lá là kết nối tới broker:** TLS, hai bên đều trình chứng chỉ, và ACL giới hạn từng danh tính vào topic của nó. Broker không mở cổng nào ra ngoài mạng Compose.
5. **Ba kho dữ liệu, ba chủ:** SQLite thuộc về hub; file boot history thuộc về thiết bị; trong kho chứng chỉ, mỗi container chỉ được mount thư mục của chính nó.
6. **Thiết bị là bên quyết định cuối.** Hub chỉ *xin*; thiết bị trả lời ACK hoặc NACK.

### Bảng topic MQTT

| Topic | Chiều | Nội dung | Ghi chú |
|---|---|---|---|
| `homepulse/devices/{id}/telemetry` | Thiết bị → hub | `deviceId`, `bootId`, `sequence`, `timestampMs`, `state` | Mỗi 2 giây |
| `homepulse/devices/{id}/commands` | Hub → thiết bị | `id`, `command`, `level`, `expires_at_ms`, ... | Publish ngay khi lệnh được lưu; phát lại mỗi 2 giây cho tới khi có ACK hoặc hết hạn |
| `homepulse/devices/{id}/ack` | Thiết bị → hub | `commandId`, `accepted`, `reason`, `state` | Trùng lặp vô hại |
| `homepulse/devices/{id}/status` | Thiết bị → hub | `online`, `bootId` | Retained. Broker tự phát `online: false` khi thiết bị biến mất (Last Will) |
| `homepulse/hub/heartbeat` | Hub → mọi thiết bị | `1` | Mỗi 2 giây, từ chính vòng lặp của hub |
| `homepulse/devices/{id}/sim` | Hub → thiết bị | `action: reboot` hoặc `silence` | Chỉ cho bộ mô phỏng, bật bằng `--fault-injection on` |

Quyền trên từng topic (file `mosquitto/acl`): `hub` đọc telemetry, ack, status và ghi commands, heartbeat, sim. Mỗi thiết bị chỉ ghi telemetry, ack, status **của chính nó** và chỉ đọc commands, sim của chính nó cùng heartbeat. Mọi thứ khác bị từ chối.

---

## 3. Mức 3 — Component

### 3.1 Bên trong Hub

```mermaid
flowchart TB
  client["Dashboard, 3D view"]
  broker["Mosquitto"]
  kafka["Kafka"]
  db[("SQLite")]

  subgraph hub["Hub — một tiến trình Rust (hub/crates/)"]
    main["<b>main.rs</b><br/>Đọc cấu hình, nối các phần, hẹn giờ"]
    subgraph edges["Tiếp xúc với bên ngoài"]
      http["<b>http.rs, auth.rs</b><br/>API, WebSocket, đăng nhập.<br/>Quyền là kiểu của tham số"]
      mqtt["<b>mqtt.rs</b><br/>Topic và payload.<br/>handle(topic, payload)"]
      sec["<b>security.rs</b><br/>Thử tấn công broker"]
      kfk["<b>kafka.rs</b><br/>Gửi outbox, xóa khi đã xác nhận"]
    end
    subgraph usecases["Hệ thống LÀM gì"]
      svc["<b>services.rs</b><br/>Nhận báo cáo, xử lý ACK,<br/>tạo lệnh, hủy lệnh hết hạn"]
      auto["<b>automation.rs</b><br/>Chọn nguồn đo, tiến trạng thái nhà,<br/>xếp lệnh cho quạt"]
      demo["<b>demo.rs</b><br/>Kịch bản demo, mô hình nhiệt"]
    end
    store["<b>store.rs</b><br/>Nơi duy nhất viết SQL"]
    cloud["<b>cloud.rs</b><br/>Cái gì được rời khỏi nhà (hàm thuần)"]
    rules["<b>crate homepulse-rules</b><br/>next_home_state, desired_fan_level<br/>(hàm thuần, no_std, không thư viện)"]
  end

  client <-->|"REST, WebSocket"| http
  broker <-->|"MQTT"| mqtt
  http --> svc
  http --> sec
  http --> demo
  mqtt --> svc
  svc --> auto
  demo --> auto
  auto --> rules
  svc --> store
  auto --> store
  store --> cloud
  store --> db
  store -->|"observe: mọi thay đổi"| http
  store -->|"observe: lệnh mới"| mqtt
  store -->|"outbox"| kfk
  kfk --> kafka

  classDef edge fill:#85bbf0,stroke:#5d82a8,color:#000
  classDef app fill:#fde68a,stroke:#b45309,color:#000
  classDef pure fill:#a7f3d0,stroke:#059669,color:#000
  classDef ext fill:#999,stroke:#666,color:#fff
  class http,mqtt,sec,kfk,main,store edge
  class svc,auto,demo app
  class rules,cloud pure
  class client,broker,db,kafka ext
```

- **Luật tự động không thể chạm vào I/O.** `homepulse-rules` là một crate riêng, `no_std`, không có thư viện nào. Bản Python phải có một test đọc các dòng `import` để canh việc này; ở đây trình biên dịch canh.
- **Khác bản Python:** không còn giao diện `Storage` ở giữa. Use case gọi thẳng `Store`, vì chỉ có một cách lưu trữ và test chạy trên SQLite thật.
- **Không thể quên kiểm quyền.** Hàm xử lý nhận `Allowed<CommandSend>` thì chỉ chạy được khi người gọi đã đăng nhập và có quyền đó.
- **Lỗi nghiệp vụ là một `enum`** (`error.rs`). HTTP đổi nó thành mã trạng thái; MQTT ghi log rồi bỏ message.
- `mqtt::handle(topic, payload)` không đụng mạng, nên toàn bộ đường vào từ thiết bị test được mà không cần broker.
- **Outbox:** báo cáo và bản sao gửi cloud được ghi trong **cùng một giao dịch** SQLite, nên crash không thể tách đôi hai việc.

Bản Python đã được gỡ khỏi mã nguồn (còn trong lịch sử git). Bộ test hành vi viết cho nó được giữ lại và chạy trên hub Rust: `hub/conformance/`.

### 3.2 Bên trong thiết bị: ba lớp C++

```mermaid
flowchart TB
  broker["Mosquitto"]
  bootfile[("Boot history")]

  subgraph dev["Một thiết bị — một tiến trình C++, hai luồng, MỘT chủ sở hữu trạng thái"]
    shell["<b>mqtt_device.cpp</b> (file thực thi)<br/>Tham số dòng lệnh, libmosquitto, TLS,<br/>file boot history, gây sự cố mô phỏng.<br/>Luồng mạng chỉ bỏ message vào Inbox;<br/>luồng chính lấy ra, gọi runtime và tick().<br/>Phần DUY NHẤT không có unit test"]
    subgraph rt["homepulse_runtime — message và thời gian, không mạng"]
      runtime["<b>DeviceRuntime</b><br/>on_message(topic, payload, now)<br/>tick(now)"]
      ack["<b>AckCache</b><br/>32 câu trả lời gần nhất"]
      outbox["<b>Outbox</b> (interface)<br/>publish(topic, payload, retain)"]
    end
    subgraph core["homepulse_core — thuần, không I/O, không heap"]
      fsm["<b>step(kind, state, event)</b><br/>trả về Decision: next, reject.<br/>MỘT hàm thuần chứa mọi luật an toàn"]
      guard["<b>register_boot()</b><br/>5 lần boot liên tiếp, không lần nào<br/>chạy nổi 30 giây, là vòng lặp khởi động"]
    end
  end

  broker <-->|"MQTT qua TLS"| shell
  shell -->|"message, thời gian"| runtime
  runtime -->|"qua Outbox"| outbox
  outbox -.->|"hiện thực bằng libmosquitto"| shell
  runtime --> ack
  runtime -->|"mỗi lệnh, mỗi phép đo,<br/>mỗi lần hết giờ"| fsm
  shell -->|"lúc khởi động"| guard
  shell <-->|"đọc và ghi"| bootfile

  classDef comp fill:#85bbf0,stroke:#5d82a8,color:#000
  classDef mid fill:#fde68a,stroke:#b45309,color:#000
  classDef pure fill:#a7f3d0,stroke:#059669,color:#000
  classDef ext fill:#999,stroke:#666,color:#fff
  class shell comp
  class runtime,ack,outbox mid
  class fsm,guard pure
  class broker,bootfile ext
```

| Lớp | Phụ thuộc | Kiểm chứng |
|---|---|---|
| `homepulse_core` | Chỉ thư viện chuẩn C++ | 34 test: mọi luật của `step()` và bộ canh boot |
| `homepulse_runtime` | `core` + thư viện JSON | 27 test với đồng hồ giả và `Outbox` ghi lại: lệnh trùng, lệnh hết hạn, message hỏng, hub im lặng, boot loop |
| `mqtt_device.cpp` | Hai lớp trên + libmosquitto | Chỉ qua hệ thống Docker thật |

Ranh giới quan trọng nhất của cả dự án nằm ở phần xanh lá: `step()` là hàm thuần. Nó không biết MQTT, file hay đồng hồ, không cấp phát bộ nhớ, không ném exception. Vì vậy nó biên dịch cho vi điều khiển mà không sửa, và bộ test trên PC cũng là bộ test của firmware.

---

## 4. Mức 4 — Code: các máy trạng thái

C4 khuyên chỉ vẽ mức 4 cho phần thật sự quan trọng. Ở HomePulse đó là ba máy trạng thái.

### 4.1 Thiết bị (C++, `fsm.cpp`)

```mermaid
stateDiagram-v2
  [*] --> Off: có điện (luôn bắt đầu ở Off)
  Off --> Starting: on hoặc setLevel 1..3
  Starting --> Running: hết thời gian khởi động
  Starting --> Starting: setLevel 1..3 (đổi tốc độ)
  Running --> Running: setLevel 1..3
  Starting --> Off: off hoặc setLevel 0
  Running --> Off: off hoặc setLevel 0
  Running --> Off: hub im lặng 15 phút (chỉ ổ cắm)
  Running --> FaultLockout: quá nhiệt hoặc quá dòng (quạt)
  Off --> FaultLockout: 5 lần khởi động liên tiếp không lần nào ổn định
  FaultLockout --> FaultLockout: mọi lệnh khác bị từ chối
  FaultLockout --> Off: off (cách DUY NHẤT xóa lỗi)
```

Chữ ký của cả máy trạng thái: `Decision step(Kind, const State&, const Event&) noexcept`. Lệnh là enum; chuỗi `"on"`, `"setLevel"` chỉ tồn tại ở biên JSON trong `runtime.cpp`.

### 4.2 Vòng đời một lệnh (hub, `store.rs` + `services.rs`)

```mermaid
stateDiagram-v2
  [*] --> pending: người dùng hoặc tự động hóa tạo lệnh
  pending --> acknowledged: thiết bị trả ACK
  pending --> rejected: thiết bị trả NACK
  pending --> timed_out: quá 30 giây không có trả lời
  acknowledged --> [*]
  rejected --> [*]
  timed_out --> [*]
```

Chuyển trạng thái ra khỏi `pending` là nguyên tử (`UPDATE ... WHERE status = 'pending'`), nên ACK đến muộn sau khi lệnh đã hết hạn không đổi được gì.

### 4.3 Trạng thái nhà (hub, `automation.rs`)

```mermaid
stateDiagram-v2
  [*] --> away: hub khởi động, hoặc quạt hay cảm biến vừa restart
  away --> arriving: cảm biến thấy có người
  arriving --> home: vẫn có người sau 5 phút
  arriving --> away: 2 phút không thấy ai
  home --> away: 10 phút không thấy ai
  home --> home: không còn cảm biến hiện diện nào (đứng yên)
```

Nguồn đo được chọn theo thứ tự: cảm biến chính → cảm biến dự phòng → nhiệt độ từ chính quạt. Ở bước cuối, "có người" là *không biết*, và máy trạng thái này không được phép chuyển.

---

## 5. Sơ đồ động

### 5.1 Người dùng bấm "Turn on"

```mermaid
sequenceDiagram
  autonumber
  actor U as Người dùng
  participant D as Dashboard
  participant H as Hub
  participant DB as SQLite
  participant B as Mosquitto
  participant V as Thiết bị (C++)

  U->>D: Bấm Turn on
  D->>H: POST /api/devices/{id}/commands (cookie phiên)
  H->>H: Kiểm quyền, kiểm thiết bị đang online
  H->>DB: Lưu lệnh, trạng thái pending, hạn 30 giây
  H->>B: PUBLISH .../commands (ngay lúc lưu)
  H-->>D: 202 + WebSocket "command"
  D-->>U: Thẻ hiện "Waiting…"
  B->>V: Lệnh
  V->>V: Đã thấy id này? Hết hạn? step() cho phép?
  V->>B: PUBLISH .../ack (accepted, state)
  B->>H: ACK, trên topic của đúng thiết bị đó
  H->>H: Thiết bị trả lời có phải thiết bị được gửi lệnh?
  H->>DB: pending → acknowledged (nguyên tử), cập nhật trạng thái thiết bị
  H-->>D: WebSocket "command_status" + "device_state"
  D-->>U: Thẻ hiện "On"
```

Màn hình chỉ đổi ở bước 15, sau khi thiết bị đã tự xác nhận. Nếu bước 5 thất lạc, hub phát lại lệnh còn chờ mỗi 2 giây cho tới khi có trả lời hoặc hết hạn.

### 5.2 Người về nhà, quạt tự chạy rồi tự giảm

```mermaid
sequenceDiagram
  autonumber
  participant S as Cảm biến
  participant H as Hub (automation)
  participant F as Quạt

  S->>H: 29,5 °C, có người
  H->>H: away → arriving. Chưa làm gì
  Note over H: Chờ 5 phút. Nếu 2 phút không thấy ai: quay về away
  S->>H: 29,5 °C, vẫn có người
  H->>H: arriving → home. Nóng và quạt dưới mức 2
  H->>F: setLevel 2 (lý do: hot)
  F-->>H: ACK
  Note over H: Giữ nguyên 5 phút sau mọi lệnh
  S->>H: 26,8 °C, có người
  H->>F: setLevel 1 (lý do: cooled_down)
  F-->>H: ACK
  Note over H,F: Giữa 27 và 29 °C: không đổi gì
```

### 5.3 Quạt mất điện rồi có lại

```mermaid
sequenceDiagram
  autonumber
  participant F as Quạt
  participant B as Mosquitto
  participant H as Hub

  Note over F: Mất điện. Không kịp chào
  B->>H: Last Will: status online=false
  H->>H: Đánh dấu offline, ghi cảnh báo, từ chối lệnh mới cho quạt
  Note over F: Có điện lại
  F->>F: Đọc boot history, bootId + 1. Trạng thái bắt đầu ở Off
  F->>B: status online=true, rồi telemetry với bootId mới
  B->>H: Chuyển tiếp
  H->>H: bootId đổi: ghi "Restarted", trạng thái nhà về away
  Note over H: Cảm nhận lại từ đầu. Không tự bật lại quạt
```

---

## 6. Triển khai (Docker Compose, một máy)

```mermaid
flowchart TB
  phone["Điện thoại, máy tính<br/>trong cùng mạng LAN"]

  subgraph host["Máy chủ trong nhà (Docker)"]
    subgraph net["Mạng nội bộ của Compose"]
      cp["control-plane (hub)<br/>restart: unless-stopped<br/>user thường, cổng 8000"]
      mq["mqtt (Mosquitto)<br/>restart: unless-stopped<br/>không mở cổng ra máy chủ"]
      cert["certs<br/>chạy một lần rồi thoát:<br/>cấp chứng chỉ"]
      d1["sensor-device"]
      d2["backup-sensor-device"]
      d3["fan-device"]
      d4["light-device"]
      d5["plug-device"]
    end
    v1[("volume homepulse-data<br/>SQLite")]
    v2[("volume device-state<br/>boot history")]
    v3[("volume certs<br/>mỗi container mount<br/>một thư mục con")]
    fe["./frontend<br/>(gắn chỉ đọc)"]
  end

  phone -->|"http://IP-máy:8080"| cp
  cp --- v1
  cp --- fe
  cp --- mq
  d1 & d2 & d3 & d4 & d5 --- mq
  d1 & d2 & d3 & d4 & d5 --- v2
  cert --> v3
  v3 --- mq
  v3 --- cp
  v3 --- d3

  classDef node fill:#438dd5,stroke:#2e6295,color:#fff
  class cp,mq,d1,d2,d3,d4,d5,cert node
```

| Cổng | Mở cho | Lý do |
|---|---|---|
| 8080 → hub | Cả mạng LAN | Để điện thoại mở được; mọi endpoint người dùng đều cần đăng nhập |
| Broker (8883) | Không mở ra máy chủ | Chỉ các container trong mạng Compose tới được; vào được cũng phải có chứng chỉ |

Trên hình chỉ vẽ đường nối volume chứng chỉ tới broker, hub và quạt cho đỡ rối; bốn thiết bị còn lại cũng mount thư mục riêng của mình theo cùng cách.

Năm tiến trình thiết bị chạy cùng một file thực thi, khác nhau ở tham số `--id` và `--kind`. Trên phần cứng thật, mỗi cái là một vi điều khiển riêng và `device-state` là bộ nhớ flash của chính nó.

---

## 7. Ba vùng tin cậy

Đây là góc nhìn bảo mật của cùng hệ thống, và là thứ 3D view vẽ ra.

| Vùng | Ai ở trong | Danh tính | Tình trạng hiện tại |
|---|---|---|---|
| Người dùng | Trình duyệt, điện thoại | Phiên đăng nhập, 3 vai trò | Có đăng nhập. Chưa mã hóa (HTTP) |
| Hub | Hub, database | Chứng chỉ `CN=hub` tới broker | Mã hóa, có danh tính |
| Thiết bị | Broker, 5 thiết bị | Mỗi thiết bị một chứng chỉ, CN là ID thiết bị | Mã hóa, có danh tính, ACL theo topic |

Vùng thiết bị giờ có ba lớp, xếp từ ngoài vào:

1. **Broker** không cho ai vào nếu không có chứng chỉ do CA của bạn ký.
2. **ACL** giữ mỗi thiết bị trong topic của chính nó, nên một thiết bị bị chiếm không ra lệnh hay giả danh được thiết bị khác.
3. **Máy trạng thái C++** từ chối giá trị ngoài khoảng và lệnh hết hạn, kể cả khi hai lớp trên bị vượt qua.

Kiểm chứng: bài diễn tập trong 3D view đóng vai kẻ lạ (lớp 1); `docker compose run --rm acl-check` đóng vai thiết bị bị chiếm (lớp 2); unit test C++ kiểm lớp 3.

Điều các lớp này **không** chặn: một thiết bị bị chiếm vẫn báo sai số đo của chính nó, và ai lấy được khóa của CA thì cấp được mọi danh tính.

---

## 8. Đối chiếu với kiến trúc đích

File `HUONG_DAN_CODE_CORE_HOMEPULSE_A_Z.md` mô tả kiến trúc đích. So với hiện trạng:

| Hạng mục | Hiện tại (v0.5) | Còn lại | Bước |
|---|---|---|---|
| Gateway | **Đã xong:** là adapter trong hub, publish ngay khi có lệnh | — | E |
| Lớp nghiệp vụ | **Đã xong:** luật là crate riêng không phụ thuộc gì, lỗi nghiệp vụ riêng | ID thiết bị là hằng số; luật chưa là dữ liệu | E, F |
| Broker | **Đã xong:** TLS, chứng chỉ riêng từng thiết bị, ACL theo topic | Thu hồi chứng chỉ; cấp phát lúc sản xuất | D |
| FSM thiết bị | **Đã xong:** hàm thuần `step()`, lệnh là enum, `Starting` là trạng thái thật | — | A |
| Test thiết bị | **Đã xong:** 61 test C++, runtime test được không cần broker | File thực thi mỏng chỉ kiểm qua Docker | C |
| Tên topic | `homepulse/devices/...` | `hp/v1/...` (có phiên bản) | B |
| HTTP | Không mã hóa | TLS qua reverse proxy | G |
| Phần cứng | Mô phỏng. Firmware ESP-IDF cho ESP32-C6/C3 (`firmware/esp32/`) biên dịch được từ cùng mã nguồn, chưa chạy trên board | Chạy trên board, đo RAM và thời gian, OTA có chữ ký | v0.9 |
