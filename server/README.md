# server — 手机集群看板服务端

配套 APK：`com.dsh.screenpush`（本仓库根目录）。服务端负责：Web 登录看板、设备注册/心跳上报、
按 全局默认 → 分组模板 → 单设备覆盖 三级下发推流配置、操作日志。

服务端主体为纯 Python 标准库实现（`http.server` + `hashlib.scrypt`），单文件 `app.py`。
数据库默认使用 **MySQL/MariaDB**（PyMySQL 驱动，需 `pip install pymysql`，Dockerfile 已安装）；
仍保留 SQLite 后端作为旧库回滚/兼容路径（`FLEET_DB_BACKEND=sqlite`）。

## 目录结构

```
server/
  app.py               # 全部服务端逻辑（路由/鉴权/数据库/页面渲染）
  vendor/segno/        # 内置的纯 Python QR 生成库 segno 1.6.6（BSD-3-Clause，见 vendor/segno/LICENSE）
  Dockerfile           # python:3.12-slim，非 root uid 10001，HEALTHCHECK /healthz
  docker-compose.yml   # 8093:8093，数据卷 ./data（线上为 /opt/fleet/data）
  .dockerignore        # 构建上下文（server/）排除 *.bak-* / __pycache__ / .agent_staging / data
  templates/           # 页面模板 + app.css：login / dashboard / devices / device_detail / dispatch /
                       #   groups / templates / config_history（/config-history）/ audit / users / me / mcp / mobile（/m）/ dl（/dl）/
                       #   confirm.html（破坏性操作的服务端确认页）、deny.html（403 无权限页）
```

## 部署

```bash
# 1. 把本目录拷到目标机器
mkdir -p /opt/fleet && cp -a server/. /opt/fleet/ && cd /opt/fleet

# 2. 起服务（首次会自动建库并生成管理员）
docker compose up -d --build

# 3. 取初始管理员密码
cat /opt/fleet/data/bootstrap-admin.txt
```

首次启动会创建管理员 `admin`（用户名可用 `ADMIN_USER` 改），密码取 `ADMIN_PASSWORD`，未设置则随机生成并写入
`data/bootstrap-admin.txt`（权限 0600）。该账号带 `must_change=1`，首次登录会被强制跳到 `/me` 改密码；改密成功后该文件会自动删除。

### 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `DATA_DIR` | `/data` | bootstrap 密码文件、MCP 令牌、APK、配置备份等文件目录（容器内；MySQL 后端下不再存放数据库本体） |
| `FLEET_DB_BACKEND` | `mysql` | 数据库后端：`mysql`（默认，MySQL/MariaDB）或 `sqlite`（旧 SQLite 文件，回滚用） |
| `FLEET_MYSQL_HOST` | `192.168.0.79` | MySQL/MariaDB 主机 |
| `FLEET_MYSQL_PORT` | `3306` | MySQL 端口 |
| `FLEET_MYSQL_DB` | `screenpush` | 数据库名 |
| `FLEET_MYSQL_USER` | `safone` | 数据库账号（生产建议专用的 `screenpush` 账号，仅授 `screenpush.*` 权限） |
| `FLEET_MYSQL_PASSWORD` | 空 | 数据库密码（生产用 `/opt/fleet/.env` 注入，切勿入库） |
| `FLEET_MYSQL_CHARSET` | `utf8mb4` | 连接字符集 |
| `PORT` | `8093` | 监听端口 |
| `ADMIN_USER` | `admin` | 初始管理员用户名 |
| `ADMIN_PASSWORD` | 随机 14 位 | 初始管理员密码；不设则随机并写文件 |
| `TRUSTED_PROXIES` | 空（仅回环） | 逗号分隔的代理 IP/CIDR；只有来自这些地址的请求才采信 `CF-Connecting-IP` / `X-Forwarded-For`。当前 compose 配 `192.168.0.59,127.0.0.1,::1` |

MySQL 后端下数据落在 `FLEET_MYSQL_DB` 指定的库里（生产 `screenpush`）；配置备份用应用自身的逻辑导出，写到 `DATA_DIR/backups/fleet-<时间>-<微秒/PID/随机>.sql`，保留最近 7 份，自动每日备份。
`FLEET_DB_BACKEND=sqlite` 回滚模式下数据落在 `DATA_DIR` 下的 `fleet.db`；

### 从 SQLite 迁移到 MySQL（一次性）

```bash
# 1) 准备快照（原 SQLite）
docker exec fleet-web python3 -c "import sqlite3; s=sqlite3.connect('/data/fleet.db'); d=sqlite3.connect('/tmp/snap.db'); s.backup(d)"
docker cp fleet-web:/tmp/snap.db ./fleet_snapshot.db

# 2) 在目标 MariaDB 建库/建账号（示例）
#   CREATE DATABASE screenpush DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci;
#   CREATE USER 'screenpush'@'%' IDENTIFIED BY '***';
#   GRANT SELECT,INSERT,UPDATE,DELETE,CREATE,ALTER,INDEX,DROP,CREATE TEMPORARY TABLES,LOCK TABLES ON screenpush.* TO 'screenpush'@'%';

# 3) 用迁移脚本导入（复制表、保留 id、重置 AUTO_INCREMENT、比对行数与哈希）
python tools/migrate_sqlite_to_mysql.py --sqlite fleet_snapshot.db --host 192.168.0.79 --db screenpush --user screenpush --password '***'

# 4) 切换 compose 环境变量（FLEET_DB_BACKEND=mysql 等），重建启动；保留旧 fleet.db 做回滚
```

回滚：把 compose 的 `FLEET_DB_BACKEND` 改回 `sqlite` 并重新 `up -d --build`，读回旧 `fleet.db`（切换期间写入 MySQL 的增量不会回到 SQLite）。

### MySQL 适配说明（相对 SQLite 版的差异）

