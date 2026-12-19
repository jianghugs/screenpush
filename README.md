# 屏幕推流器 · ScreenPush

一台闲置的 Android 手机，就是一个能**自己开机就干活**的 RTMP 摄像头 / 屏幕推流端。

支持**摄像头**（后置 / 前置，随屏幕方向自动转正）与**屏幕采集**两种视频源，内置 HTTP 控制接口，可远程开播停播、改参数、查状态；配上开机自启与前台服务，断电重启后也能自己接着推。

集群 Web 看板与 MCP 的现行功能以 [服务端说明](server/README.md) 为准：`/` 默认告警前 10 条、`/?watch=all`（含离线，最多 500 条）全量查看，表格支持 `offline` / `any` 告警筛选；配置历史 `/config-history` 与回滚、单设备覆盖 JSON、批量备注/分组/清理、登录会话、MCP 令牌轮换、告警 Webhook（确认/静默需批准权限，审计脱敏；SQLite 持久化原子认领 + 成功 30 分钟/失败 10 分钟退避，HTTP 200 但 errcode≠0 视为失败）及 APK 多版本、`/m` 移动快捷页、`/dl` 下载码和二维码。MCP 当前仅 3 工具：`list_fleet_devices`、`fill_adb_serials`（调用方显式 `mapping`/`items`）、`set_device_note`；没有 ADB 缓存或桥接。只改备注不会触发配置待生效。

