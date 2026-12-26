# 屏幕推流器 · 内置接口文档

App 内置 HTTP 接口：**无鉴权**，同一局域网用 curl / adb 桥接直接调用，可远程启动/停止推流、改配置、查状态。
接口随 App 进程存活；App 未运行时接口不可用。

- 版本：API v1
- 监听：`0.0.0.0:8866`
- 基础地址：`http://<手机IP>:8866`
- 鉴权：无（不需要任何 header / token）
- 返回：JSON，UTF-8

## 请求防护（v4.4 起）

- **拒绝浏览器来源**：带 `Origin` 头，或 `Sec-Fetch-Site` 不是 `none`（顶层导航）的请求一律 **403** `cross_site_blocked`。
  局域网里任意网页 / 本地页面不能再用 `fetch()` 驱动本机接口。curl、adb 桥接、Python `urllib` 不带这些头，不受影响。
- **POST/PUT 带请求体必须 `Content-Type: application/json`**（或 `application/*+json`），否则 **415** `unsupported_media_type`。
  无请求体的 `POST /api/v1/stop` 不受影响。
- **请求体上限 64KB**：`Content-Length` 超过 65536 直接 **413** `payload_too_large`（不再截断）。
- **参数校验**：`res` 只允许 `720/1080/1440`；`fps` `1..60`；`bitrate` `100..40000`；
  `orient` 只允许 `portrait/landscape/follow`（或 `0/1/2`）；`audio` 只允许 `internal/mic/none`（或 `0/1/2`）；
  `source` 只允许 `screen/back/front`（或 `0/1/2`）。非法返回 **400** `bad_param`。
- **JSON 解析失败**（格式错误、类型不对）返回 **400** `invalid_json`。
- **`/fleet` 远程写默认关闭**：`PUT/POST /api/v1/fleet` 只接受本机回环来源（`adb forward tcp:8866 tcp:8866` 后访问 `127.0.0.1:8866`），
  从局域网 IP 直接写返回 **403** `fleet_write_restricted`；`GET /api/v1/fleet` 不受限。

---

## 一、快速上手

查看状态：

```
curl http://<手机IP>:8866/api/v1/status
```

远程开播（用当前保存的目标）：

```
curl -X POST http://<手机IP>:8866/api/v1/start
```

远程停播：

```
curl -X POST http://<手机IP>:8866/api/v1/stop
```

临时改参数开播（不落盘）：

```
curl -X POST http://<手机IP>:8866/api/v1/start -H 'Content-Type: application/json' \
  -d '{"res":1080,"fps":30,"bitrate":4500,"audio":"internal","orient":"portrait"}'
```

---

## 二、前置条件（重要）

- **录屏授权必须人工点一次。** Android 的录屏授权框任何 App 都无法绕过，远程接口也一样。
- 能不能复用授权，取决于系统版本（本 App 自动识别）：
  - **Android 13 及以下**：授权一次后，进程存活期间可在进程内复用——远程 `start/stop` 反复调用都不再弹框。
  - **Android 14 / 15**：系统不允许复用授权结果，**每次**开始推流都要在系统弹窗里点「立即开始」，授权 token 用完即弃。
- 因此 Android 14+ 上屏幕源**无法完全远程启动**：`POST /api/v1/start` 返回 **HTTP 409**，错误码 `need_projection_consent`，请在手机上点一次「开始推流」完成授权。Android 13 及以下在手机上授权过一次后，远程 `start` 可直接生效。
- 无论哪个版本，授权 token 都绑定进程：**手机重启或 App 被系统杀掉后必须重新授权一次**，所以「屏幕源开机自启」不可能完全自动。
- **摄像头源（source=back/front）不需要录屏授权**，不弹这个框；但仍只能前台操作——预览与编码共用同一路相机，远程 start 返回 **HTTP 409**，错误码 `need_foreground`。

---

## 三、接口列表