- 方言翻译层在 `app.py` 的 `_translate_sql`：`?`→`%s`（跳过字符串字面量）、`BEGIN IMMEDIATE/DEFERRED`→`START TRANSACTION`、`INSERT OR IGNORE`→`INSERT IGNORE`、`ON CONFLICT ... DO UPDATE`→`ON DUPLICATE KEY UPDATE ... VALUES(col)`、`MAX(a,b)/MIN(a,b)`→`GREATEST/LEAST`、`ESCAPE '\'`→`ESCAPE '\\'`、`INDEXED BY/NOT INDEXED` 去掉、`date(ts,'unixepoch','localtime')`→`DATE_FORMAT(FROM_UNIXTIME(ts),'%Y-%m-%d')`、`PRAGMA` 忽略。
- `rowcount` 语义：连接启用 `CLIENT.FOUND_ROWS`，UPDATE 的 rowcount = 匹配行数（与 SQLite 一致）。
- 原 SQLite 触发器 `trg_devices_cfg_changed` / `trg_devices_cfg_ack_v2` 在 MariaDB 10.11 上无法对同表逐行 UPDATE（错误 1442），由 `_Conn._bump_after` 在应用层等价实现：UPDATE devices 改 `cfg_version` 时同步刷新 `cfg_changed_at`、清零过期 `cfg_acked_at`。
- 回执分支 `_heartbeat_tx` 参数偏移修正：MySQL 严格类型下必须与字段严格对齐（原 SQLite 动态类型掩盖了少一个 model 参数的错位）。
- TEXT 列：`devices.note TEXT NOT NULL DEFAULT ''`；其余 TEXT NOT NULL 列（pass_hash/csrf/json）总被显式写入；主键/索引列改为 VARCHAR(64/128)；`audit.target/actor` 索引前缀 191。
- 事务：`BEGIN IMMEDIATE` 改为 InnoDB 事务；原「锁内重读」校验仍保留为事务内读，但 MySQL 默认 REPEATABLE-READ 下不是 `FOR UPDATE` 当前读，极端并发与前行为不完全等价（顺序锁由唯一约束/条件 UPDATE 兜底）。

## 公网入口

线上挂在 `https://models.jianghugs.shop`：Cloudflare → 192.168.0.59 的 cloudflared + cf-tunnel-panel
→ 回源 `http://192.168.0.60:8093`。**服务沿用 8093 端口，就不需要改隧道面板配置。**

## 账号与角色

| 角色 | 权限 |
| --- | --- |
| `admin` 管理员 | `view` 查看 / `dispatch` 下发 / `approve` 批准与看板告警确认、静默 / `users` 用户与会话管理 / `token` 令牌管理、Webhook 设置、APK 版本管理 |
| `operator` 运维 | `view` / `dispatch` / `approve`（含看板「确认 / 静默 1h / 静默 24h」）/ `mcp`（只读接口）；没有 `users` / `token` |
| `viewer` 只读 | `view` / `mcp`；不能确认或静默告警、不能编辑 Webhook，`/m` 告警只读；修改接口返回 403 |

- 密码 `scrypt`(n=32768,r=8,p=1) 加盐存储；会话 Cookie：HTTPS 下用 `__Host-fleet`（Secure + HttpOnly + SameSite=Lax），
  明文 HTTP（局域网直连）下浏览器会拒收 `__Host-` 前缀，自动回退为普通 Cookie `fleet`（HttpOnly + SameSite=Lax，无 Secure）；
  服务端只存 sid 的 sha256，默认 12 小时、勾「保持登录」7 天。
- 每会话 CSRF token，所有 POST 表单校验；同一 IP + 同一账号 15 分钟内连续失败 5 次锁定 15 分钟。
- 安全头：CSP `script-src 'self'`（页面无内联脚本；唯一外部脚本 `/static/app.js`，见 `app.py` 的 `_CSP_SCRIPT_SRC`）、HSTS、X-Frame-Options DENY、nosniff、Referrer-Policy、noindex。
- 全局脚本 `/static/app.js`（`templates/app.js`，编辑类页面以 `<script src="/static/app.js" defer>` 引入）：①「未保存保护」——POST 表单有改动就标记 dirty，底部出现「● 有 N 处未保存的修改」条（保存 / 丢弃），刷新或离开页面前浏览器 `beforeunload` 确认，`Ctrl/Cmd+S` 提交当前表单；②「设备行内编辑自动保存」——`/devices/group` 表单（设备页每行 + 设备详情「编辑设备信息」）输入停顿 0.9s / 失焦 / 换下拉即保存（设备行 `fetch` 原地保存并 toast「已保存 ✓」，详情页整页回显；失败保留输入并提示原因）；③「草稿」——未提交的文本写 `localStorage`（`fleet:draft:` 前缀，保留 7 天），刷新/误关后再打开会提示 恢复 / 丢弃；④「设备页筛选 AJAX」——`?frag=1` 只换结果区（下拉选中立即筛、搜索框 300ms 防抖、筛选按钮/分页/chips/表头排序都不整页刷新）。
- 所有写操作进 `audit` 表（操作人 / 动作 / 对象 / 明细 / 结果 / IP），页面不可编辑不可删除。

