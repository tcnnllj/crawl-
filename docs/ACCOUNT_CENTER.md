# Account Center

Phase 10 为 XHS 与 Bilibili 提供本地平台会话管理，不是 MediaCrawler Desktop 用户账号系统。

## 运行链路

`Accounts UI → authenticated localhost API → AccountService → PlatformAdapter → managed browser profile → upstream login/session`

账号探测复用上游真实 `pong()` 与 QR 登录流程。产品用无效的内部 creator 哨兵让 CLI 在 session 检查或登录完成后不采集内容；XHS 与 Bilibili Task 继续使用同一 managed profile：

- XHS：`cdp_xhs_user_data_dir`
- Bilibili：`cdp_bili_user_data_dir`

## 状态

| 状态 | 含义 |
| --- | --- |
| `unknown` | 本次 Backend 生命周期尚未真实验证 |
| `verifying` | 正在启动浏览器并检查 session |
| `waiting_login` | 等待用户在独立浏览器窗口扫码 |
| `logged_in` | 上游真实检查或登录流程确认成功 |
| `logged_out` | 未发现有效 session |
| `expired` | 先前有效的 session 已失效 |
| `error` | 浏览器、进程、超时或状态判定失败 |

状态独立于 `TaskStatus`。Backend 重启后状态回到 `unknown`，但 SQLite 保留最后验证时间；目录存在本身从不视为已登录证据。

## API

全部接口除 health 外沿用本地 Bearer token 认证：

- `GET /api/accounts`
- `GET /api/accounts/{platform}`
- `POST /api/accounts/{platform}/verify`
- `POST /api/accounts/{platform}/login`
- `POST /api/accounts/{platform}/relogin`
- `POST /api/accounts/{platform}/logout`

账号操作与 Task 共用 `MediaCrawlerCliEngine` 单实例锁。操作进行时新任务返回 `ACCOUNT_BUSY`；已有任务或队列存在时账号操作同样被拒绝。

## 安全边界

- SQLite v3 的 `account_sessions` 只保存平台、状态、时间和脱敏错误，不保存 Cookie、token、密码或验证码。
- API 只返回稳定的 profile ID，不返回绝对路径或凭据。
- `logout` / `relogin` 只删除平台注册表给出的应用专用 profile；解析后路径必须是上游 `browser_data` 的直接子目录。
- 删除前检查 Chrome、Edge、Chromium 的 `--user-data-dir`；profile 在用或浏览器进程无法安全检查时拒绝删除，不终止无关浏览器。
- 登录超时会停止产品拥有的 crawler/browser 进程树；不会绕过验证码或平台风控。

## 验证基线（2026-08-23）

- Python：67 passed；Desktop：21 passed + production build；Rust：2 passed。
- 真实 XHS、Bilibili：`verifying → logged_in`。
- XHS Account verify 后最小 Search：`queued → running → completed`，未进入 `waiting_login`，结果 1 条。
- 真实 Tauri Account Center 页面验证通过；关闭后 8765/1420/9222/9223 无监听，Desktop/backend/crawler/account probe 无残留。
- 未新增依赖，未修改上游源码。