- `GET /api/v1/status` 当前状态
- `POST /api/v1/start` 开始推流
- `POST /api/v1/stop` 停止推流
- `GET /api/v1/config` 读取当前目标
- `PUT /api/v1/config` 修改当前目标（落盘）
- `GET /api/v1/targets` 目标列表
- `POST /api/v1/targets` 新增/更新目标
- `DELETE /api/v1/targets?id=xxx` 删除目标
- `GET /api/v1/version` 版本信息
- `POST /api/v1/fleet/sync` 立即异步触发一次集群上报并拉取/应用最新配置（v4.5 起，局域网可调）
- `GET /doc` 本文档（HTML）
- `GET /openapi.json` OpenAPI 3.0 描述

---

## 四、GET /api/v1/status

查询推流状态，建议 1~2 秒轮询一次。

```
curl http://<手机IP>:8866/api/v1/status
```

返回示例：

```json
{
  "ok": true,
  "state": "推流中",
  "running": true,
  "url": "rtmp://192.168.0.213:1935/cam",
  "size": "1080x2400@30",
  "bitrateKbps": 4500,
  "uptimeSec": 128,
  "retry": 0,
  "lastError": "",
  "audio": "内部声音(已启动)",
  "source": "screen",
  "serial": "s8dakvqkz9t8voso",
  "model": "Redmi K40 Gaming",
  "consentCached": false,
  "consentReusable": false,
  "serviceAlive": true,
  "version": "4.5",
  "versionCode": 21,
  "port": 8866
}
```

字段说明：

- `state` 文本状态：`空闲` / `待命` / `准备中` / `连接中` / `推流中` / `已断开` / `已停止` / `启动异常` / `连接失败`
- `running` 是否真的在推流（RTMP 已连上）
- `size` 实际编码尺寸与帧率
- `uptimeSec` 本次推流持续秒数
- `lastError` 最近一次错误文本
- `source` 视频源：`screen` / `back` / `front`
- `serial` 设备序列号（与 adb devices 显示的一致，每台设备不同）
- `model` 设备型号
- `consentCached` 当前进程是否持有可用录屏授权：Android 13 及以下授权后为 `true`（可远程复用），Android 14+ 恒为 `false`（用完即弃，字段保留兼容）
- `consentReusable` 本机系统是否允许复用录屏授权：Android 13 及以下 `true`，Android 14+ `false`
- `serviceAlive` 推流服务是否存活

---

## 五、POST /api/v1/start

开始推流。请求体可为空（用当前目标），也可带覆盖参数。

请求体字段（都可选）：

- `target` 目标 id，指定用哪个保存的目标
- `url` 推流地址，如 `rtmp://192.168.0.213:1935/cam`
- `res` 分辨率**短边**像素：`720` / `1080` / `1440`（长边按屏幕比例推算；非法返回 400 `bad_param`）
- `fps` 帧率 `1..60`，默认 30
- `bitrate` 码率 kbps `100..40000`，默认沿用当前目标的配置（出厂默认 8000）
- `audio` 音频源：`internal`（内部声音）/ `mic`（麦克风）/ `none`
- `orient` 方向：`portrait`（竖屏）/ `landscape`（横屏）/ `follow`（跟随屏幕旋转）
- `save` 是否把这次参数写进当前目标，`true` / `false`，默认 `false`

成功：

```json
{"ok": true, "accepted": true, "state": "已受理，正在起流", "target": {"id": "t1", "url": "rtmp://192.168.0.213:1935/cam"}}
```

失败（未授权录屏）：

```json
{"ok": false, "error": "need_projection_consent", "message": "屏幕源需要在手机上确认一次系统录屏授权：请打开 App 点一次「开始推流」", "requiresUserConsent": true, "consentReusable": false}
```

---

## 六、POST /api/v1/stop

停止推流，无需请求体。

```json
{"ok": true, "accepted": true, "state": "已受理，正在停止"}
```

---

## 七、GET / PUT /api/v1/config

`GET` 读取当前目标；`PUT` 修改并保存（只改你给的字段）。

字段校验同 `/start`（`res` 短边 720/1080/1440、`fps` 1..60、`bitrate` 100..40000、`orient`/`audio`/`source` 白名单）；
`autoStart=true` 会自动把其它目标的 `autoStart` 关掉（全局唯一）。