## 页面路由

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/login` `/healthz` | 登录页、健康检查 |
| GET | `/` `/?g=<gid>` | 负载总览（按分组过滤）；`?auto=30|60|120` 自动刷新；含按每台设备生效阈值计算的告警与「近 24h 集群趋势」。需关注默认前 10 条；`?watch=all` 展示 `_alert_scan` 全部告警（包含离线，最多 500 条），余量链接保留当前分组与自动刷新参数。告警操作按钮仅 `approve` 角色可见（POST `/alerts/ack`：`viewer` 403）；Webhook 设置地址与表单仅 `token` 权限可见。（2026-12-21 起「06 / Devices 设备负载」设备表 + 「06 / Template 分组默认模板」均已移除，看板到 05 / Alerts 结束，不再接受 `?q= ?st= ?alert= ?sort= ?page=`；05 改为告警卡片：汇总条 + 严重色条/图标 + 指标迷你条 + Webhook 设置收进 details） | 看板 v2 动效：卡片错峰入场、状态环 / 数字 / 趋势线动画（`templates/app.js` 的 `initDashboardFx`），全部遵守 `prefers-reduced-motion`；`/audit` 的 `result IS ?` 已正确翻译为 `<=> %s`（修 MySQL 下 500）。
| GET | `/devices` | 待认证 + 已认证设备，手填 ADB 序列号 / 位置（`pos`，数字序号）/ 备注与分组；`sort=pos` 按位置数字排序（未填（0）排最后）；已认证行操作列：保存（具备 `approve` 权限）；吊销 / 删除（仅具备 `token` 权限，POST `/devices/delete` 先出确认页）；机型下显示 APK 版本 / 重连；`?fver=old|latest` 筛 APK（以当前 APK 版本为准）；`?fcfg=pending` 筛配置待生效，计数跟随当前 `q`/`fgroup`/`fver`，复用 `_devices_where(..., include_state=False)` 口径；`?auto=30|60|120` 自动刷新（保留筛选/排序）。筛选支持 AJAX：`?frag=1` 只返回结果区片段 JSON（`html` / `opts` 各下拉选项 / `q`·`sort`·`dir`，见 `templates/devices_results.html`），前端用 `history.replaceState` 更新地址；无 JS 时整页 GET 仍然可用。底部「安装包下载」卡含当前版本信息、版本列表、上传新版本表单（仅 `token`）、`/m` 与下载链接二维码；另有一张「APK 版本分布」小表（已认证设备按 `app_ver` 分组计数/占比/旧版合计，可点进 `/devices?fver=old`） |
| GET | `/m` | 移动快捷页（登录 + `view` 即可；未登录跳 `/login`）：待认证设备卡片（最多 20，含设备号/机型/ADB 名称/备注 + 批准（可选分组）/拒绝）、需关注告警前 10 条（设备名/原因/数值/状态，链接设备详情）、顶部快捷入口（看板/设备/下发/APK 下载 `/dl`）；移动端 CSS（大按钮 ≥46px/安全区/主题变量）、退出登录触控目标 ≥44px，不依赖 JS |
| GET | `/dl` | 凭下载码进入的 APK 下载页（手机友好；`?k=<下载码>` 校验通过后给出带码的 `/push.apk?k=` 链接；已登录且有 `approve`/`token` 权限直接给链接；错误下载码按 `/push.apk` 同款限速） |
| GET | `/devices.csv` | 按当前筛选导出设备清单 CSV（UTF-8 BOM，最多 5000 行；含 APK 版本/重连/自适应列）。与 `/devices` 共用 `_devices_where`，保留 `q`/`fgroup`/`st`/`fver`/`fcfg`/`alert`/`sort`/`dir`；`alert=hot/temp/low/offline/any` 与页面同一告警语义（`hot`/`temp`/`low`=在线且对应 kind 未确认；`offline`=离线未确认；`any`=全部未确认） |
| GET | `/device?id=<device_id>` | 设备详情：指标、近 24h 趋势、当前生效配置及来源、配置层级、最近事件（需 audit 权限）；可用 JSON 编辑/清除单设备覆盖，也可直接编辑分组/位置/ADB 序列号/备注，具备 `token` 权限时还有「删除设备」按钮；`?auto=30|60|120` 自动刷新 |
| GET | `/dispatch` | 按模板下发：选模板后勾分组（批量）/ 勾单台或多台设备 |
| GET | `/config-history?kind=template&id=<tid>` | 配置历史与字段差异：模板（`kind=template` 必须指定 `id`）或全局默认（`kind=global`），最近 200 条供查看；当前时间取全局 `config_history WHERE kind='global'` 的 `MAX(ts)`，无记录为 `0` 展示「—」。展示/确认/回滚/去重统一归一（`_cfg_norm_dict`：空键、`null`、空串等于缺省键，键序无关；`_cfg_diff` 与 `_cfg_json_clean` 同规范，显示「一致」即回滚判定「无需回滚」）。快照 `name` 记写入当时的模板名：改名/改配置时旧快照保留旧名、新快照记新名。历史插入与裁剪（`config_history_add`，按 `ts DESC, id DESC` 稳定保留最近 `CFG_HISTORY_KEEP`=50 条；裁剪失败与插入同滚动）与模板/全局默认保存、回滚在同一 `BEGIN IMMEDIATE` 事务内提交或回滚。仅 `dispatch` 角色可走回滚表单 |
| GET | `/groups` `/templates` | 分组管理、配置模板管理 |
| GET | `/audit` `/users` `/me` | 操作日志（`?q=` 对操作人/动作/对象/内容/IP 模糊搜索）、用户管理、改密 |
| GET | `/audit.csv` | 按当前筛选（含 `q` 关键词）导出操作日志 CSV（UTF-8 BOM，最多 5000 行） |
| GET | `/theme?t=<主题>&next=<路径>` | 切换界面配色（`THEMES` 共 10 套：墨金 obsidian / 深海蓝 navy / 松石绿 forest / 暮光紫 plum / 玫瑰 rose / 极光 aurora / 石墨 graphite / 霞光 sunset / 晨雾 paper / 海盐 mist；默认 `mist`，Cookie 记住一年）。`_send` 对所有 HTML（含未登录 `/login`）统一注入当前主题变量与配色选择器（登录页为右上角浮动），切深色后登录页同步变化 |
| GET | `/push.apk?k=<下载码>` | 客户端 APK 下载（下载码在设备页显示；登录会话或 `k` 二选一）。返回 `settings.dl_apk_current` 指向的当前版本；支持 Range / ETag / 304；下载成功写审计（动作「下载 APK」，记版本/大小/方式/来源 IP/UA，不记下载码明文） |
| GET | `/mcp` | MCP 接入页（登录后可见）：`/mcp-rpc` 配置片段、工具说明（3 个工具：`list_fleet_devices` / `fill_adb_serials` / `set_device_note`）、典型用法、权限边界；token 权限管理员另有「轮换 MCP 令牌」按钮 |
| GET | `/api/v1/config` | 设备拉取当前生效配置（`Authorization: Bearer <设备令牌>`） |
| GET | `/api/v1/mcp/ping` `/api/v1/mcp/devices` | MCP 辅助只读接口（`Authorization: Bearer <mcp-token>`） |
| POST | `/login` `/logout` | 登录 / 退出 |
| POST | `/devices/approve` `/devices/batch-approve` `/devices/reject` `/devices/revoke` `/devices/delete` `/devices/group` | 设备批准、批量批准（可选统一归入分组；`group_id` 缺省/0 保留各自原分组）、拒绝（删待认证记录）、吊销（清令牌并退回待认证）、删除（永久删设备记录 + 单设备配置 + 历史，仅 `token` 权限；入口是设备页已认证行「删除」与设备详情页「删除设备」，先经确认页）、改分组/ADB 序列号/备注（带 old_name/old_note 旧值守卫，冲突返回「已被他人修改，请刷新」；ADB 序列号 ≤32 字符、备注 ≤120 字符，超长或含控制字符直接报错，不再静默截断） |
| POST | `/devices/bulk-group` | 批量修改已认证设备分组（已选设备一起改，cfg_version+1） |
| POST | `/device/override` | 设备详情保存单设备覆盖 JSON（`dispatch`，字段 `device_id`、`json`）；只接受白名单键和范围内的值，JSON ≤16KB；仅 `approved=1`，事务内二次校验并写审计；保存后 bump `cfg_version` |
| POST | `/devices/bulk-note` | 批量设置/清空已认证设备备注（`approve`）；只写 `note`，不改配置版本、不触发配置待生效；成功后写审计 |
| POST | `/devices/purge-revoked` | 清理已吊销的待认证设备（`approve`，走确认页）；已吊销设备需重新注册后才能批准 |
| POST | `/devices/bulk-delete` | 勾选或全选筛选结果批量删除设备及其单设备覆盖、历史（`token`，走确认页；含待认证的设备记录） |
| POST | `/devices/bulk-clear-cfg` | 批量清除已认证设备的单设备覆盖，回退分组模板 / 全局默认（`dispatch`，走确认页）；事务内重新只处理 `approved=1` 且仍有覆盖的设备，未认证/已吊销/无覆盖写审计跳过，不 bump 版本 |
| POST | `/devices/bulk-revoke` | 批量吊销已认证设备令牌（清 token、approved=0、state=revoked，退回待认证；仅管理员） |
| POST | `/devices/rotate-dlkey` | 更换 APK 下载码（16 位 hex，旧下载链接立即失效） |
| POST | `/devices/apk/upload` | 上传新的 APK 版本（仅 `token` 权限 + CSRF；`multipart/form-data`：`apk` 文件、`version`（如 4.5）、可选 `ver_code`、可选 `notes`）。**该路由单独放开大 body（≤256MB）并走专用流式 multipart 解析**（不整包进内存、不影响其它路由的 256KB 上限）；校验 ZIP 魔数 `PK\x03\x04`；保存为 `DATA/dl/versions/push-v<version>.apk`，写 `versions.json` 元数据（版本/大小/sha256/上传人/时间/ver_code/备注），自动设为当前版本并同步 `push.apk` 兼容入口，写审计（不含下载码） |
| POST | `/devices/apk/switch` | 把版本列表里的某个版本设为当前（仅 `token`，走确认页 + CSRF；`file=push-v<版本>.apk`）；切换后 `/push.apk` 与旧链接立即返回该版本，写审计 |
| POST | `/devices/apk/delete` | 删除一个旧版本（仅 `token`，走确认页 + CSRF）；当前版本不可删（服务端校验）；删除 `versions/<file>` 与 `versions.json` 记录，写审计。原子回滚：先备份 `versions.json` 原字节并把旧 APK 改名为同目录 `.del-*`，新元数据（临时文件 + fsync + 校验后 `os.replace`）发布成功后再清理备份；任一步失败则恢复 APK 与元数据并提示「已回滚，未删除」，不会出现「文件已删但元数据仍在」或同版本因幽灵条目被拒 |
| POST | `/devices/clear-cfg` | 清除某台设备的单设备覆盖（回退到分组模板 / 全局默认）；仅 `approved=1`，事务内二次校验并写审计；未认证/已吊销明确错误、不 bump `cfg_version` |
| POST | `/dispatch/apply` | 按模板下发：`group_ids`（可多个，设为组默认模板）+ `device_ids`（可多个，写单设备覆盖）。同一次同时选分组 G 和显式设备 D（D∈G）时**显式设备优先**：分组清覆盖排除本次显式选中的设备，随后为 D 整体写入本次模板覆盖（不保留 D 旧独有字段）；分组清覆盖与 bump 只针对 `approved=1`，未认证/已吊销的覆盖不动。确认页「将清除」计数/文案与最终一致 |
| POST | `/groups/save` `/groups/apply` `/groups/delete` `/groups/move` | 分组增改、设分组默认模板、删除、上移/下移排序（写 groups.sort） |
| POST | `/templates/save` `/templates/delete` `/templates/default` `/templates/duplicate` | 模板增改删、保存全局默认（device_base）、复制模板 |
| POST | `/users/create` `/users/role` `/users/resetpw` `/users/toggle` `/me/password` | 用户管理 |
| POST | `/sessions/kick` | 踢下线（`users` 权限 + 确认页）：删除 sessions 行，对应 cookie 立即失效；禁止踢当前会话 |
| POST | `/mcp/token/rotate` | 轮换 MCP 令牌（`token` 权限 + 确认页）：新 `token_urlsafe(32)` 覆盖 `DATA/mcp-token`（0600），旧令牌立即 401 |
| POST | `/alerts/webhook` `/alerts/webhook/test` | 设置/测试（`token` 权限，仅公网 http/https 或空=关闭，写审计）。钉钉机器人「加签」：可选 `secret` 字段（存 `settings.alert_webhook_secret`，不回显；`clearsecret=1` 清除），发送到 `*.dingtalk.com` 时自动在 URL 追加 `timestamp`(毫秒) 与 `sign`=urlencode(Base64(HMAC-SHA256(secret, ts+"\n"+secret)))；`_webhook_connect_target` 只在比较主机名时转小写、路径/查询串保留原始大小写（sign 是 base64，大小写敏感）。告警推送**默认关闭**：`settings.alert_webhook_enabled`（看板勾选「启用告警推送」才为 1，缺省 0）；一轮扫描把本轮所有新告警**合并成一条**消息只 POST 一次（钉钉/企微 text；其他地址 `{type:"fleet_alert_digest",count,alerts:[...],message,text,time,time_text}`），逐 key 原子 claim 后按结果整批结算（成功 30 分钟冷却 / 失败 10 分钟）。默认拒绝本机/私网/链路本地/多播/未指定地址以及解析到这些地址的域名；没有本机 relay 放行开关。保存、手测和后台发送使用相同校验；请求直连校验得到的 IP，不跟随重定向/环境代理，失败不回显原地址或令牌 |
| POST | `/alerts/ack` | 需关注告警确认 / 静默（仅 `approve` 角色，`viewer` POST → 403）：`device_id` + `kinds` + `mode=ack|1h|24h`，写 `alert_ack.until` 并审计；到期自动恢复；`/m` 不提供该操作 |
| POST | `/register-key` | 轮换设备注册密钥 |
| POST | `/api/v1/register` `/api/v1/report` | 设备注册（`X-Register-Key`）/ 心跳上报（`Authorization: Bearer <设备令牌>`），见「设备 API」 |
| POST | `/api/v1/mcp/devices/name` `/api/v1/mcp/devices/note` | MCP 写接口（`Authorization: Bearer <mcp-token>`），见「MCP / ADB 序列号接口」 |
| POST | `/mcp-rpc` | Streamable HTTP MCP（JSON-RPC 2.0，无状态；`Authorization: Bearer <mcp-token>`；GET 返回 405）。鉴权不走 CSRF（非浏览器表单接口） |

> 破坏性写操作（删除设备、拒绝、吊销、清理已吊销、轮换下载码/注册密钥、清除单设备覆盖、分组/模板/下发应用、用户角色/状态/重置密码等）统一走服务端确认页 `confirm.html`：POST 未带 `confirm=1` 时只渲染影响说明，带 `confirm=1` 才写库；CSP 禁止 JS，无前端 `confirm()`。

## APK 多版本管理

- 目录：`DATA/dl/versions/push-v<版本>.apk` 存各版本文件；`DATA/dl/versions.json` 存元数据
  （`version / file / size / sha256 / uploaded_by / uploaded_at / notes / ver_code`）；
  `settings.dl_apk_current` 指向当前版本文件名；`DATA/dl/push.apk` 始终是当前版本的**硬链接**
  （跨文件系统 / 硬链接失败时退回拷贝），旧下载链接与旧脚本照常可用；`DATA/dl/push.apk.version`
  同步写成 `<版本> (<versionCode>)` 兼容旧读取方。启动时若发现旧部署只有 `push.apk`（无 `versions.json`），
  会自动把它登记为版本库里的第一个版本（`apk_migrate_legacy`）。
- 当前版本口径：`latest_apk_ver()` / `latest_apk_code()` 读版本库当前版本，回退旧 `.version` 文件；
  设备页 `?fver=old|latest`、设备详情「可升级到 vX」、版本分布都以当前版本判定。
- 上传（仅管理员 `token`）：设备页下载卡里的「上传新版本」表单（`enctype=multipart/form-data`）。
  服务端在 `_do_POST` 里只对 `/devices/apk/upload` 绕过 256KB 上限，走 `_multipart_read_apk`
  流式解析：文件边收边写 `versions/.upload-*.part` 临时文件（同时算 sha256 / 计数），超过 256MB 立即 413；
  收完校验 CSRF、`version` 白名单（`[0-9A-Za-z._-]{1,20}`，去前导 v，拒绝 `..`）、`ver_code`（可选数字）、
  `notes`（≤200）、ZIP 魔数后原子 `os.replace` 到 `push-v<version>.apk`；失败/越权会清理临时文件。
  重复版本号拒绝（需先删除旧版本）。上传成功自动设为当前版本。
- 切换 / 删除：版本列表里每个非当前版本有「设为当前」「删除」按钮（仅 `token` 可见），
  都先走 `confirm.html` 确认页（`_CONFIRM_PATHS` 已登记 `/devices/apk/switch`、`/devices/apk/delete`，
  影响说明在 `_confirm_spec`）；删除当前版本会被服务端拒绝。删除/上传的元数据发布失败都会回滚到原文件与
  原元数据，不报已删除/未保存；成功后才记审计。
- 审计：`上传 APK 版本` / `切换 APK 当前版本` / `删除 APK 旧版本` / `下载 APK`；
  下载审计记版本、文件、大小、方式（login/key）、来源 IP、UA，**不记录下载码明文**。
- 版本分布：设备页「APK 版本分布」卡按已认证设备的 `app_ver` 分组（`未知` 单列），显示台数 / 占比 /
  旧版合计，行链接指向 `/devices?q=<版本>` 或 `/devices?fver=old`。

## 移动快捷页 `/m` 与二维码

- `GET /m`：登录后 `view` 权限即可（未登录 303 → `/login`，强制改密时跳 `/me`）。页面自包含 CSS
  （复用主题变量、`env(safe-area-inset-*)` 安全区、46px+ 大按钮、卡片布局），不依赖任何 JS；
  桌面浏览器也正常显示（最大宽度 860px 居中）。
- 待认证设备卡片最多 20 台：显示设备号 / 机型 / 当前 ADB 名称（`devices.name`）/ 备注；
  「批准」是 `POST /devices/approve` 表单（`csrf` + `device_id` + `back=/m` + `old_name`/`old_note` 旧值守卫 +
  可选 `group_id` 分组下拉，默认保持原分组）；「拒绝」是 `POST /devices/reject`（`back=/m`），
  `reject` 按现有行为走确认页，确认后 303 回 `/m`（`do_devices` 的 back 白名单与 reject 的确认页 `_confirm_back`
  已允许 `/m`）。已吊销设备只显示「已吊销」提示与拒绝按钮，不显示批准。只读角色看不到批准/拒绝表单。
- 需关注告警前 10 条：与看板 / Webhook / MCP 共用 `_alert_scan` 口径，显示设备名、原因（高负载/过热/低电量/离线）、
  数值（CPU%、温度°C、电量%）与在线状态，链接到 `/device?id=<device_id>`。
- 顶部快捷入口：看板 `/`、设备 `/devices`、下发 `/dispatch`（有 `dispatch` 权限才显示）、APK 下载 `/dl`。
  导航栏（`NAV_ITEMS`）新增「移动」页签指向 `/m`。
- 二维码：`server/vendor/segno/` 内置 **segno 1.6.6**（纯 Python、无依赖、BSD-3-Clause，许可证原文见
  `vendor/segno/LICENSE`；仅取 `__init__.py` / `consts.py` / `encoder.py` / `utils.py` / `writers.py`）。
  `qr_svg(text)` 本地生成 SVG（不调用任何外部服务、不发外网）；设备页下载卡显示 `/m` 的二维码，
  `approve`/`token` 角色另显示 `/push.apk?k=<下载码>` 的二维码（只读角色不显示含下载码的那张）。
  SVG 路径见 `qr_svg`（`shape-rendering=crispEdges` + 白底 + 4 模块静区），测试用 zxing-cpp 解码验证过内容。
  `Dockerfile` 已 `COPY vendor ./vendor`。若部署时漏拷 `vendor/`，`qr_svg` 会静默返回空串，页面自动不显示二维码，
  其它功能不受影响。

## 设备 API

三步走：注册 → Web 批准 → 周期性上报（上报响应里带回当前生效配置）。

```bash
# 1) 注册（注册密钥在 Web「设备」页显示，可轮换）；返回 token
curl -s -X POST https://models.jianghugs.shop/api/v1/register \
  -H 'Content-Type: application/json' \
  -H 'X-Register-Key: sk-reg-xxxxxxxxxxxxxxxx' \
  -d '{"device_id":"<设备ID>","model":"Xiaomi M2104K10AC","android":"Android 12 (SDK 31)"}'

