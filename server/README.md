# server — 手机集群看板服务端

配套 APK：`com.dsh.screenpush`（本仓库根目录）。服务端负责：Web 登录看板、设备注册/心跳上报、
按 全局默认 → 分组模板 → 单设备覆盖 三级下发推流配置、操作日志。

纯 Python 标准库实现，无第三方依赖（`http.server` + `sqlite3` + `hashlib.scrypt`），单文件 `app.py`。

## 目录结构

```
server/
  app.py               # 全部服务端逻辑（路由/鉴权/数据库/页面渲染）
  Dockerfile           # python:3.12-slim，非 root uid 10001，HEALTHCHECK /healthz
  docker-compose.yml   # 8093:8093，数据卷 ./data（线上为 /opt/fleet/data）
  templates/           # 登录/看板/设备/下发/分组/模板/用户/日志 页面 + app.css
```

## 部署

```bash
# 1. 把本目录拷到目标机器
mkdir -p /opt/fleet && cp -r server/* /opt/fleet/ && cd /opt/fleet

# 2. 起服务（首次会自动建库并生成管理员）
docker compose up -d --build

# 3. 取初始管理员密码
cat /opt/fleet/data/bootstrap-admin.txt
```

首次启动会创建管理员 `admin`（用户名可用 `ADMIN_USER` 改），密码取 `ADMIN_PASSWORD`，未设置则随机生成并写入
`data/bootstrap-admin.txt`（权限 0600）。该账号带 `must_change=1`，首次登录会被强制跳到 `/me` 改密码。

### 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `DATA_DIR` | `/data` | SQLite 库与 bootstrap 密码文件所在目录（容器内） |
| `PORT` | `8093` | 监听端口 |
| `ADMIN_USER` | `admin` | 初始管理员用户名 |
| `ADMIN_PASSWORD` | 随机 14 位 | 初始管理员密码；不设则随机并写文件 |

数据全部落在 `DATA_DIR` 下的 `fleet.db`，备份只需备份该目录。

## 公网入口

线上挂在 `https://models.jianghugs.shop`：Cloudflare → 192.168.0.59 的 cloudflared + cf-tunnel-panel
→ 回源 `http://192.168.0.60:8093`。**服务沿用 8093 端口，就不需要改隧道面板配置。**

## 账号与角色

| 角色 | 权限 |
| --- | --- |
| `admin` 管理员 | 查看 / 下发 / 批准 / 用户管理 / 操作日志 / 令牌管理 |
| `operator` 运维 | 查看 / 下发 / 批准 / 操作日志 |
| `viewer` 只读 | 查看 |

- 密码 `scrypt`(n=32768,r=8,p=1) 加盐存储；会话 Cookie `__Host-fleet`（Secure + HttpOnly + SameSite=Lax），
  服务端只存 sid 的 sha256，默认 12 小时、勾「保持登录」7 天。
- 每会话 CSRF token，所有 POST 表单校验；连续 5 次失败（按 IP 或用户名）锁定 15 分钟。
- 安全头：CSP(`script-src 'none'`)、HSTS、X-Frame-Options DENY、nosniff、Referrer-Policy、noindex。
- 所有写操作进 `audit` 表（操作人 / 动作 / 对象 / 明细 / 结果 / IP），页面不可编辑不可删除。

## 页面路由

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/login` `/healthz` | 登录页、健康检查 |
| GET | `/` `/?g=<gid>` | 负载总览（按分组过滤） |
| GET | `/devices` | 待认证 + 已认证设备，手填名称/序列号与分组 |
| GET | `/dispatch` | 全局默认下发 + 按模板一键下发 |
| GET | `/groups` `/templates` | 分组管理、配置模板管理 |
| GET | `/audit` `/users` `/me` | 操作日志、用户管理、改密 |
| GET | `/push.apk?k=<下载码>` | 客户端 APK 下载（下载码在设备页显示） |
| POST | `/login` `/logout` | 登录 / 退出 |
| POST | `/devices/approve` `/devices/batch-approve` `/devices/reject` `/devices/revoke` `/devices/group` | 设备批准、批量批准归组、拒绝、吊销令牌、改分组与名称 |
| POST | `/dispatch` `/dispatch/apply` | 保存全局默认；按模板下发到某分组或全部设备 |
| POST | `/groups/save` `/groups/apply` `/groups/delete` | 分组增改、设分组默认模板、删除 |
| POST | `/templates/save` `/templates/delete` | 模板增改删 |
| POST | `/users/create` `/users/role` `/users/resetpw` `/users/toggle` `/me/password` | 用户管理 |
| POST | `/register-key` | 轮换设备注册密钥 |

## 设备 API

三步走：注册 → Web 批准 → 周期性上报（上报响应里带回当前生效配置）。

```bash
# 1) 注册（注册密钥在 Web「设备」页显示，可轮换）；返回 token
curl -s -X POST https://models.jianghugs.shop/api/v1/register \
  -H 'Content-Type: application/json' \
  -H 'X-Register-Key: sk-reg-xxxxxxxxxxxxxxxx' \
  -d '{"device_id":"<设备ID>","model":"Xiaomi M2104K10AC","android":"Android 12 (SDK 31)"}'

# 2) 在 Web「设备」页批准（可填名称/序列号、选分组）

# 3) 上报（建议 10 分钟一次）；未批准返回 403 pending_approval，令牌错返回 401
curl -s -X POST https://models.jianghugs.shop/api/v1/report \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer <token>' \
  -d '{"cpu":64,"mem":59,"disk":25,"temp":33,"battery":62,"rx":13905,"tx":8586,"uptime_s":88040,"state":"idle","bitrate_kbps":0}'

# 也可单独拉配置
curl -s https://models.jianghugs.shop/api/v1/config -H 'Authorization: Bearer <token>'
```

上报响应示例：

```json
{"code":0,"ts":1796600000,"config":{"rtmp":"rtmp://192.168.0.213:1935/{device_id}","width":1080,"height":2400,"fps":25,"bitrate_kbps":3500,"codec":"h264","gop":2,"auto_start":true,"reconnect":true,"screen_off":true,"report_sec":600,"cpu_limit":70,"temp_limit":45,"battery_stop":20}}
```

## 配置优先级

```
settings.device_base（全局默认，/dispatch 保存）
  └─ groups.template_id（分组的默认模板，/groups/apply 或 /dispatch/apply 选分组时设置）
      └─ device_cfg（单设备覆盖，/dispatch/apply 选「全部已批准设备」时逐台写入）
```

## 数据库主要表

| 表 | 用途 |
| --- | --- |
| `users` `sessions` `attempts` | 账号、会话、登录失败计数 |
| `audit` | 操作日志（不可变） |
| `devices` | 设备：device_id 主键、name 显示名、group_id、approved、token_hash、负载字段、cfg_version |
| `groups` `templates` | 分组（含默认模板）、配置模板 |
| `settings` | 注册密钥 `register_key`、下载码 `dl_key`、全局默认 `device_base` |
| `device_cfg` | 单设备覆盖配置 |

## 备注

- `device_id` 由 APK 用 `ANDROID_ID` 派生（非 root 普通应用在 Android 10+ 拿不到 `ro.serialno`），
  所以 Web 上的「名称/序列号」是手填的显示名，不影响主键与令牌。
- APK 每次上报比对返回的 `config`，有变化即写回本地偏好并热重启推流。