```
curl http://<手机IP>:8866/api/v1/config

curl -X PUT http://<手机IP>:8866/api/v1/config -H 'Content-Type: application/json' \
  -d '{"url":"rtmp://192.168.0.213:1935/cam","fps":25,"audio":"mic"}'
```

返回：

```json
{"ok": true, "current": {"id": "t1", "name": "PC1080", "url": "rtmp://192.168.0.213:1935/cam", "res": 1080, "fps": 30, "bitrate": 8000, "orient": 0, "audio": 0}}
```

---

## 八、/api/v1/targets

列出所有目标（返回 `currentId` + `items` 数组）：

```
curl http://<手机IP>:8866/api/v1/targets
```

```json
{"ok": true, "currentId": "t1", "items": [
  {"id": "t1", "name": "PC1080", "url": "rtmp://192.168.0.213:1935/cam",
   "orient": 2, "res": 1080, "fps": 30, "bitrate": 8000, "audio": 0, "autoStart": false}
]}
```

`orient`：0 竖屏 / 1 横屏 / 2 跟随屏幕；`audio`：0 内部 / 1 麦克风 / 2 静音。

`autoStart` 全局唯一：任意目标（`POST /targets`、`PUT /config`、App 内编辑）设为 `true` 时，其它目标的 `autoStart` 自动变 `false`。

新增或更新（带 `id` 即更新，未给的字段沿用原值）：

```
curl -X POST http://<手机IP>:8866/api/v1/targets -H 'Content-Type: application/json' \
  -d '{"id":"t2","name":"副机","url":"rtmp://192.168.0.213:1935/cam2","res":720,"fps":30,"bitrate":2500,"audio":"internal","orient":"landscape"}'
```

删除：

```
curl -X DELETE 'http://<手机IP>:8866/api/v1/targets?id=t2'
```

---

## 九、GET /api/v1/version

只接受 `GET`，其它方法返回 **405** `method_not_allowed`。

```json
{"ok": true, "app": "屏幕推流器", "package": "com.dsh.screenpush", "version": "4.5", "versionCode": 21, "apiVersion": "1", "port": 8866, "auth": "none"}
```

---

## 十、集群上报 /api/v1/fleet

`GET` 查看集群上报状态（`state / lastReportMs / lastError / deviceId / url / reportSec / region / hasToken / config / lastMetrics` 等）。

`PUT`（或 `POST`）配置集群地址 / 注册密钥 / 区域 / 上报间隔；`{"resetToken":true}` 会清空令牌并在下一轮重新注册。
**默认只允许本机回环来源**（防局域网他人改地址/密钥把设备指到别处）：

```
adb forward tcp:8866 tcp:8866
curl -X PUT http://127.0.0.1:8866/api/v1/fleet -H 'Content-Type: application/json' \
  -d '{"url":"https://models.jianghugs.shop","key":"sk-reg-...","region":"sh","reportSec":600}'
```

从局域网 IP 直接 `PUT/POST /api/v1/fleet` 返回 **403** `fleet_write_restricted`。

上报器行为：`401`（令牌失效）**不会**自动清令牌重注册（避免服务端把已批准设备降级为 pending），
状态变为「令牌失效，需重新授权」并退避 1 小时；只有显式 `resetToken` 才清空令牌重新注册。`403` = 已注册但未获 Web 批准，保留令牌等批准（每分钟重试）。

### POST /api/v1/fleet/sync（v4.5 起，局域网可调用）

供 fleet-web 服务端在下发模板 / 配置提交后**主动推送触发**：手机收到请求后立即在后台异步执行一次
「`POST /api/v1/report` 上报 + 应用响应里的 `config`」（与正常心跳同一套热生效逻辑，不是只发空心跳）。

- **来源限制**：与 `PUT /api/v1/config` 等局域网控制端点一致，**局域网内任何 IP 都可调用**，
  **不受** `/api/v1/fleet` 写操作的 `127.0.0.1` 回环限制；只读/触发同步，不能改集群地址或密钥。