# 2) 在 Web「设备」页批准（可填 ADB 序列号、备注、选分组）

# 3) 上报（建议 10 分钟一次）；未批准返回 403 pending_approval，令牌错返回 401
curl -s -X POST https://models.jianghugs.shop/api/v1/report \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer <token>' \
  -d '{"cpu":64,"mem":59,"disk":25,"temp":33,"battery":62,"rx":13905,"tx":8586,"uptime_s":88040,"state":"idle","bitrate_kbps":0,"ver":"4.4","ver_code":20,"reconnect":true,"adaptive":false}'

# 也可单独拉配置
curl -s https://models.jianghugs.shop/api/v1/config -H 'Authorization: Bearer <token>'
```

上报响应示例：

```json
{"code":0,"ts":1796600000,"config":{"rtmp":"rtmp://192.168.0.213:1935/{device_id}","width":1080,"height":2400,"fps":25,"bitrate_kbps":3500,"codec":"h264","gop":2,"auto_start":true,"reconnect":true,"screen_off":true,"report_sec":600,"cpu_limit":70,"temp_limit":45,"battery_stop":20}}
```

> 推流地址里的 `{device_id}` 占位符：服务端下发前会优先替换成该设备在「设备」页手填的「ADB 序列号」（例如 `cd8660aa`）；没填 ADB 序列号时用 APK 设备号兜底替换，不会再留下字面 `{device_id}` / `{name}`。
>
> 安全说明：已批准的设备如果丢了令牌再次 `/api/v1/register`，不会直接换到新令牌继续跑 —— 会退回「待认证」，需要管理员在看板重新批准；`/api/v1/config` 对未批准设备返回 403。注册密钥/下载码只对运维、管理员显示，只读角色看到占位。

## 配置优先级

```
settings.device_base（全局默认，/templates 页底部「全局默认」保存）
  └─ groups.template_id（分组的默认模板，/groups/save 合并保存、/groups/apply 或 /dispatch/apply 勾分组时设置）
      └─ device_cfg（单设备覆盖，/dispatch/apply 勾选设备时逐台写入）