v3.9 起多了另一层能力：把几十上百台这样的手机当**集群**管——设备每 10 分钟向自建看板上报 CPU / 内存 / 温度 / 流量 / 在线时长，看板按「全局默认 → 分组模板 → 单设备覆盖」三级把推流配置下发回来，APK 收到就地热应用。配套服务端在 [`server/`](server/)，见 [手机集群](#手机集群v39)。

> 竖屏单栏 / 横屏两栏自适应；摄像头源默认**不出画面**，点一下才出图（省电、防误播）。

![主界面 · 横屏两栏 · 摄像头待机（默认不出画面）](docs/images/idle-landscape.jpg)

---

## 目录

- [下载安装](#下载安装)
- [特性](#特性)
- [截图](#截图)
- [快速开始](#快速开始)
- [内置 HTTP 接口](#内置-http-接口)
- [手机集群（v3.9+）](#手机集群v39)
- [自动同意 USB 调试授权（v4.1+）](#自动同意-usb-调试授权v41)
- [权限与系统限制](#权限与系统限制)
- [工作原理](#工作原理)
- [已知限制](#已知限制)
- [License](#license)

---

## 下载安装

直接装现成包：[**Releases · v4.1**](https://github.com/jianghugs/screenpush/releases/latest) → `screenpush-v4.1.apk`

- 要求 Android 10（API 29）及以上
- release 签名，可直接安装

自己编译见 [快速开始](#快速开始)。

---

## 特性

**视频源**
- 摄像头：Camera2 直出 `YUV_420_888` → CPU 旋转 → NV12 → MediaCodec(H.264)，后置 / 前置都按传感器方向正确转正，横竖屏切换时流不断
- 屏幕：MediaProjection 采集，配合悬浮窗权限可远程开播
- 一键翻转前后摄像头

**编码与推流**
- H.264 硬编，分辨率 1080p / 720p，帧率 30 / 24 / 15，码率自定义
- 音频三选一：内部声音 / 麦克风 / 关闭（AAC-LC 44.1kHz）
- 推流通道基于 [RootEncoder](https://github.com/pedroSG94/RootEncoder) 的 `RtmpClient`，自带断线重连与码率统计

**使用形态**
- 多目标管理：保存多个 RTMP 地址与参数组合，随时切换
- 画面方向：竖屏 / 横屏 / **跟随屏幕**（转屏后自动重建设备会话，不中断推流）
- 预览开关：摄像头源默认不出画面，点「打开画面」才点亮预览；推流中也能随时开关预览而不影响推流
- 开机自启：`BOOT_COMPLETED` → 前台服务（`foregroundServiceType="mediaProjection|camera"`）→ 自动起流
- 首启引导：相机 / 通知 / 悬浮窗 / 自启动 / 电池白名单 / 自动同意调试授权 六项一次性检查
- 内置 HTTP API + 网页版接口文档（`/doc`）与 OpenAPI 描述（`/openapi.json`）
- **自动同意 USB 调试授权**（v4.1）：无障碍服务监听弹窗，出现「允许 USB 调试吗 / RSA 密钥指纹」时自动点允许，电脑端 `adb` 掉线重连不必人工确认
- **摄像头断流自动重连**（v4.4）：摄像头源与屏幕源同一套 2 / 5 / 10 / 20 秒退避（最多 5 次），并尊重服务端 `reconnect` 开关；集群上报会带上 APK 版本、`reconnect`、`adaptive`，设备页直接显示「APK 4.4 · 重连开」
- **集群上报**（v3.9）：注册 / 心跳 / 接收下发配置并热应用，见 [手机集群](#手机集群v39)

---

## 截图

> 截图中的内网地址、设备号已隐去。横竖屏各有对应布局。

**横屏 · 两栏**

| 主界面 · 摄像头待机（默认不出画面） | 目标列表 |
|---|---|
| ![](docs/images/idle-landscape.jpg) | ![](docs/images/targets.jpg) |

| 编辑目标 · 上（名称 / 地址 / 视频源 / 方向） | 编辑目标 · 下（分辨率 / 帧率 / 码率） |
|---|---|
| ![](docs/images/edit-1.jpg) | ![](docs/images/edit-2.jpg) |

| 首次启动 · 开工准备 | 内置接口文档（App 内可看） |
|---|---|
| ![](docs/images/onboarding.jpg) | ![](docs/images/api-doc.jpg) |

**竖屏 · 单栏**

| 主界面 · 摄像头待机（默认不出画面） | 目标列表 |
|---|---|
| ![](docs/images/portrait-main.jpg) | ![](docs/images/portrait-targets.jpg) |

| 编辑目标 | 首次启动 · 开工准备 |
|---|---|
| ![](docs/images/portrait-edit.jpg) | ![](docs/images/portrait-guide.jpg) |

---

## 快速开始

**环境**：JDK 17、Android SDK 35（`compileSdk 35` / `minSdk 29` / `targetSdk 34`）、Gradle 8.x

```bash
# 记得先在 local.properties 里写 sdk.dir
./gradlew assembleDebug
# 产物：app/build/outputs/apk/debug/app-debug.apk
```

安装后第一次打开会弹「开工准备」清单，把相机、通知、悬浮窗（屏幕源远程开播需要）、自启动、电池白名单逐项打开，然后：

1. 点右上「+ 新建」填 RTMP 地址（如 `rtmp://192.168.1.10:1935/live`）与参数
2. 选视频源：屏幕 / 后置 / 前置
3. 点「开始推流」；屏幕源会弹系统录屏授权框——Android 13 及以下授权一次即可在进程内复用，Android 14+ 每次起流都要重新确认

---

## 内置 HTTP 接口

App 运行期间在 `0.0.0.0:8866` 监听，**无鉴权**（同一局域网直接调用），完整文档见 App 内「文档 ›」或 `GET /doc`。

```bash
# 查状态
curl http://<手机IP>:8866/api/v1/status

# 用当前目标开播 / 停播
curl -X POST http://<手机IP>:8866/api/v1/start
curl -X POST http://<手机IP>:8866/api/v1/stop

# 临时改参数开播（不落盘）
curl -X POST http://<手机IP>:8866/api/v1/start -H 'Content-Type: application/json' \
  -d '{"res":1080,"fps":30,"bitrate":4500,"audio":"mic"}'

# 读取 / 修改当前目标
curl http://<手机IP>:8866/api/v1/config
curl -X PUT http://<手机IP>:8866/api/v1/config -H 'Content-Type: application/json' \
  -d '{"source":"front","autoStart":true}'

# 目标增删改查
curl http://<手机IP>:8866/api/v1/targets
```

| 接口 | 说明 |
|---|---|
| `GET /api/v1/status` | 状态：`state / running / url / size / bitrateKbps / uptimeSec / retry / lastError / audio / source / version / reconnect / adaptive` |
| `POST /api/v1/start` | 开始推流（可带临时参数） |
| `POST /api/v1/stop` | 停止推流 |
| `GET`·`PUT /api/v1/config` | 读取 / 修改当前目标 |
| `GET`·`POST /api/v1/targets`、`DELETE /api/v1/targets?id=` | 目标列表 / 新增更新 / 删除 |
| `GET /api/v1/version` | 版本信息 |
| `GET /doc`、`GET /openapi.json` | 网页文档、OpenAPI 3.0 |

摄像头上限：**摄像头源只能前台起流**（预览与编码共用同一路相机），远程 `start` 对摄像头源返回 `409 / need_foreground`；屏幕源需要录屏授权——Android 13 及以下在手机上授权过一次后，进程存活期间可远程反复 `start/stop`；Android 14+ 每次起流都要重新授权，远程 `start` 返回 `409 / need_projection_consent`。

集群相关的一个接口（v3.9 起）：

```bash
# 读写集群配置（地址 / 注册密钥 / 区域 / 上报间隔），resetToken=true 会重新注册
curl http://<手机IP>:8866/api/v1/fleet
curl -X PUT http://<手机IP>:8866/api/v1/fleet -H 'Content-Type: application/json' \
  -d '{"url":"https://models.jianghugs.shop","key":"sk-reg-xxx","region":"lab","reportSec":600}'
```

`GET /api/v1/status` 同时多出 `serial`、`serialProbe`、`model`、`consentCached`、`consentReusable`、`serviceAlive` 等字段，`version` / `versionCode` 现在读的是 `BuildConfig`，不再写死。

---

## 手机集群（v3.9+）

几十台手机各自推流时，逐台改参数不现实。`server/` 提供一套**纯标准库**（`http.server` + `sqlite3` + `hashlib.scrypt`，单文件 `app.py`，无第三方依赖）的看板服务端：

- Web 登录看板：负载总览、设备、下发、分组、模板、用户、操作日志
- 设备三步走：**注册**（`X-Register-Key`）→ **Web 批准**（可填 ADB 序列号 / 分组）→ **心跳上报**（默认 10 分钟一次，带 `cpu / mem / disk / temp / battery / rx / tx / uptime_s / state / bitrate_kbps`）
- 配置三级优先级：`settings.device_base`（全局默认）→ `groups.template_id`（分组模板）→ `device_cfg`（单设备覆盖）；上报响应里直接带回当前生效配置，APK 有变化就写回本地偏好并热重启推流
- 账号角色：`admin` / `operator` / `viewer`；密码 `scrypt` 加盐、会话 Cookie `__Host-fleet`、每会话 CSRF、连续 5 次失败锁 15 分钟、所有写操作进不可变 `audit` 表
- APK 下载：`GET /push.apk?k=<下载码>`，下载码在设备页显示

部署（Docker，镜像 `python:3.12-slim`，非 root uid 10001，端口 8093）：

```bash
mkdir -p /opt/fleet && cp -a server/. /opt/fleet/ && cd /opt/fleet
docker compose up -d --build
cat /opt/fleet/data/bootstrap-admin.txt     # 初始管理员密码（0600）
```

首次启动创建 `admin`（`ADMIN_USER` 可改），密码取 `ADMIN_PASSWORD`，不设则随机生成；账号带 `must_change=1`，首次登录强制改密。数据全在 `DATA_DIR/fleet.db`，备份该目录即可。**完整说明见 [`server/README.md`](server/README.md)。**

> `device_id` 由 `ANDROID_ID` 派生（非 root 应用在 Android 10+ 拿不到 `ro.serialno`），所以看板上的「ADB 序列号」是手填显示名，不影响主键与令牌。

### MCP（公网 `/mcp-rpc`）

管理员登录后 `/mcp` 页可复制 DSH 接入配置（`https://<域名>/mcp-rpc`，`Authorization: Bearer <MCP_TOKEN>`）。设备名称可在 Web「设备」页手填，也可由调用方通过 `fill_adb_serials` 传入显式的 `device_id → adb_serial` 映射填写；服务端没有 ADB 缓存、不运行 adb，ADB 缓存 / 桥接 / 自动匹配填名已移除（`mcp/fleet_adb_mcp.py --sync` / `--watch` 已删除，不再有 `/api/v1/mcp/adb-sync` 与 `settings.adb_cache*`）。

只暴露 3 个工具：`list_fleet_devices`、`fill_adb_serials`、`set_device_note`。语义：`device_id` 是 APK Android ID（`apk_device_id`），设备名 `name`（≤32 字符），`note` 是备注（≤120 字符）；只操作 approved 设备，超长/非法逐项返回原因、不截断；`fill_adb_serials` 需调用方传入 `items`（`[{device_id, adb_serial}]`）或 `mapping`（`{"<device_id>": "<adb_serial>"}`），支持 `dry_run` / `overwrite`，写后重读验证 `after_name`；`set_device_note` 支持 `expected_note` 旧值守卫；只改备注，不改配置版本、不触发配置待生效，仅写审计。完整说明见 [`mcp/README.md`](mcp/README.md)。

---

## 自动同意 USB 调试授权（v4.1+）

`AutoAllowService`（无障碍服务）监听窗口变化，在 USB 调试授权弹窗出现时自动点「允许」，让电脑端 `adb` 掉线重连后不必人工确认。

开启方式：首启引导第 6 项「自动同意调试授权」→ 跳到系统无障碍设置，打开「屏幕推流器 · 自动同意调试」。主界面会显示「已开 · 已代点 N 次」或「未开」。

防误点是按**正向特征**判断的，不只看有没有按钮：

- 必须同时出现 `usb` 与 `调试`（或 `debug`）
- 必须带正向特征之一：`指纹`、`rsa`、`允许 usb 调试`、`always allow`
- 树里出现 `撤销 / 撤消 / 取消 / 拒绝 / 停用 / revoke / deny / cancel / disable` 任一即整棵树放弃——这样「撤消 USB 调试授权」的确认框不会被点到确定

> ⚠️ 已知问题：`DENY_TEXT` 里含「取消」，而标准 USB 授权弹窗本身带一个「取消」按钮，导致该弹窗会被整树放弃。目前只在无障碍树未暴露「取消」的情况下才会命中。修复方向是收窄拒绝词表。

---

## 权限与系统限制

| 权限 | 用途 |
|---|---|
| `CAMERA` | 摄像头采集（含后台采集，需 `foregroundServiceType="camera"`） |
| `RECORD_AUDIO` | 麦克风音频 |
| `FOREGROUND_SERVICE` + `FOREGROUND_SERVICE_MEDIA_PROJECTION` + `FOREGROUND_SERVICE_CAMERA` | 后台持续推流 |
| `POST_NOTIFICATIONS` | 前台服务通知 |
| `RECEIVE_BOOT_COMPLETED` | 开机自启 |
| `SYSTEM_ALERT_WINDOW` | 后台起流时拉起界面的兜底 |
| `REQUEST_IGNORE_BATTERY_OPTIMIZATIONS` | 申请电池白名单 |
| `BIND_ACCESSIBILITY_SERVICE`（无障碍） | 自动同意 USB 调试授权（v4.1，需手动在系统设置里开启） |

国产 ROM（MIUI / hyperOS 等）额外注意：

- 「自启动」与「后台弹出界面」必须手动放行，否则重启后服务起得来、界面起不来
- 电池策略设为「无限制」，否则锁屏一段时间后被冻结
- **录屏授权按版本不同**：Android 13 及以下授权一次可在进程内复用，Android 14+ 每次起流都要在系统弹窗里点「立即开始」，无法缓存或复用
- 摄像头源不涉及录屏授权，但要求 App 处于前台

---

## 录屏授权：按 Android 版本行为不同

`MediaProjection`（录屏）授权的规则在 Android 14 发生断裂，Android 15 更严，本 App 按系统版本分别适配：

| 行为 | Android 13 及以下 | Android 14 / 15 |
|---|---|---|
| 授权结果能否复用 | **进程内可复用多次**（本 App 会缓存，重复起流不弹框） | **一次会话一次授权**，复用会抛 `SecurityException` 或立刻被收回 |
| 远程 `start` 能否免弹框 | 能（授权一次后） | 不能，返回 `409 need_projection_consent` |
| 授权弹窗形态 | 直接问「开始录制或投放」 | 会先让你选「单个应用 / 整个屏幕」（本 App 已强制整屏，避免只录到一个 App） |
| 进程重启 / 手机重启后 | 需重新授权 | 需重新授权 |

由此产生的正常现象（不是 bug）：

- **Android 14+**：每次点「开始推流」都会弹系统确认框，点「立即开始」即可；屏幕源无法完全远程启动（HTTP `start` 返回 `409 need_projection_consent`）
- **Android 13 及以下**：授权一次后进程内复用，重复起流和远程 `start/stop` 都不再弹框；但手机重启或进程被杀后需要重新授权一次
- **摄像头源不需要录屏授权**，因此摄像头推流没有这个弹窗，也不受这条限制（但仍需 App 在前台）
- v3.2 及更早版本报的「启动异常：录屏授权被系统收回」，就是复用过期 token 导致的静默失败；v3.3 起按版本分别处理（13 及以下复用、14+ 用完即弃），若仍提示「录屏授权已失效」，再点一次「开始推流」即可
- 无论哪个版本，**录屏授权 token 都绑定进程**，无法存盘：所以「屏幕源开机自启」在任何版本上都做不到真正自动，重启后必须人工授权一次；能自动的只有进程存活期间的远程 `start`（Android 13 及以下免弹框）

## 工作原理

```
摄像头：Camera2 → ImageReader(YUV_420_888) → CPU 旋转(NV12) → MediaCodec(H.264) ┐
屏幕　：MediaProjection → ImageReader → MediaCodec(H.264) ─────────────────────┤→ RtmpClient → RTMP
音频　：AudioRecord(44.1k) → MediaCodec(AAC-LC) ──────────────────────────────┘
```

- 摄像头旋转放在 CPU 侧做（`CamPipeline.rotateY()`），代价是 1080p30 时约占一个中等核心，换来的是任何角度都不出「翻转/黑边」
- 转屏不重启流：`switchGeometry()` 重建相机与编码器会话，并把 PTS 偏移接续上，观众端看到的是连续画面
- 界面层竖屏/横屏两套 XML（`res/layout` 与 `res/layout-land`），无第三方 UI 框架

主要文件：

```
app/src/main/java/com/dsh/screenpush/
├── capture/
│   ├── CamPipeline.java      # 摄像头采集 + 旋转 + 编码
│   ├── P3Pipeline.java       # 屏幕采集 + 编码（v3.4 起走 GL 桥接）
│   ├── GlBridge.java         # GL 纹理中转，屏幕源缩放 / 旋转交给 GPU
│   ├── H264Encoder.java      # MediaCodec 封装（Surface 模式）
│   ├── AacEncoder.java       # AAC 编码
│   └── RtmpPublisher.java    # RTMP 推流（封装 RootEncoder RtmpClient）
├── CameraStreamer.java       # 摄像头会话单例（前台/后台共用）
├── StreamService.java        # 前台服务，保活与后台起流
├── BootReceiver.java         # 开机自启
├── ApiServer.java            # 内置 HTTP 接口
├── AutoAllowService.java     # 无障碍服务：自动同意 USB 调试授权（v4.1）
├── FleetReporter.java        # 集群注册 / 心跳上报 / 下发配置热应用（v3.9）
├── Capabilities.java         # 编码器能力探测（分辨率 / 帧率上限）
├── AdaptiveController.java   # 按负载 / 温度自动调整参数
├── Dev.java                  # 设备标识探测链 + probe() 诊断
├── Consent.java              # 录屏授权缓存与复用策略（按 Android 版本）
├── Prefs.java / Status.java / Ui.java / DocRender.java   # 偏好、运行态、控件工厂、文档渲染
├── MainActivity.java         # 主界面
├── TargetsActivity.java      # 目标列表
├── EditActivity.java         # 目标编辑
└── ApiDocActivity.java       # 接口文档

server/                       # 集群看板服务端（纯标准库，见 server/README.md）
```

---

## 已知限制

- 摄像头源必须 App 在前台才能起流（Android 对相机后台访问的限制），开机自启只对**屏幕源**完全自动
- Android 14+ 屏幕源每次起流都要人工确认一次录屏授权（系统不允许复用），无法绕过；Android 13 及以下授权一次即可复用；摄像头源没有这个限制
- CPU 侧旋转在高分辨率高帧率下会吃性能，长时间 1080p30 建议给手机散热
- 只实现了 RTMP 推流（H.264 + AAC），没有 RTSP / SRT / 本地录制
- **自动同意 USB 调试授权依赖无障碍服务**，只在屏幕唤醒、系统弹窗实际渲染时才能命中；锁屏或弹窗被系统收起时点不到
- 集群上报依赖手机能访问到看板地址；注册后需在 Web 端**人工批准**一次，未批准期间上报返回 `403 pending_approval`

---

## License

[MIT](LICENSE)
