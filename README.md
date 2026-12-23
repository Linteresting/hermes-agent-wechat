# Hermes Agent WeChat

通过 [Hermes Gateway](https://github.com/NousResearch/hermes-agent) 和 [Agent WeChat Native](https://github.com/thisnick/agent-wechat) 收发微信文本和媒体。**v0.2.0-alpha.2 开发预览。默认仍为纯文本，媒体功能需要显式启用。** 两个上游均无需修改。桥接独立维护，未获微信官方认证。

| 支持范围 | 行为 |
|---|---|
| 主人私聊 | 只允许指定的另一个微信联系人。忽略机器人自己的消息、陌生私聊和斜杠命令 |
| 群聊 | 默认关闭。只能由名单内的群成员通过微信原生 @ 或引用同群内本桥已受理的回复触发 |
| 重启与恢复 | 首次启动跳过历史，后续按游标恢复。回复前检查撤回，回执不明时不重发 |
| [媒体](docs/media.md) | 图片、文件、表情、语音可分别授权。支持受控素材、语音合成和把回复生成 TXT 文件 |
| 当前限制 | Linux 单账号、单实例、串行处理。表情原生发送仍待真机验证。暂不支持视频、主动通知、通话或自动登录 |

在 Linux x86-64 上用 Hermes v1.0.8 和 Agent WeChat v4.14.0 验证了安装、两个群、多个成员、重启和卸载。使用官方开发 Hub、合成消息及本地模型替身。群聊测试扩展了模拟消息来源，详见[测试方法和未覆盖项](docs/testing.md)。真机验收见[试用检查表](docs/trial.md)。

## v0.2 媒体试用

先按下面的步骤跑通文本，再参阅[媒体设置与验收](docs/media.md)。已有 v0.1 用户可保留账号、权限和账本。接收媒体或准备本地表情需要精确的 read、send、media 授权。若使用独立 Native，在首次签发时把 token 命令改成 token-media，不要两条都执行。模型、转写、合成服务须具备对应能力。

## Docker Compose 快速开始

推荐 Linux 上的 Docker Compose v2。镜像自带独立 Hermes v1.0.8 和桥接插件。可连接已登录的 Agent WeChat Native，也可以拉起独立的官方 Native v4.14.0 容器。模型使用 OpenAI Chat Completions 兼容接口。无需在宿主机安装 Python。

从 [Releases](https://github.com/Linteresting/hermes-agent-wechat/releases) 下载以 `-source.zip` 结尾的附件，解压并进入仓库根目录。**选择一种方式**，使用未接入其他机器人的测试账号。请勿让多个桥同时消费同一个微信账号。

**已有本机 Native**，请运行 `sh deploy/init.sh`。将只限目标账号的令牌（文本模式仅 read 和 send，媒体权限见上文）放入 `local/native.token`。这一模式使用 Linux 宿主机网络访问已有回环服务。

**从零启动独立 Native**，请运行以下命令。首次需要本人扫码确认。账号槽位名默认 personal。

```bash
sh deploy/init.sh --native
sh deploy/native.sh start
sh deploy/native.sh create
sh deploy/native.sh login
sh deploy/native.sh token
```

两种方式接下来的操作相同。

1. 编辑 `local/bridge.json`，设置 Native 地址、账号、主人私聊 ID、模型名称和接口地址。群聊默认关闭。将模型 API 密钥单独放入 `local/model.key`，保持三个本地文件权限为 0600。初始化生成的 `.env` 仅存 Compose 文件选择和容器 UID、GID。
2. 执行下面的命令构建、只读预检和启动。预检不调用模型，也不发送微信。首次构建会从上游下载依赖。

```bash
docker compose build gateway
docker compose run --rm gateway doctor
docker compose up -d --wait
docker compose ps
```

后续启动使用 `docker compose up -d --wait`。更改配置后需重建 Gateway 容器。停止时使用 `docker compose down` 并保留数据卷。不要执行 `down -v`。

[完整 Compose 指南](docs/docker.md)包含 ID 查询、群聊配置、权限排查、重启更新和备份说明。真实微信登录、模型凭据和真机送达需由部署者验收。

## 手动安装到已有 Hermes

### 1. 准备独立环境

选一个独立的 Linux 账号或测试机。安装官方 Hermes，完成模型设置，确认能正常对话并已有 `config.yaml`。停下这个测试 Gateway 后操作。不要将插件接入已经有桥接程序在消费的微信账号。

- Hermes 可以使用专用模型及凭据。请关闭跨会话记忆、自动学习、其他插件和外部工具，清除私人角色与敏感提示。群成员将使用同一模型服务。请先取得参与者同意。
- 登录本机的 Agent WeChat Native。文本模式创建只限目标账号、权限精确为 `read` 和 `send` 的 scoped 令牌。管理员令牌、全账号令牌及额外权限都会被拒绝。将令牌保存在私有普通文件中，权限 0600。不要把令牌贴到终端参数或问题报告里。
- 两个服务必须能通过同一个数字回环 IP 互通。示例使用 `http://127.0.0.1:6174`，按实际端口修改。不要将 Native 管理端口暴露到公网。
- 控制命令需要 Python 3.11 至 3.14。Hermes 使用它自己的环境。假设测试账号的 Hermes 主目录为 `$HOME/.hermes`，在下载目录运行下列命令。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install ./hermes_agent_wechat-0.2.0a2-py3-none-any.whl
export HERMES_HOME="$HOME/.hermes"
hw() { .venv/bin/hermes-wechat --home "$HERMES_HOME" "$@"; }
hw --version
```

使用源码时，将 wheel 路径改为源码根目录 `.`。以下命令都在同一个终端和目录运行。新终端需重新定义上面的函数和环境变量。

### 2. 找到正确的联系人和群

先让主人与机器人产生一个普通私聊会话。设置本机参数。账号 ID 来自 Native，令牌路径必须为绝对路径。搜索仅向本机 Native 读取资料，最多展示 20 条 ID 和显示名，结果含隐私，勿公开。

```bash
ACCOUNT=example_account
TOKEN_FILE="$HOME/.config/wechat/bridge.token"
URL=http://127.0.0.1:6174
lookup() { hw lookup --account "$ACCOUNT" --token-file "$TOKEN_FILE" --url "$URL" "$@"; }
lookup --kind direct --search '主人昵称'
lookup --kind group --search '测试群'
lookup --room 'example_room@chatroom' --search '成员昵称'
```

名字可能重复，按 ID 确认身份。没有结果时先检查账号、同步和群成员缓存。返回 `more: true` 时请缩小搜索范围。不会自动用第一个搜索结果授权。

### 3. 初始化、预检、安装

```bash
hw init --account "$ACCOUNT" --owner 'example_owner' --url "$URL" --token-file "$TOKEN_FILE"
hw doctor
hw install
hw install --apply
hw doctor
```

`--owner` 是主人的私聊 ID。替换所有 example 值。也可以只用 `hw init --url "$URL"` 进入交互向导。初始化不会覆盖已经存在的设置。

`doctor` 核对令牌、登录、会话、群成员缓存、游标及已装插件一致性，无发信操作。第一次检查会显示 not installed，安装后应显示 verified。它不能证明模型可用或手机送达。

`install` 只预览，带 `--apply` 才写入。它安装八个运行文件到 `plugins/wechat-native`，启用 `wechat_native` 平台和限制工具策略。会重新序列化 YAML，注释和格式可能变化。原始配置保存在 `wechat-native/config.before.yaml`。重复键与 YAML 别名不受支持。

### 4. 可选群聊

在网关停止时执行。**每次提交将替换整个群名单**。分隔符使用英文字符，成员必须是准确 ID。以下命令演示先预览再应用两个群的授权。

```bash
hw groups --group 'room1@chatroom=alice,bob' --group 'room2@chatroom=alice'
hw groups --group 'room1@chatroom=alice,bob' --group 'room2@chatroom=alice' --apply
hw doctor
```

也可在 init 时重复传入 `--group`。禁用所有群使用 `hw groups --clear --apply`，支持离线清空。在同一个群中，不在名单里的成员即使 @ 也不会触发。普通文本写出的 @、@所有人、私聊回执或其他群的引用均不触发。只有同群内本桥有确认记录且能核实来自本账号的引用才会触发。缺少身份资料时会放弃回复。每个群成员的会话键独立，群内回复对全群可见。

### 5. 启动与回退

在专用环境前台执行 `hermes gateway run`。不要额外启动第二个网关。另一终端可用 `.venv/bin/hermes-wechat --home "$HOME/.hermes" status` 检查本地状态。首次启动从最新游标开始，等 running 后再测试。按 Ctrl+C 正常停止。

- 调整授权或轮换令牌后重启。高级选项在 `$HERMES_HOME/wechat-native/bridge.json`，轮询间隔默认 2 秒，消息时效默认 300 秒。
- 卸载前停止测试 Gateway，执行 `hw uninstall` 预览和 `hw uninstall --apply` 应用。未变化的配置恢复原始字节，其他修改尽量保留。插件或托管配置有冲突会拒绝自动覆盖。令牌、桥接设置、账本和 Hermes 会话保留。
- 从旧版升级时先停机备份，用旧版卸载后安装试用版。沿用原账本和设置，根据媒体开关配置限定账号的令牌，重新执行 doctor。不要删库解决重复投递或未知结果。

更多信息见[运行与隐私边界](docs/operations.md)、[路线图](docs/roadmap.md)和[贡献指南](CONTRIBUTING.md)。