```

设备详情页 `/device?id=<device_id>` 会逐字段展示最终生效值，并标出它来自「单设备覆盖 / 分组模板 / 全局默认」哪一层，也可在此页清除单设备覆盖。

## 配置历史、回滚与单设备覆盖

- `/templates` 与 `/groups` 的配置修改会记 `config_history` 快照；`/config-history?kind=template&id=<tid>` 展示当前配置与历史快照的字段差异。列表显示各快照名（`name`，旧库为空时仅显示时回退当前模板名 / `ref_id`，不改写旧行）与 `ref_id`；模板改名或删除后仍可按历史引用查看，不用当前模板名替换历史名。目标不存在时不标「与当前一致」、不提供回滚入口，只显示不可回滚原因。全局默认快照名为「全局默认」。模板保存/改名、模板删除、全局默认保存以及两种回滚都会 bump `cfg_version`，且**只 bump 已认证设备（`approved=1`）**——待认证/已吊销设备不 bump；模板保存/回滚只 bump 绑定到该模板的分组内已认证设备。
- 配置历史写入（含裁剪）与上述状态变更在同一事务内：历史插入或裁剪失败时整个保存/回滚回滚，不会出现「模板已改但无历史」或「插入成功但裁剪失败」。
- `POST /config-history/rollback`（`dispatch` + 服务端确认页）：确认页只展示准确的当前模板名（若存在）及历史快照名；实际提交在 `BEGIN IMMEDIATE` 后重读 `config_history` 的目标 id/类型/引用和当前模板（全局默认读取当前值）。模板已删除、快照不存在/已裁剪/非法 JSON 时给出明确错误，整单回滚，不 bump、不写历史；恢复、bump、回滚前后两条历史（含裁剪）任一失败也整单回滚。不会修改 `app/`。
- 设备详情页可编辑**单设备覆盖 JSON**（`POST /device/override`，`dispatch`）。白名单与范围校验、16KB 上限不变，兼容含旧字段的 JSON，仍按整份覆盖保存记录。编辑表单和保存回执明确标示 `codec=h265`、`screen_off` 为 **APK 当前不读取、仅保存记录（未生效）**，与模板/设备页提示一致；不更改下发协议、配置数据格式或 APK。其余字段继续按心跳下发规则生效，不因保存记录推断新能力已生效。清除单设备覆盖用 `/devices/clear-cfg`，批量清除用 `/devices/bulk-clear-cfg`。
- 配置变更读 `devices.cfg_version`/`cfg_changed_at`；`_alert_scan` 的告警不是配置下发，不因备注写入新增待生效设备。备注只改 `note`、位置只改 `pos`，写入仍走原子旧值守卫并留审计；`name` / `group_id` 真实变更及模板/全局默认/分组应用/下发路径继续 bump 版本。

## 批量操作与下发生效回执

- 设备页勾选本页行或「全选筛选结果」按当前筛选展开（上限 20,000）；批量设分组、批量改备注、批量吊销、批量清覆盖、批量删除和清理已吊销均由服务端校验权限、当前命中集合和 CSRF，破坏性动作进确认页。分片事务只清理已吊销待认证设备的对应记录。
- 配置待生效统一口径（设备页筛选/计数、CSV、详情徽标、下发后统计共用 `cfg_pending_sql`/`_cfg_pending_row`）：新版 APK 在 `/api/v1/report` 响应里收到 `cfg_version`，下次上报回传**已成功应用**的 `cfg_version`（兼容 `applied_version`，同报 `cfg_version` 优先）记入单调的 `devices.cfg_applied_version`，新确认的 `cfg_acked_at` 记录服务端接收时间；响应 `cfg_ack_accepted` 表明该回执是否有效且推进了版本。服务端只接受 `0 < 回执 <= 当前 cfg_version` 的有限整数字面量，未来版本/猜测、非正数或非法值被忽略（指标仍可上报）；反复/旧回执不降级已应用版本/时间，也不能清除新版本待生效。当前 `cfg_version > cfg_applied_version` 才算新版式待生效。**限制**：版本号不能辨识配置内容换代；若领取 v2 后应用旧 v1，在 v2 已应用/Max 达 v2 时再收到旧 v1 亦不会回退（设备需重新取并应用当前配置）；服务端 bump v3 后则按 v3>v2 待生效。APK 未回传该字段（`cfg_applied_version=0`）时沿用保守规则：仅 `last_seen < cfg_changed_at` 确定尚未领取，同秒或随后上报不标待生效。备注/心跳不会 bump 版本。

## 登录会话、令牌与推送

- 登录页 `/login` 无 header：主题变量由 `_send` 在最终 HTML 的 `</head>` 前注入 `id="theme-def"`（沿用 `THEMES` 安全过滤），`/theme` 切换深色主题后未登录页颜色同步变化；配色选择器浮动右上角。
- 登录 CSRF 使用现有 `lcsrf` 隐藏字段及 `fleet_lcsrf` Cookie，使用常量时间比较；`Origin` / `Referer` 同源检查仍在，但**不能替代**匹配的表单 token + cookie，缺任一项或不匹配均 403。每次渲染登录页（GET、401/400/429/403 错误页）生成新随机 token 并覆盖 cookie。登录 POST 各退出路径先撤销旧 cookie（`Max-Age=0`，HTTPS 同步带 `Secure`），成功 303 清除该 cookie，需重新 GET 登录页取得下一枚 token；限速计数和会话策略不变。校验依赖浏览器携带的 Cookie，服务端不保存一次性令牌清单，多进程共用同一轮换语义。
- `/users` 显示登录会话，`POST /sessions/kick`（`users` + 确认页）删除会话后旧 cookie 立即失效；当前登录会话不可踢。改密会轮换当前会话并使其他会话失效。
- `/mcp` 的「轮换 MCP 令牌」走 `POST /mcp/token/rotate`（`token` + 确认页），旧令牌立即 401，需复制 `/mcp` 新配置并重启 DSH。
- 告警确认/静默后立即从看板「需关注」与后台 Webhook 排除，到期自动恢复；`viewer` 只能读告警。`/alerts/webhook` 保存审计明细只记 `scheme://host[:port]`，看板仅 `token` 可读回完整地址；`/audit` 展示时统一脱敏旧「修改告警 Webhook」行，防查询串、令牌、路径泄露。测试告警错误只记 HTTP 状态或固定失败类别，不回显 URL。Webhook 目标校验拒绝回环/私网/链路本地/多播/未指定/保留范围（含 IPv4 映射 IPv6、域名解析到这些范围、数字/十六进制等模糊主机名），DNS 结果也缓存在成功验证中；发送只用已验证 IP 并保留原始 Host/TLS SNI，不走环境代理，3xx 直接失败（不自动重定向；需要换地址应显式保存并重新校验）。Webhook 发送状态机持久化在 `alert_sent`：`status=ok` 成功后冷却 30 分钟（`next_attempt_at=成功时刻+1800`）；`status=fail` 失败后冷却 10 分钟；`status=sending` 为发送中（20 秒租约）。每次原子认领颁发新的随机 `lease_id`，失败/成功结算仅当仍为 `sending`、`lease_id` 匹配且租约未过期；过期后重新认领或新 attempt 结算后，旧 attempt 的迟到返回（即使失败/errcode 不同）不清除新租约、不写冷却/失败原因/成功审计。企业微信/钉钉 HTTP 200 但 JSON `errcode != 0` 视为失败并记 10 分钟冷却；错误文案只留 errcode 与脱敏后的短 errmsg（不含 URL/token）。清理按实际当前时间，已过租约的 sending 可回收。同轮最多 4 个并发、每条 2 秒超时。

