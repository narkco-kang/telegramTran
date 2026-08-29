# Telegram 群聊转播机器人（邮件转发版）

一个用 **Python + Telegram HTTP API + IMAP** 实现的机器人：

- **自动登记**：把机器人拉进群组/频道，它自动拿到并记住该群的 `chat_id`，无需手动填写。
- **邮件转发（核心）**：通过 **IMAP** 轮询邮箱，把收到的每一封**新邮件**自动转发到目标群组（正文，可选附件）。
- **可选私聊转发**：`RELAY_MODE` 可切换到 `dm` / `both`，把你在机器人**私聊**里发的消息也转发到群组。
- **精确控制**：可只转发到指定群组（白名单），也可按群单独开关、群发测试、设置管理权限。

> 关键点：Telegram **不允许**机器人主动列举自己加入的群组。机器人只能“被动收到”群组事件。因此用两类事件自动登记：
> 1. `my_chat_member` —— 机器人被拉入 / 移出群组时收到（最可靠，无论隐私模式都会收到）。
> 2. `message` / `channel_post` —— 群组、超级群、频道里的任意消息（兜底）。

> 邮件转发后台线程用 IMAP4_SSL 轮询，按 **UID** 去重（`email.json` 记录游标），重复启动不会把同一封邮件转发两次；默认只转发“新的邮件”，可用 `EMAIL_BACKFILL=true` 把启动前的邮件也转发。

---

## 1. 快速开始（Windows）

**方式 A：双击一键启动**
```powershell
# 在资源管理器打开 D:\telegramTran，双击 start.bat
```

**方式 B：命令行**
```powershell
cd D:\telegramTran

# 可选：创建虚拟环境
python -m venv .venv
.venv\Scripts\activate

# 安装依赖
pip install -r requirements.txt

# 先检查配置和 Token 是否可用（只调 getMe，不会发任何东西）
python bot.py --check

# 校验 IMAP 邮箱连通性（连163会给出“Unsafe Login=IP被拦”等明确提示）
python bot.py --check-email

# 前台运行机器人（会一直长轮询，保持窗口开启；调试常用）
python bot.py

# 后台运行机器人（推荐）：
start.bat        # 双击或命令行运行，用 pythonw 在后台启动，可关掉窗口，机器人继续跑
stop.bat         # 停止后台机器人
```

### 后台运行（推荐）

- `start.bat` 用 `pythonw` 在**后台**启动，不会占用控制台窗口，关闭窗口后机器人仍继续运行；日志写入 `bot.log`。
- `stop.bat` 读取 `bot.pid` 并结束对应进程。
- 想直接看日志：`type bot.log`。
- 内部通过锁文件 `bot.lock` 保证单实例，重复启动会被拒绝（退出码 2），避免 getUpdates 冲突。

`--check` 输出类似：
```
✅ 连接成功：@BB6_Sendbot（id=8452241836）
   已登记群组：0
   转播目标：0
   管理账号：未限制(任何私聊)
   转发模式：email
   邮件：未配置（设置 EMAIL_IMAP_HOST/EMAIL_ADDRESS/EMAIL_PASSWORD 后启用）
```

## 1.5 邮件转发配置（核心）

在 `.env` 里填入邮箱 IMAP 信息（不同邮箱的用法不同）：

| 邮箱 | IMAP 主机 | 密码用哪种 |
| --- | --- | --- |
| Gmail | `imap.gmail.com` | 需开启“两步验证”，用**应用专用密码** |
| QQ 邮箱 | `imap.qq.com` | 用 **授权码**（设置→账户→开启 IMAP 后生成） |
| 163 邮箱 | `imap.163.com` | 用 **客户端授权码** |
| Outlook | `outlook.office365.com` | 用密码或应用密码（需开启 IMAP） |

```ini
EMAIL_IMAP_HOST=imap.gmail.com
EMAIL_IMAP_PORT=993
EMAIL_ADDRESS=you@gmail.com
EMAIL_PASSWORD=你的应用专用密码/授权码
EMAIL_POLL_SECONDS=30
EMAIL_FORWARD_ATTACHMENTS=false
```

流程：
1. 先把机器人拉进目标群组（自动登记 `chat_id`）。
2. 配置上面的邮箱，`RELAY_MODE=email`。
3. `start.bat` 后台启动。之后**每封新邮件**都会自动转发到所有已登记（启用）的群组。
4. 验证：`python bot.py --check`，确认“邮件：已启用”；或直接发一封测试邮件到该邮箱，看群组是否收到。

> 只转发到指定群组？用 `FORWARD_TARGETS=-100xxx,...`；按群开关用 `/on`、`/off`。

## 2. 使用步骤

1. **把机器人拉进目标群组**（设为管理员不是必须的；但设为管理员可让机器人看到群里所有消息，兜底登记更可靠，且避免“仅管理员可发信”限制）。
2. 拉进去后机器人自动登记 —— 私聊发 `/groups` 查看所有已登记群组及 `chat_id`。
3. **打开机器人私聊**发一条消息，它会自动转发到目标群组。
4. 想清空重来？私聊发 `/clear_groups`。

