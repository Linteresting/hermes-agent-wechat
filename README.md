# Hermes Agent WeChat

> **English Summary** | [中文完整指南](#中文完整指南)
>
> A native [Hermes Agent](https://github.com/NousResearch/hermes-agent) platform plugin (`wechat-native`) that bridges allowlisted personal WeChat text and opt-in media through a local [Agent WeChat Native](https://github.com/thisnick/agent-wechat) loopback HTTP daemon. Zero third-party Python dependencies; zero upstream patches; text-only by default. Independently maintained and not affiliated with Tencent/WeChat.
>
> - **Requirements:** Linux (`>=1.1.0` Hermes Agent with `hermes_sdk`) and a separately running local Agent WeChat Native daemon on loopback HTTP (e.g. `http://127.0.0.1:6174`) with a **single-account scoped token** (`read` + `send`, plus `media` only if media is enabled).
> - **Safety & Reliability:** Explicit owner DM allowlist plus opt-in non-owner `friends` DM allowlist with per-friend hourly/daily quotas and default text-only isolation; opt-in group allowlist triggered only by native `@` mentions or quotes of this bridge's own accepted replies, with in-memory recent group context (never persisted, auto-evicted on recall); native quoted replies (`quote`), group `@` mentions (`mentions`), and best-effort 1:1 typing indicators (`TypingTransport`); Combine-and-Forward chat history (`chatHistory`) & link/article card parsing; per-chat serial, cross-chat bounded concurrent turn processing; pre-send recall and membership rechecks; single-POST idempotent delivery ledger in `<HERMES_HOME>/plugin-data/wechat-native/state.db` (hashes and states only, never message bodies); opt-in owner-only proactive/cron delivery with SQLite rate limits and audit ledger; transient read-path auto-reconnect; credentials kept in Hermes `.env` via secret scope (`WECHAT_NATIVE_URL`, `WECHAT_NATIVE_ACCOUNT`, `WECHAT_NATIVE_OWNER`, `WECHAT_NATIVE_TOKEN`; optional `WECHAT_NATIVE_POLL_SECONDS`, `WECHAT_NATIVE_MAX_AGE_SECONDS`, `HERMES_WECHAT_OUTBOX`, `WECHAT_NATIVE_ALLOWED_USERS`, `WECHAT_NATIVE_HOME_CHANNEL`).
> - **Non-interactive chats only.** Use workflows that can finish without human input. WeChat cannot answer clarification prompts, approve actions, enter passwords or issue gateway commands. The bridge refuses prompt delivery and never grants approval. A normal turn can send one final reply.
> - **Configuration writes.** Gateway setup saves the four required values in this profile’s secrets (.env). It does not change tool access or notification defaults. With `--apply`, `groups`, `friends` and `proactive` change plugin settings in config.yaml. `rebase --apply` advances the local SQLite cursor and may skip unread events. Review the preview first.
> - **Quick Start (Native Plugin):**
>   ```bash
>   hermes plugins install https://github.com/Linteresting/hermes-agent-wechat#hermes_wechat
>   hermes plugins enable wechat-native
>   hermes gateway setup           # choose "Agent WeChat Native"
>   hermes wechat-native doctor    # read-only preflight check
>   hermes gateway run
>   ```
>   Once listed in the official Hermes Plugin Catalog, install with `hermes plugins install wechat-native`. Use `hermes wechat-native lookup`, `groups`, `friends`, `proactive`, `status`, `ledger`, and `rebase` to manage allowlists, per-friend quotas, opt-in owner cron delivery, and ledger recovery.
> - **Known Limitations:** Linux only; single WeChat account and single active consumer instance per state directory; no video messages, voice/video calls, or automatic WeChat login (proactive/cron delivery is opt-in and restricted to the owner DM).

## 中文完整指南

通过 [Hermes Gateway](https://github.com/NousResearch/hermes-agent) 和 [Agent WeChat Native](https://github.com/thisnick/agent-wechat) 收发微信文本和媒体。**v0.5.2 正式版（基于 `hermes_sdk`）。默认仍为纯文本，媒体功能需要显式启用。** 作为原生 Hermes SDK Platform 插件开发（零第三方 Python 依赖，零上游补丁）。桥接独立维护，未获微信官方认证。

| 支持范围 | 行为 |
|---|---|
| 主人私聊 | 只允许指定的另一个微信联系人。忽略机器人自己的消息、陌生私聊和斜杠命令；支持 1v1「对方正在输入中…」、引用上下文、转发链接/公众号卡片与合并转发聊天记录解析 |
| 好友私聊（可选） | 默认关闭。经 `hermes wechat-native friends --friend ID --apply` 显式授权后，支持授权好友 1v1 私聊；默认仅文本（不开放媒体）、带独立小时/日频控配额且严禁触发主人主动投递 |
| 群聊 | 默认关闭。只能由名单内的群成员通过微信原生 @ 或引用同群内本桥已受理的回复触发；支持内存级最近群聊上下文（仅缓冲授权成员、撤回即时清除、绝不落盘）以及原生引用回复与原生 `@` 提问人 |
| 主动投递（可选） | 默认关闭。经 `hermes wechat-native proactive --enable --apply` 显式授权后，仅允许向主人私聊（`owner`）发送定时提醒/通知，带独立频控与 SQLite 审计账本 |
| 并发与恢复 | **同会话严格串行、跨会话有界并发**（默认最多 4 路，执行与排队合计最多 8 个回合，满载后暂停取新消息）。首次启动跳过历史，后续按游标恢复；读链路短暂断连自动退避重连；回复前检查撤回，回执不明时不重发；支持 `ledger` 巡检与 `rebase` 安全恢复过期游标 |
| [媒体](docs/media.md) | 图片、文件、表情、语音可分别授权。支持受控素材、语音合成（可选 `auto_voice_reply` 语音来语音回、中英文触发词）和把回复生成 TXT 文件 |
| 当前限制 | Linux 单账号、单实例。暂不支持视频、通话或自动登录；`v0.4+` 依赖 Hermes Agent `>=1.1.0`（`hermes_sdk`） |

此前在 Linux x86-64 上用 Hermes v1.1.1（`hermes_sdk`）和 Agent WeChat Native 完成了 `--require-sdk` 零告警校验，以及私聊纯文本、引用上下文、转发链接/公众号卡片、主人受控主动投递、四类媒体真机收发（含本地准备原生表情发送与语音来语音回 TTS 回复）端到端验收；并在开发 Hub 下验证了双群、多成员、重启和卸载。群聊测试扩展了模拟消息来源，详见[测试方法和未覆盖项](docs/testing.md)。真机验收见[试用检查表](docs/trial.md)。

## 媒体能力

先按下面的步骤跑通文本，再参阅[媒体设置与验收](docs/media.md)。接收媒体或准备本地表情需要精确的 `read`、`send`、`media` 授权。若使用独立 Native，在首次签发时把 token 命令改成 `token-media`，不要两条都执行。模型、转写、合成服务须具备对应能力。

### v0.5.2 变更

**仅支持无需人工介入的工作流。** 微信消息不能回答中途澄清、批准工具调用、输入密码或控制网关。需要这些操作时，请改用支持交互的受信终端。桥接拒绝发送交互请求，不会代替用户授权。普通任务仍可发送一次最终答复。带过期回复标识的消息和会话哈希不能转成主人主动通知，请使用 `wechat_native:owner`。详见[运行边界](docs/operations.md)。

本版移除了插件读取进程令牌和素材目录的隐式回退。升级前请核对当前 Profile 的凭据及可选 `HERMES_WECHAT_OUTBOX`。未指定目录时只读当前 Profile 的默认 outbox。Compose 入口显式传入配置的素材目录。本版验证范围为离线回归与构建，历史真机记录不代表本版已通过真机验收。

## 方式一：原生安装到已有 Hermes（推荐）

要求 Linux 与 Hermes Agent `>=1.1.0`（含 `hermes_sdk`，已完成模型配置、能正常对话且已停止目标 Gateway；Hermes 1.0.x 用户请使用 `v0.3.1`）。不要将插件接入已经有其他桥接程序消费的微信账号。

- 建议在独立 Linux 用户或独立 Hermes Profile 中运行，关闭跨会话记忆、自动学习、其他无关插件与外部工具，清除私人角色与敏感提示。群成员将使用同一模型服务，请先取得参与者同意。
- 登录本机 Agent WeChat Native（默认回环 `http://127.0.0.1:6174`，切勿暴露管理端口到公网），为**单个目标账号**创建权限精确为 `read` 和 `send`（启用媒体时另加 `media`）的 scoped 令牌。管理员令牌、全账号令牌及额外权限均会被拒绝。

### 1. 安装并启用插件

从 GitHub 仓库直接通过 Hermes 原生插件命令安装（零额外 Python 依赖；收录进官方 Plugin Catalog 后可直接用 `hermes plugins install wechat-native`）：

```bash
hermes plugins install https://github.com/Linteresting/hermes-agent-wechat#hermes_wechat
hermes plugins enable wechat-native
```

本地源码测试时也可校验 SDK 声明与 manifest 一致性：

```bash
hermes plugins validate ./hermes_wechat --require-sdk
hermes plugins manifest ./hermes_wechat --check
```

### 2. 交互式配置与联系人查找

先让主人与机器人产生一条普通私聊会话，然后运行 Hermes 原生网关配置向导：

```bash
hermes gateway setup
```

在向导中选择 **Agent WeChat Native**，按提示填入本机回环地址、账号 ID、scoped 令牌（支持直接粘贴 `wx tokens create --json` 的输出）与主人私聊 ID。向导会实时核对令牌权限和在线状态，并支持直接搜索主人 ID。配置完成后：

- 令牌与基础连接参数保存在当前 Profile 的 `.env`（`WECHAT_NATIVE_URL`、`WECHAT_NATIVE_ACCOUNT`、`WECHAT_NATIVE_OWNER`、`WECHAT_NATIVE_TOKEN`），由 Hermes Secret Scope 托管，插件不直接读取磁盘令牌文件。
- 原生插件向导不会写入工具或通知策略。按需在 `config.yaml` 手动设置 `gateway_restart_notification: false` 与 `platform_toolsets.wechat_native: [no_mcp]`。后者只限制 MCP，仍需自行禁用需要人工输入的工具。私聊输入提示由 `reply.typing_indicator` 控制。
- 停止 Gateway 后，`groups`、`friends`、`proactive` 默认预览，加 `--apply` 后写入 `config.yaml` 的 `plugins.entries.wechat-native.settings`，分别替换群名单、更新好友名单与策略、修改主动投递策略。群名单先清空再保存。重启 Gateway 生效。
- `rebase --apply` 将本地 `state.db` 游标推进到 Native 最新位置，会跳过积压事件并保留幂等记录。先不带 `--apply` 预览并人工检查积压，存在未知回执时还须显式确认 `--ack-unknown`。
- 账本与只读素材目录位于 `<HERMES_HOME>/plugin-data/wechat-native/`，插件升级或移除时不会误删账本。

也可使用插件注册的内置子命令查询联系人/群 ID 并执行只读预检：

```bash
hermes wechat-native lookup --kind direct --search '主人昵称'
hermes wechat-native lookup --kind group --search '测试群'
hermes wechat-native lookup --room 'example_room@chatroom' --search '成员昵称'
hermes wechat-native doctor
```

名字可能重复，请按 ID 确认身份；返回 `more: true` 时缩小搜索范围。`doctor` 核对令牌范围、在线状态、主人会话、群成员缓存、素材库与游标，不发送任何消息。

### 3. 可选群聊与好友私聊授权

在网关停止时执行。**每次提交将替换整个群名单**，成员必须是准确 ID。默认仅预览，加 `--apply` 才写入插件配置：

```bash
hermes wechat-native groups --group 'room1@chatroom=alice,bob' --group 'room2@chatroom=alice'
hermes wechat-native groups --group 'room1@chatroom=alice,bob' --group 'room2@chatroom=alice' --apply
hermes wechat-native doctor
```

禁用所有群使用 `hermes wechat-native groups --clear --apply`（支持离线清空）。不在名单里的成员即使 `@` 也不会触发；纯文本 `@`、`@所有人`、私聊回执或其他群的引用均不触发。只有同群内本桥有确认记录且能核实来自本账号的引用才会触发。每个群成员的会话键独立，群内回复对全群可见，且默认自动附带原生引用与 `@` 提问人。

如需开放部分可信好友 1v1 私聊，可使用 `friends` 命令（默认关闭媒体、按好友小时/日限流，且无法使用主人主动投递）。即使使用 `--allow-media`，预设素材库也仅供主人私聊调用。

```bash
hermes wechat-native friends --friend 'wxid_friend_a' --max-per-hour 20 --max-per-day 100
hermes wechat-native friends --friend 'wxid_friend_a' --max-per-hour 20 --max-per-day 100 --apply
hermes wechat-native friends --clear --apply   # 离线清空所有授权好友
```

### 4. 可选：主人主动投递（Cron / 定时提醒）

默认关闭。启用后**仅允许向主人私聊发送纯文本通知**（任何群聊或非主人目标一律永久拒绝），并受每小时/每日限流与 SQLite 审计保护：

```bash
# 在当前 Profile 的 .env 中设置 WECHAT_NATIVE_HOME_CHANNEL=owner
hermes wechat-native proactive --enable --max-per-hour 12 --max-per-day 60
hermes wechat-native proactive --enable --max-per-hour 12 --max-per-day 60 --apply
```

停用主动投递执行 `hermes wechat-native proactive --disable --apply`。详细策略见[运行和数据边界](docs/operations.md)。

### 5. 启动、状态、运维与卸载

在前台或专用服务中启动 `hermes gateway run`（同一微信账号仅允许一个活跃消费者）。另一终端可查看状态或脱敏账本详情：

```bash
hermes wechat-native status
hermes wechat-native ledger
```

若本机 Native 短暂重启，桥接会自动退避重连并在恢复后回到 `running`（绝不自动重试发信 POST）。若因长期停机遇到 Native `HTTP 410` 游标过期，先核对 `ledger`，停机后安全推进游标（保留所有历史幂等记录，切勿删库）：

```bash
hermes wechat-native rebase          # 干跑预览
hermes wechat-native rebase --apply  # 存在未决回执时需核对后显式加 --ack-unknown
```

- 调整群名单、主动投递、媒体配置或轮换令牌后重启 Gateway。插件配置保存在 `plugins.entries.wechat-native.settings`（同时兼容 `platforms.wechat_native.extra` 中的 `poll_seconds`、`max_age_seconds`、`media`、`proactive`）。
- 卸载或停用使用 Hermes 原生命令：`hermes plugins disable wechat-native` 或 `hermes plugins remove wechat-native`。`<HERMES_HOME>/plugin-data/wechat-native/state.db` 账本会保留，请勿通过删库解决重复投递或未知回执。

## 方式二：Docker Compose 隔离部署

适用于 Linux Docker Compose v2。镜像自带独立 Hermes v1.1.1 与本插件，支持连接本机已有 Native 或拉起独立官方 Native v4.14.0 容器。模型使用 OpenAI Chat Completions 兼容接口，宿主机无需安装 Python。

从 [Releases](https://github.com/Linteresting/hermes-agent-wechat/releases) 下载以 `-source.zip` 结尾的附件，解压并进入仓库根目录。**选择一种方式**，使用未接入其他机器人的测试账号：

**已有本机 Native**：运行 `sh deploy/init.sh`，将单账号 scoped 令牌放入 `local/native.token`（由容器入口注入 `WECHAT_NATIVE_TOKEN`，不写入持久化配置）。

**从零启动独立 Native**：首次需要本人扫码确认，账号槽位默认 `personal`：

```bash
sh deploy/init.sh --native
sh deploy/native.sh start
sh deploy/native.sh create
sh deploy/native.sh login
sh deploy/native.sh token
```

两种方式接下来的操作相同：

1. 编辑 `local/bridge.json`，设置 Native 地址、账号、主人私聊 ID、模型名称和接口地址。将模型 API 密钥单独放入 `local/model.key`，保持三个本地文件权限为 `0600`。
2. 构建、只读预检并启动：

```bash
docker compose build gateway
docker compose run --rm gateway doctor
docker compose up -d --wait
docker compose ps
```

[完整 Compose 指南](docs/docker.md)包含 ID 查询、群聊配置、权限排查、重启更新和备份说明。

---

更多信息见[运行与隐私边界](docs/operations.md)、[路线图](docs/roadmap.md)、[插件市场条目模板](catalog/wechat-native.yaml)与[贡献指南](CONTRIBUTING.md)。
