# Hermes Agent WeChat

让 [Hermes Gateway](https://github.com/NousResearch/hermes-agent) 通过本机 [Agent WeChat Native](https://github.com/thisnick/agent-wechat) 回复微信文本。**0.1.0a1 是面向测试账号的预览版。** 使用独立的 Hermes 平台插件，无需给两个上游应用补丁。此项目独立维护。

| 范围 | 验证结果 |
|---|---|
| Linux x86-64、Hermes v1.0.8、Agent WeChat v4.14.0 | 原版 Gateway 进程和官方 wx-dev 合成账号完成私聊收发与重启，模型传输使用替身 |
| 主人私聊 | 只允许指定联系人，忽略其他私聊和斜杠命令 |
| 群聊 | 默认关闭。按群和成员校验原生 @ 或引用当前群中本桥已受理的回复，单元测试覆盖 |
| 限制 | 尚未验证真实手机、生产模型、真实群聊或多配置共用网关。仅支持一个账号、一个消费者，串行处理 |

## 快速开始

先准备已经配置好模型的独立 Hermes 环境，以及已登录的 Native 账号。建议使用独立测试用户或机器。不要让两个桥接程序监听同一账号。不要直接安装到个人助理或已有业务网关。默认不启用媒体、好友开放访问、自动登录、主动推送或通话。

1. 在独立的 Hermes 主目录完成模型配置，确认已有 `config.yaml`，先停下该测试网关。推荐专用模型凭据，关闭跨会话记忆、自动学习、其他插件与外部工具。不使用生产凭据。该目录必须归当前用户所有且不可被组或其他用户写入。
2. 在 Native 创建限定到单账号的 read 和 send 令牌，将令牌写入当前用户的私有普通文件，权限 0600。准备 Native 的账号 ID 和主人的一对一会话 ID。主人是与机器人聊天的另一个微信用户，使用联系人真实标识，不能使用昵称。双方先有一个现存会话。
3. 使用 Python 3.11+ 安装控制命令。以下示例假定专用 Linux 用户的 Hermes 目录为 `$HOME/.hermes`，Gateway 使用同一目录。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install .
export HERMES_HOME="$HOME/.hermes"
hw() { .venv/bin/hermes-wechat --home "$HERMES_HOME" "$@"; }
hw init --url http://127.0.0.1:6174
hw doctor
hw install
hw install --apply
hermes gateway run
```

向导依次询问令牌文件绝对路径、账号 ID、主人会话 ID。也可传入 `--token-file`、`--account`、`--owner`。不要把令牌本身输入命令行。端口按本机调整，仅支持数字回环 IP、HTTP 和显式端口。两个容器中的回环地址通常互不连通，请使用同一网络命名空间或宿主回环映射。不要向公网开放 Native。

`doctor` 只读取账号、游标和会话信息，不能证明发送权限或模型可用。`install` 默认仅预览，带 `--apply` 时在目标主目录下安装七个文件到 `plugins/wechat-native`，写入插件开关、`wechat_native` 平台和工具策略。安装会重新序列化 YAML，注释及格式可能变化。原文件保存为 `wechat-native/config.before.yaml`。重复键和 YAML 别名不受支持。

首次启动会从最新事件游标开始。等 `hw status` 显示 running 后，再请授权测试联系人发送一条文本。在另一个终端运行状态命令时请先重新定义上面的环境变量和函数。回复由所选 Hermes 模型生成。Native 的 accepted 仅表示后端已受理，仍需在手机上确认实际送达。

## 可选群聊

停下测试网关后编辑 `$HERMES_HOME/wechat-native/bridge.json`，只改需要的字段。以下均为示例，令牌内容不在 JSON 中。

```json
{
  "url": "http://127.0.0.1:6174",
  "account": "example_account",
  "owner": "example_owner",
  "token_file": "/absolute/private/native.token",
  "groups": {"example_room@chatroom": ["example_member"]},
  "poll_seconds": 2,
  "max_age_seconds": 300
}
```

使用 `"groups": {}` 关闭全部群聊。禁止通配符。每个群成员使用单独的会话键。群成员使用的模型和系统提示仍来自安装本插件的 Hermes 环境，启用前须确认该环境不含私密资料。群聊只会向同群发送纯文本。即使只在模型中使用文本，也请预先告知群成员数据处理范围。

## 诊断与卸载

- `hw status` 读取本地 SQLite 状态，检查心跳年龄和投递计数。进程异常退出后状态可能过时。网络中断会退避重试，过期游标需人工处理。
- `hw doctor` 报告身份、会话及事件接口可读性。账号、主人或机器人变化时不要复用旧账本。不要通过删除账本解决重复投递或未知结果。
- 停下该 Gateway 后执行 `hw uninstall` 预览，再执行 `hw uninstall --apply`。未变化的配置恢复原始字节，其他配置修改尽量保留。插件文件或托管配置有冲突时会拒绝自动覆盖。独立的令牌文件、桥接设置、账本和 Hermes 会话不会删除。
- 预览期间升级请在停机备份后用旧版卸载，再安装新版并沿用原账本。不要并行启动新旧版本。

详见 [投递与隐私边界](docs/operations.md)、[开发与验收](docs/testing.md) 和 [版本路线](docs/roadmap.md)。
