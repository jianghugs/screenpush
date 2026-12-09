# 屏幕推流器 · 内置接口文档

App 内置 HTTP 接口：**无鉴权**，同一局域网直接调用，可远程启动/停止推流、改配置、查状态。
接口随 App 进程存活；App 未运行时接口不可用。

- 版本：API v1
- 监听：`0.0.0.0:8866`
- 基础地址：`http://<手机IP>:8866`
- 鉴权：无（不需要任何 header / token）
- 返回：JSON，UTF-8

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
  "version": "3.2",
  "versionCode": 8,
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
- `res` 分辨率长边：`720` 或 `1080`
- `fps` 帧率，默认 30
- `bitrate` 码率 kbps，默认 4500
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

```
curl http://<手机IP>:8866/api/v1/config

curl -X PUT http://<手机IP>:8866/api/v1/config -H 'Content-Type: application/json' \
  -d '{"url":"rtmp://192.168.0.213:1935/cam","fps":25,"audio":"mic"}'
```

返回：

```json
{"ok": true, "current": {"id": "t1", "name": "PC1080", "url": "rtmp://192.168.0.213:1935/cam", "res": 1080, "fps": 30, "bitrate": 4500, "orient": 0, "audio": 0}}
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
   "orient": 2, "res": 1080, "fps": 30, "bitrate": 4500, "audio": 0}
]}
```

`orient`：0 竖屏 / 1 横屏 / 2 跟随屏幕；`audio`：0 内部 / 1 麦克风 / 2 静音。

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

```json
{"ok": true, "app": "屏幕推流器", "package": "com.dsh.screenpush", "version": "3.1", "versionCode": 7, "apiVersion": "1", "port": 8866, "auth": "none"}
```

---

## 十、错误码

- `need_projection_consent` (409) 屏幕源需要人工确认录屏授权（Android 14+ 每次起流都要确认；Android 13 及以下仅需首次确认），去手机点一次「开始推流」
- `no_url` (400) 没有推流地址
- `target_not_found` (400) 指定的 target id 不存在
- `empty_body` (400) 需要请求体但为空
- `method_not_allowed` (405) 方法不对
- `not_found` (404) 路径不存在
- `server_error` (500) 服务内部异常

---

## 十一、排查

- 连不上：确认手机和电脑同一 Wi-Fi；确认 App 在运行（下拉通知里有「屏幕推流」常驻通知）。
- `consentCached=false`：打开 App 点一次「开始推流」，弹框点「立即开始」。Android 13 及以下做完这一次，后续远程 `start` 就不必再弹框；Android 14+ 每次都要点。
- 起流后没画面：看 `status.size` 是否出现尺寸；`lastError` 是否非空。