## 在线、批准与归档口径

- `online` 统一要求已批准且心跳仍在活动窗口（默认 30 分钟或该设备配置的 2×上报间隔 + 300 秒）。因此 MCP `list_fleet_devices` 仍保留 `approved`、`last_seen` 字段，但待认证/已吊销 `online=false`；设备页待认证区仅显示「最后上报 … · 非在线」，详情页/CSV 同样不标在线。
- 重新注册已认证设备会退回待认证并清空运行态（CPU/内存/存储/温电量、rx/tx、在线时长/码率及该设备的告警静默）；保留名称、备注、配置版本等管理信息。已吊销同样不算在线、不产生告警或自动 Webhook；看板需关注、统计列表、Webhook 始终只覆盖 `approved=1`。
- 审计统计：`days>=7` 且关键词非空时只有无条件 `COUNT(*)` 对 `audit NOT INDEXED` 扫描；时间/结果/调度索引及去重统计在单次只读快照的普通 `audit` 上进行，不以无法列寻址的被排除表执行聚合。当前页仍走规划器 `audit` + `ORDER BY ts DESC, id DESC`；计数、日期、成功/失败保持 `ts` 范围与所有筛选条件一致。统计缓存 key 与统计计算共用页面入口取的同一 `now_t`（近 24 小时边界、今日日期、7 天趋势、动作/操作人候选均以它为基准），不在 `_audit_stats` 内重新 `now()`，跨零点不会出现同一 key 混用两天口径。