### 私聊命令

| 命令 | 作用 |
| --- | --- |
| `/help` | 帮助 |
| `/groups` | 列出所有已登记群组、`chat_id`、开关状态 |
| `/on <chat_id>` | 启用某个群组（加入转发目标） |
| `/off <chat_id>` | 停用某个群组（不再转发） |
| `/list_targets` | 查看当前实际会转发到的目标群组 |
| `/broadcast <文本>` | 向所有目标群组发一条测试消息并统计成功数 |
| `/clear_groups` | 清空所有已登记群组 |

> 私聊里的 `/xxx` 命令默认不转发到群组（`IGNORE_COMMANDS_IN_PRIVATE=true`）。

---

## 3. 配置（`.env`）

在 `.env` 中按需修改（已示例列出，去掉行首 `#` 即启用）：

| 配置项 | 默认 | 说明 |
| --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | 必填 | 机器人 Token |
| `RELAY_MODE` | `email` | 转发模式：`email`=只转发邮件；`dm`=只转发私聊；`both`=都转发 |
| `EMAIL_IMAP_HOST` | 空 | 邮箱 IMAP 服务器（如 `imap.gmail.com`） |
| `EMAIL_IMAP_PORT` | `993` | IMAP 端口 |
| `EMAIL_ADDRESS` | 空 | 邮箱账号 |
| `EMAIL_PASSWORD` | 空 | 邮箱密码/应用专用密码/授权码 |
| `EMAIL_MAILBOX` | `INBOX` | 收件箱 |
| `EMAIL_POLL_SECONDS` | `30` | 邮件轮询间隔（秒） |
| `EMAIL_BACKOFF_MAX` | `3600` | 邮件轮询**连续失败**后的指数退避上限（秒）。认证失败/断网时逐次加倍等待（30→60→120…→3600），避免每 30 秒刷屏报错 |
| `EMAIL_IMAP_TIMEOUT` | `30` | IMAP 连接/读写超时（秒），防止服务器挂起时线程卡死 |
| `GETUPDATES_BACKOFF_MAX` | `60` | Telegram `getUpdates` 长轮询**连续失败**后的最大退避秒数。断网/Token 失效时避免每 1 秒刷屏 |
| `GETUPDATES_AUTH_BACKOFF_BASE` | `30` | `getUpdates` **Token 鉴权失败(401/403)**时的退避初始基准秒数。鉴权失败属配置性错误，用比网络故障(1 秒)更大的初始退避；与 `EMAIL_POLL_SECONDS` 解耦，并自动钳制到 `GETUPDATES_BACKOFF_MAX` 以内，避免邮箱轮询间隔配得很大时连带把 Telegram 鉴权重试间隔也拉得超限 |
| `EMAIL_BACKFILL` | `false` | 是否把启动前已存在的邮件也转发 |
| `EMAIL_FORWARD_ATTACHMENTS` | `false` | 是否把邮件附件（图片/文档）发到群组 |
| `EMAIL_STATE_FILE` | `email.json` | 邮件 UID 游标文件 |
| `CONFIRM_FORWARD` | `true` | 转发后是否给发送者一条确认回执 |
| `IGNORE_COMMANDS_IN_PRIVATE` | `true` | 私聊里的 `/xxx` 命令是否不转发出去 |
| `FORWARD_PREFIX` | 空 | 转播前缀文本，作为一条独立消息发在每条转发之前 |
| `FORWARD_TARGETS` | 空 | 只转发到这些 `chat_id`（逗号分隔）；留空=转发到所有“已启用”群组 |
| `ADMIN_IDS` | 空 | 允许操控/触发转播的用户 ID（逗号分隔）；留空=任何私聊都触发 |
| `LOG_LEVEL` | `INFO` | 日志级别 |
| `LOG_FILE` | `bot.log` | 日志文件 |
| `PID_FILE` | `bot.pid` | PID 文件（供 stop.bat 使用） |
| `LOCK_FILE` | `bot.lock` | 单实例互斥锁文件 |

示例：只想转发到某两个群，并只允许你自己操作：
```ini
TELEGRAM_BOT_TOKEN=你的Token
FORWARD_TARGETS=-1001234567890,-1009876543210
ADMIN_IDS=123456789
FORWARD_PREFIX=📢 【来自聊天机器人】
```

### 如何拿到“你的用户 ID”
- 私聊给机器人发条任意消息，然后看日志或 `/groups` 里的来源；或
- 用 `@BotFather` 的 `/myid`（部分交互），最简单的取法：把 `ADMIN_IDS` 留空先用，看日志 `忽略非管理员 xxx` 里的 `xxx` 就是你的 ID（这会出现于你未授权时的警告，用你自己的账号触发即可看到）。

---

## 4. 目标群组选择规则

程序决定“转发到哪里”的逻辑：

