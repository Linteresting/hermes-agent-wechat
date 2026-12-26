# 用 Docker Compose 运行

适用于 Linux Docker Engine 和支持 `docker compose up --wait` 的 Compose v2 或更新版本。首次构建需要访问 Docker Hub、GitHub、Debian、SQLite 和 Python 软件仓库。镜像使用 Hermes v1.1.1 的原版源码与依赖锁、Python 3.14、SQLite 3.53.4。不要在自己的 Hermes 安装目录或微信数据目录里解压、构建项目。

默认使用纯文本授权。接收图片、文件、表情或语音，以及本地制作表情需要额外的 media 权限。签发令牌前请先参阅[媒体模式](media.md)。

## 选择一种安装方式

### A. 连接已经登录的 Native

在独立目录运行 `sh deploy/init.sh`。这会生成不含密钥的 `.env` 和私有 `local/` 目录。初始化拒绝覆盖已有文件。

1. 确认 Native 在同一台 Linux 主机的数字回环地址提供 HTTP，例为 `http://127.0.0.1:6174`。Gateway 使用 Linux host 网络，不对外发布额外端口。不要使用主机名、远程地址或其他容器内单独的回环地址。
2. 用 Native 的令牌管理为**单个账号**创建仅有 read 与 send 权限的文本令牌。将令牌原文或 `wx tokens create --json` 生成的完整 JSON 放进 `local/native.token`。只放一个令牌，勿提交到仓库。确认该账号没有其他机器人正在自动回复。
3. 跳到下文“填写连接信息”。

### B. 独立部署官方 Native

使用新目录和独立测试账号。不要同时运行 A 和 B。执行下列命令，等待上一条成功后再进行下一步。

```bash
sh deploy/init.sh --native
sh deploy/native.sh start
sh deploy/native.sh create
sh deploy/native.sh login
sh deploy/native.sh token
```

- `--native` 会将两份 Compose 文件名写进 `.env` 的 COMPOSE_FILE。运行 `docker compose config --services` 应看到 native 和 gateway。若当前终端设置了其他 COMPOSE_FILE，先取消它。
- 官方 Native v4.14.0 镜像以 UID 10001 在独立数据卷中运行。Gateway 共享 Native 容器的回环网络。无宿主机端口映射，不挂载宿主机微信目录或 Docker socket。模型服务需能从这个网络访问。
- 首次创建的账号槽位叫 personal。自定义时给 create、login、token 分别追加同一账号 ID，同时更新 bridge.json。账号已经存在就跳过 create。使用交互终端运行 login，并按官方客户端提示在手机确认。不要把二维码发给他人。
- token 使用容器内的管理令牌签发只限该账号的 read 和 send 令牌，直接写入空的 local/native.token，不打印内容。不会向 Gateway 挂载管理令牌。再次执行时拒绝覆盖。轮换前先停止 Gateway，撤销旧授权，安全归档或清空旧授权文件并保留原权限。
- 重新部署使用原 Compose 项目名和数据卷。不要重复建号。会话失效需要使用者重新确认登录，桥接不会自行接管扫码。

## 填写连接信息

编辑 `local/bridge.json`。示例的 owner 是授权使用者的**私聊 ID**，account 是机器人在 Native 的**账号 ID**，两者含义不同。主人和机器人之间应已有一条普通私聊记录。模型使用兼容 OpenAI Chat Completions 的服务，base_url 是 API 前缀，不能包含密钥、查询串或完整的 chat/completions 路径。远程模型地址要求 HTTPS。HTTP 仅允许数字回环地址。

```json
{
  "url": "http://127.0.0.1:6174",
  "account": "personal",
  "owner": "example_owner",
  "groups": {},
  "poll_seconds": 2,
  "max_age_seconds": 300,
  "model": {
    "name": "example-model",
    "base_url": "https://api.openai.com/v1"
  }
}
```

模型 API 密钥单独放在 `local/model.key` 中。三个文件均为私有普通文件，不支持软链接。用私有编辑器填写，避免把密钥作为命令参数。不要把密钥写进 Dockerfile、镜像、仓库、.env 或公开日志。

若还不知道主人和群的 ID，先填写 url、account 及 Native 令牌。构建完成后可以用以下只读查询。结果只显示匹配的 ID、名称及是否还有更多项，请勿公开。

```bash
docker compose build gateway
docker compose run --rm gateway lookup --kind direct --search '联系人昵称'
docker compose run --rm gateway lookup --kind group --search '测试群'
docker compose run --rm gateway lookup --room 'example@chatroom' --search '群成员昵称'
```