> 操作日志支持按结果（成功 / 失败）筛选，并可把当前筛选结果导出为 CSV；设备页支持把当前筛选结果导出为 CSV（均 UTF-8 BOM，Excel 可直接打开）。

## 数据库主要表

| 表 | 用途 |
| --- | --- |
| `users` `sessions` `attempts` | 账号、会话、登录失败计数 |
| `audit` | 操作日志（不可变） |
| `devices` | 设备：device_id 主键、name 显示名、group_id、approved、token_hash、负载字段、cfg_version、cfg_changed_at、cfg_applied_version/cfg_acked_at（新版 APK 回传的已应用版本与回执时间）、app_ver/app_ver_code、reconnect、adaptive |
| `groups` `templates` | 分组（含默认模板）、配置模板 |
| `settings` | 注册密钥 `register_key`、下载码 `dl_key`、全局默认 `device_base` |
| `device_cfg` | 单设备覆盖配置 |
| `config_history` | 模板 / 全局默认配置快照（`kind`、`ref_id`、`name`、`json`、`actor`、`ts`，每种保留最近 50 条）；`/config-history` 查最近 200 条 |
| `device_history` | 每次上报的 CPU/内存/存储/温度/电量/rx/tx 快照（保留 7 天，设备详情画近 24h 趋势；`devices.bitrate_kbps` 记录最近上报码率）。清理/过期会话/过期告警静默行由后台维护线程 `fleet-maint` 每 60 秒到点检查（`_purge_history` 每小时真正 DELETE 一次），上报请求路径不再触发；每日备份同样由维护线程到点触发（成功 24h 节流，失败下一分钟重试） |
| `alert_ack` | 告警确认 / 静默：`(device_id, kind)` 主键 + `acked_by` + `until`；`until > now` 期间该告警从「需关注」与 Webhook 排除 |
| `alert_sent` | 告警 Webhook 冷却去重状态：`(device_id, kind)` 主键 + `sent_at` + `status`(ok/fail/sending) + `next_attempt_at`（成功 30 分钟 / 失败 10 分钟）+ `lease_until`（发送租约 20 秒）+ 随机 `lease_id`（attempt fencing）+ `attempts` + `last_ok_at` + `last_err` + `updated_at`；旧库启动时 `ALTER TABLE` 自动加列并回填（旧行按 `sent_at+30m`）。持久化，重启不重复推送 |

## 备注

- `device_id` 由 APK 用 `ANDROID_ID` 派生（非 root 普通应用在 Android 10+ 拿不到 `ro.serialno`），
  所以 Web 上的「ADB 序列号」（devices.name）是手填的显示名，不影响主键与令牌。
- APK 每次上报比对返回的 `config`，有变化即写回本地偏好并热重启推流。

## MCP / ADB 序列号接口