- **Origin / CSRF 规则**：沿用全局规则——带 `Origin` 头，或带非 `none` 的 `Sec-Fetch-Site` 头返回 **403** `cross_site_blocked`。
  Python `urllib` / `requests` / curl 默认不带 `Origin`，正常放行。
- **Content-Type / body**：body 为空（`Content-Length: 0`）或 `{}` 都接受；只要带非空 body，就必须带
  `Content-Type: application/json`（不区分大小写，可带 `; charset=utf-8`），否则 **415** `unsupported_media_type`。
- **异步非阻塞**：HTTP 请求线程只把任务投递到 `FleetReporter` 单线程执行器，**不等待上报网络往返**，立即返回 HTTP 200。
- **并发合并**：已有同步任务在排队或执行中时，后续请求直接合并复用，不重复拉取。
- **版本兼容**：仅 **v4.5（versionCode 21）及以上**支持；旧版 APK 无此路由返回 **404** `not_found`，调用方应忽略并回退到正常心跳。

```bash
curl -X POST http://<手机IP>:8866/api/v1/fleet/sync \
  -H 'Content-Type: application/json' -d '{}'
```

Python `urllib`（fleet-web 服务端调用方式，body `{}` 或空 bytes 均可）：

```python
import urllib.request
req = urllib.request.Request(
    "http://<手机IP>:8866/api/v1/fleet/sync",
    data=b"{}",  # 也可 data=b""（空 body）
    headers={"Content-Type": "application/json"},
    method="POST",
)
with urllib.request.urlopen(req, timeout=1.2) as resp:
    print(resp.status, resp.read().decode("utf-8"))
```

新投递任务时（HTTP 200）：

```json
{"code": 0, "ok": true, "queued": true}
```

已有同步任务在排队/执行中、本次合并复用时（HTTP 200）：

```json
{"code": 0, "ok": true, "already_running": true}
```

投递异常时（HTTP 500）：

```json
{"code": 500, "ok": false, "msg": "异常类名: 原因"}
```

其它错误码：非 POST 方法返回 **405** `method_not_allowed`；Origin/Sec-Fetch-Site 拦截返回 **403**；
带 body 但 Content-Type 非 JSON 返回 **415**；请求体超 64KB 返回 **413**；旧版 APK 返回 **404**。

---

## 十一、错误码

- `need_projection_consent` (409) 屏幕源需要人工确认录屏授权（Android 14+ 每次起流都要确认；Android 13 及以下仅需首次确认），去手机点一次「开始推流」
- `need_foreground` (409) 摄像头源需在手机上进入 App 操作
- `no_url` (400) 没有推流地址
- `target_not_found` (400) 指定的 target id 不存在
- `empty_body` (400) 需要请求体但为空
- `bad_param` (400) 参数不合法（res/fps/bitrate/orient/audio/source，见上）
- `invalid_json` (400) 请求体 JSON 解析失败或字段类型不对
- `cross_site_blocked` (403) 浏览器跨站 / 本地页面请求（带 Origin 或非顶层导航的 Sec-Fetch-Site）
- `fleet_write_restricted` (403) `/fleet` 远程写默认关闭，仅限本机回环（adb forward）
- `method_not_allowed` (405) 方法不对
- `payload_too_large` (413) 请求体超过 65536 字节
- `unsupported_media_type` (415) POST/PUT 带请求体时 Content-Type 不是 application/json
- `not_found` (404) 路径不存在
- `server_error` (500) 服务内部异常

---

## 十二、排查

- 连不上：确认手机和电脑同一 Wi-Fi；确认 App 在运行（下拉通知里有「屏幕推流」常驻通知）。
- `consentCached=false`：打开 App 点一次「开始推流」，弹框点「立即开始」。Android 13 及以下做完这一次，后续远程 `start` 就不必再弹框；Android 14+ 每次都要点。
- 起流后没画面：看 `status.size` 是否出现尺寸；`lastError` 是否非空。