1. 若设置了 `FORWARD_TARGETS`：只转发到**白名单内、且已登记并处于“启用”** 的群组。
2. 若未设置 `FORWARD_TARGETS`：转发到**所有处于“启用”** 的已登记群组。
3. `FORWARD_TARGETS` 与 `ADMIN_IDS` 都可留空；留空 `ADMIN_IDS` 意味着任何私聊消息都会触发转发，**建议配置它**。

---

## 5. 安全提醒

- **不要把 `.env` / `groups.json` 提交到公开仓库**（已被 `.gitignore` 忽略）。Token 泄露 = 机器人控制权交出去。
- 建议在 `@BotFather` 设置机器人隐私，并在 `ADMIN_IDS` 里只写你自己的用户 ID，防止陌生人乱触发转发。
- 机器人若在群里被设为“仅管理员可发信”，需要提升为管理员才能查看群内消息（`my_chat_member` 登记不受影响）。

## 6. 常见问题

- **转发失败 / 提示无目标**：机器人还没加入或已被移出群组，或该群被 `/off` 停用。先 `/groups` 查看状态、`/on` 启用，或重新拉进群。
- **连续转发失败后群组被自动停用**：为避免反复报错，程序会把转发失败的群组自动设为“停用”，你可用 `/on <chat_id>` 重新启用（确认机器人确实还在该群后）。
- **重启后重复转发私聊**：不会，`offset.json` 记录 getUpdates 游标。
- **邮件没被转发 / 群组没收到**：先 `--check` 看“邮件：已启用”，并用 `/groups`、`/list_targets` 确认有目标群组；再确认邮箱 IMAP 授权码/密码正确、网络能连到邮箱。
- **163 提示 “Unsafe Login”**：这是 163 的 IP 安全拦截，说明账号密码/授权码正确，但**当前网络 IP 不被 163 信任**（常见于服务器/境外 IP）。在你的**家用/办公本机**运行通常可正常；若仍出现，先到 163 网页版确认登录安全提醒，或联系客服 kefu@188.com。
- **同一封邮件被转发多次**：不会，`email.json` 记录邮件 UID 游标，按 UID 去重。
- **认证失败/断网时日志为什么不再每 30 秒刷屏**：邮件轮询在连续失败时按 `EMAIL_POLL_SECONDS` 逐次**加倍退避**（`30→60→120→…→EMAIL_BACKOFF_MAX`，默认 1 小时），并在**首次失败**给出中文排查提示（如“授权码错误 / 163 Unsafe Login IP 风控 / 无法连接服务器”），恢复正常后自动回到原轮询间隔。`getUpdates` 同理（`GETUPDATES_BACKOFF_MAX`）：网络/服务器瞬时故障用较小基准退避以便恢复后尽快拉取；一旦是 **Token 鉴权失败**（401/403），会用较大的初始退避（`GETUPDATES_AUTH_BACKOFF_BASE`，默认 30 秒，与邮箱轮询间隔解耦）并给出明确中文提示（“Token 无效，或机器人已被 @BotFather 删除/停用，请检查 .env 中的 TELEGRAM_BOT_TOKEN”），且**首次失败记 ERROR、后续连续失败降为 WARNING 并随退避拉长间隔**，不会每 1 秒刷屏。
- **网络/TLS 错误为何不再提示“授权码错误”**：日志对异常会分类，只有**确实在 IMAP 登录/授权阶段**（如 `[AUTHENTICATIONFAILED]`、`Invalid credentials`）才提示“邮件账号认证失败”；TLS 握手、代理拦截、连接被重置等**网络/SSL 类错误**会归入“无法连接邮件服务器”，避免给出误导性的排查建议。
- **配置里数字填错了会怎样**：`EMAIL_POLL_SECONDS`、`EMAIL_IMAP_PORT`、`EMAIL_BACKOFF_MAX`、`EMAIL_IMAP_TIMEOUT`、`GETUPDATES_BACKOFF_MAX` 等若填成非数字，会自动回退到默认值并打一条中文警告，而不是启动即崩溃。
- **Telegram 返回非 JSON（网关/代理错误页）**：会按网络异常重试，而不是让 `resp.json()` 抛异常击穿机器人主循环。
- **群组里只发命令也能登记吗**：可以。机器人收到该群任意事件（含被拉入的 `my_chat_member`）就会登记。

## 7. 运行数据文件（均已被 `.gitignore` 忽略）

- `groups.json` — 已登记群组表（含标题、类型、开关状态）
- `offset.json` — getUpdates 长轮询游标
- `email.json` — 邮件 UID 游标（按 UID 去重）
- `bot.log` — 运行日志（后台运行时也写入此文件）
- `bot.pid` — 当前进程 PID（供 stop.bat 使用）
- `bot.lock` — 单实例互斥锁文件

## 8. 后台运行相关脚本

- `start.bat` — 用 `pythonw` 后台启动（推荐）
- `stop.bat` — 停止后台运行的机器人

> 说明：`start.bat` 里的提示文字用英文，是为了避免 Windows 控制台在不同代码页下对中文批处理解析出错；中英文说明以本 README 为准。