使用准确 ID 填写 owner。群聊默认关闭。取得成员同意后，按下例替换 groups 对象。只有明确列出的成员才能触发。首次测试建议先保持空对象。若需启用仅限主人的定时主动通知，可另行加入 `"proactive": {"enabled": true, "max_per_hour": 12, "max_per_day": 60}`（默认关闭）。

```json
{"example@chatroom": ["example_member", "another_member"]}
```

从 v0.5.1 起，Compose 会把以下可选字段从 `local/bridge.json` 传给 Gateway。**升级前请核对之前填写的好友名单和群上下文设置**，旧版本忽略的配置会开始生效。以下示例保留默认值，可将需要的字段合并到 JSON 顶层。

```json
{
  "friends": [],
  "friend_policy": {"allow_media": false, "max_per_hour": 20, "max_per_day": 100},
  "group_context": {"enabled": true, "max_messages": 12, "max_age_seconds": 1800},
  "reply": {"typing_indicator": false, "quote_in_dm": false, "quote_in_groups": true, "mention_sender_in_groups": true},
  "max_concurrent_turns": 4
}
```

`friends` 填写好友私聊 ID，启动和 `doctor` 会检查每个好友的会话。清空列表并重建容器即可撤销所有好友授权。好友媒体还受全局媒体配置限制，素材库仅供主人私聊调用。Compose 默认关闭输入提示，按需设置 `reply.typing_indicator`。

## 启动与检查

```bash
docker compose build gateway
docker compose run --rm gateway doctor
docker compose up -d --wait --wait-timeout 150
docker compose ps
docker compose exec gateway python /app/start.py status
```

已构建镜像时，后续只需 `docker compose up -d --wait`。doctor 不发送消息、不向模型发请求。预期 Native online、正确群数以及容器 healthy。等健康检查通过后发送新的测试消息。首次连接跳过之前的历史。请对照[手机检查表](trial.md)验证，不能仅凭 healthy 判断手机已收到回复。

- 修改配置、密钥或名单后执行 `docker compose up -d --force-recreate --wait gateway`。Compose 文件密钥为只读挂载，某些编辑器会更换文件对象，单纯 restart 可能仍看到旧值。
- 更新代码后执行 `docker compose up -d --build --wait`。停止使用 `docker compose down`，保留卷。**不要使用 down -v**，这会删除账本，独立部署还会删除 Native 登录和数据。
- 查看状态可用 `docker compose logs --tail 50 gateway`。日志可能含会话标识和第三方错误信息，提交问题前须脱敏。首次没有环境变量白名单时 Hermes 可能提示默认拒绝，平台仍通过插件的明确名单授权，不要设置全局放行。
- 运行数据保存在 `bridge-state` 卷。容器内 `/data/user/profile` 是专用托管配置，启动时按本地 JSON 重新生成，不要手改或挂载已有 Hermes HOME。`/data/user/profile/plugin-data/wechat-native/state.db` 记录游标和投递状态，Native 令牌仅在容器运行期经环境变量 `WECHAT_NATIVE_TOKEN` 传入进程，不落盘到持久化配置。Native 独立使用 `native-data` 和 `native-scratch` 卷。停机备份配置、令牌、数据卷后再迁移。

## 常见问题

| 现象 | 处理 |
|---|---|
| 私有文件或权限错误 | 检查 `ls -ln local` 与 `.env` 中的 UID/GID。普通用户初始化使用当前身份，root 初始化将文件交给 10001。Linux 文件密钥沿用宿主权限，不能依靠 Compose 自动改属主。仅修复新建的本地配置，不要对现有微信目录递归改权 |
| 令牌范围错误 | 使用单账号的 scoped 令牌，按启用的媒体能力精确配置权限。不要加入 admin、login、通配账号或其他权限 |
| 账号离线或连接失败 | 确认扫码完成、账号正确、Native 进程可达。A 模式看宿主回环地址，B 模式看 native 是否健康。恢复后再次 up |
| 群成员未确认 | 确认已有群会话，并在 Native 刷新成员缓存。缓存不完整时桥接拒绝回复 |
| 无回复但 Gateway 正常 | 检查消息是否已过期、是否使用真正的微信 @、是否是白名单成员，核对模型服务地址和密钥。连接状态与模型可用性分开判断 |
| 源码校验失败 | 检查下载是否中断、上游归档是否变化。不要跳过摘要校验 |
| 更改登录和身份后被拒绝 | 不要覆盖旧账本。切换用户应使用全新的项目目录及卷，旧实例停止后再启用 |

当前验证范围为 Linux x86-64。Docker Desktop、rootless Docker、远程 Docker 主机及其他架构尚未验证。Compose 模式使用 OpenAI 兼容接口。使用其他 Hermes 模型或复用已配置的模型登录请参考 [原生安装到已有 Hermes](../README.md#方式一原生安装到已有-hermes推荐)。