- 启动时自动生成 `DATA/mcp-token`（0600）；`/api/v1/mcp/*` 与 `/mcp-rpc` 要求 `Authorization: Bearer <token>`，令牌文件缺失/不可读时返回 `503`。鉴权失败按 IP 限速（15 分钟 20 次后 `429` + `Retry-After`）并写审计；401 响应带 `WWW-Authenticate: Bearer`。
- `GET /mcp`：登录后的 MCP 接入页（配置片段 + 工具说明 / 典型用法 / 权限边界）。
- `POST /mcp-rpc`：Streamable HTTP MCP（JSON-RPC 2.0，无状态；GET 返回 405；JSON-RPC 数组 batch 最多 20 条）。只暴露 3 个工具：`list_fleet_devices`、`fill_adb_serials`、`set_device_note`（旧 `list_adb_devices` / `match_adb_serials` 不再提供，调用返回 unknown tool）；`initialize` 的 `protocolVersion` 只回白名单版本（`2025-11-25` / `2025-06-18` / `2025-03-26` / `2024-11-05` / `2024-10-07`），否则回服务端最高支持版本。
- 统一语义：`fleet.device_id` 是 APK Android ID（`apk_device_id`）；`fleet.name` 是设备页的设备名（≤32 字符）；只操作 `approved=true` 设备；`note` ≤120 字符；超长/非法逐项返回原因，不截断。
- `fill_adb_serials`：输入 `items`（可选数组，每项仅 `device_id` / `adb_serial`）和/或 `mapping`（可选对象字符串→字符串），至少提供一个、合并去重（同一 `device_id` 不同 `adb_serial` 整次 `ok:false` 拒绝）；`dry_run` 默认 false、`overwrite` 默认 false、`additionalProperties: false`。只按调用方显式传入的 `adb_serial` 写 `devices.name`（服务端无 ADB 缓存、不运行 adb，绝不从 APK serial / Android ID 推断）；`adb_serial` 非空、≤32 字符、拒绝控制字符（超长/非法逐项 `invalid` 原因，不截断）；`plan_action` / `action` 表示计划分类 `already` / `fill`（空名、纯空白或 == device_id）/ `conflict`（仅 `overwrite=true` 覆盖）/ `not_approved` / `not_found` / `invalid`；最终 `result` 为 `updated` / `unchanged` / `failed` / `conflict` / `not_approved` / `not_found` / `invalid`（dry_run 为 `would_fill` / `would_overwrite`）。写入用原子旧值守卫与批准校验，bump `cfg_version` 并写审计；写后重读 fleet 列表填实际 `after_name`（不一致记 `failed` / `verify_failed`）。最终 `action` 与 `result` 同步：并发改名/意外清名/取消批准导致验证失败时不再保留过时计划 `fill`，计划类别另存 `plan_action`。返回 `counts` 始终含所有 `RESULT_ACTIONS` 键，逐项从最终 `result` 累加；`applied`/`changed` 为 `updated` 数量、`failed` 为 `failed` 数量，均由最终 `items` 计算。stdio 与公网 HTTP MCP 共享此实现；若 `write_rate_limited` 或输入整单拒绝，返回 `items:[]`、`applied=changed=failed=0` 与全零计数。
- `GET /api/v1/mcp/ping`
- `GET /api/v1/mcp/devices`：返回设备列表（至少保证 device_id / name / note / approved，另有 model / online / last_seen / app_ver 等）；`online` 需 `approved=1`，待认证/已吊销（同工具列表）为 `false`。
- `POST /api/v1/mcp/devices/name`：`{"device_id":"...","name":"...","expected_name":"..."}`；写设备 `name`（设备名，≤32 字符）。普通 REST 兼容保留，不依赖任何缓存；`fill_adb_serials` 的逐项写入也走这个接口。`expected_name` 是原子旧值守卫（`UPDATE ... WHERE COALESCE(name,'')=?`），不匹配返回 409；`device_id`/`name`/`expected_name` 必须为字符串；成功更新会 bump `cfg_version` 并写审计。响应带 `before_name` / `after_name`（成功、unchanged、409 均有，兼容旧字段）。
- `POST /api/v1/mcp/devices/note`：`{"device_id":"...","note":"...","expected_note":"..."}`；写设备备注（≤120 字符、拒绝控制字符，空字符串清空），同样支持 `expected_note` 原子旧值守卫（不匹配 409，返回 `current_note`）；字段必须是字符串；响应带 `before_note` / `after_note`（成功、unchanged、409 均有）。
- ADB 缓存 / 桥接 / 自动匹配填名已移除：`POST /api/v1/mcp/adb-sync` 不再存在（返回 404）；`list_adb_devices` / `match_adb_serials` 工具已移除（调用返回 unknown tool）；代码不再读写 `settings.adb_cache` / `settings.adb_cache_hosts`（已有数据库里的旧键不会自动清理，可手动 `DELETE FROM settings WHERE k IN ('adb_cache','adb_cache_hosts')`）。`fill_adb_serials` 工具保留，但只按调用方显式传入的 `items` / `mapping` 填名，不读 ADB 缓存、不运行 adb。设备名称仍可在 Web「设备」页手填。
- `../mcp/fleet_adb_mcp.py`：仅保留本地调试用的 stdio MCP（3 个工具：`list_fleet_devices`、`fill_adb_serials`、`set_device_note`；只走 `/api/v1/mcp/devices`、`/api/v1/mcp/devices/name` 与 `/api/v1/mcp/devices/note`，不调用 adb）；原 `--sync` / `--watch` 桥接模式已移除。DSH 接入请用 `POST /mcp-rpc`。用法见 `../mcp/README.md`。

## 只读冒烟脚本

改完代码先跑一遍（不影响数据，不写任何东西）：

```bash
python tools/smoke_test.py --base http://192.168.0.60:8093                      # 未登录也能查的：healthz / login / static / MCP 401 / mcp-rpc 405
python tools/smoke_test.py --base http://192.168.0.60:8093 --user admin --password '***'   # 加上登录后：全部页面 200 + /?frag=1 + /devices?frag=1 + CSV + 设备详情
```

退出码 0 = 全过，1 = 有失败（逐条打印 PASS/FAIL）。

## 看板 / 告警近期改动（2026-12-21 晚）

- 看板到 **05 / ALERTS** 结束（06 设备表、06 分组默认模板都已删）
- 05 告警卡片：汇总条 + 严重色条/图标 + 指标迷你条 + Webhook 设置折叠（details）
- 已确认 / 静默中可展开明细（「解除」按钮 → POST `/alerts/ack` `mode=unack`）
- 确认 / 静默后顶部出现「撤销」条（`?undo=1&undo_did=..&undo_kinds=..`，7 秒后自动淡出）
- 05 的 h2 右侧带「近24h：确认 N · 静默 N · 推送 N」（来自 audit 统计，无记录时不显示）
- 看板自动刷新改为 `app.js` 的 fetch 局部刷新（`GET /?frag=1` → `{"main": "<main class=dash>..."}`），不再 `<meta refresh>` 整页重载；
  分组 chips / 分组卡片 / 告警确认、解除、撤销 都是 AJAX 换 `<main>`（pushState / replaceState，保留 details 展开与滚动位置）
- 顶部 chips（总计 / 在线 / 高负载 / 过热 / 低电量 / 待认证）改成链接，跳到 /devices 对应筛选或排序
- /devices 新增「批量改位置」：`POST /devices/bulk-pos`（字段 `bulk_pos`，0–99999，空=清 0，approve 权限）
- /m 移动页告警区加了汇总 chips（严重 / 提醒 / 离线）
- 数据备份保留份数默认 7 → 3（`backup_db(keep=3)`，每次启动自动清理到最近 3 份）
