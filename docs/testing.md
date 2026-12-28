# 开发与验收

## 离线测试

在源码根目录，使用独立 Python 环境执行。CI 会对 3.11 和 3.14 运行下列检查。单元测试使用合成数据，不读取真实账号。

```bash
python -m pip install build ruff PyYAML
ruff check .
ruff format --check .
python -m unittest discover -s tests -v
python -m build --wheel
```

应覆盖身份、授权、群触发条件、成员变化、重启、游标、撤回、身份漂移、回执、私有文件、安装冲突与卸载配置保留。

## 真实 Gateway 和开发 Hub

v0.5.2 使用官方 Hermes [v1.1.0](https://github.com/NousResearch/hermes-agent/tree/v1.1.0) 与 [v1.1.2](https://github.com/NousResearch/hermes-agent/tree/v1.1.2) 验证 SDK 注册和离线测试。1.0.x 缺少所需 SDK。以下 Linux 开发 Hub 步骤沿用早期 [Agent WeChat v4.14.0](https://github.com/thisnick/agent-wechat/tree/v4.14.0) 的 7bfad9f333d3。请以精确提交识别上游。不要用生产数据、真实登录文件或开发者日常 HOME 运行。

准备三份互不混用的环境。

1. 直接在源码目录对插件运行 `hermes plugins validate ./hermes_wechat`，并按下方命令运行离线单元测试。
2. 在全新 Hermes 源码目录执行 `uv sync --frozen --no-dev --extra messaging --python 3.14`，设置 `HERMES_BIN` 为该环境 `.venv/bin/hermes` 的绝对路径。Gateway 通过安装到 `$HERMES_HOME/plugins/wechat-native` 的 9 个插件文件加载产品代码（零额外第三方依赖）。
3. 在单独的 Agent WeChat 源码目录用上游 Rust 1.93.1 工具链执行以下命令。构建完先将 wx-dev 复制到构建树外保留原版二进制。

```bash
cargo build --locked --manifest-path packages/native-client-rust/Cargo.toml \
  -p wechat-simulator --no-default-features --bin wx-dev
cp packages/native-client-rust/target/debug/wx-dev /path/to/wx-dev-stock
```

默认开发上游的 inbound 控制命令固定生成普通文本和空 msgsource。要测试原生 @ 和引用，请**只在可丢弃的第二份 Agent WeChat 源码副本**执行 `python3 /path/to/bridge/tests/prepare_group_source.py /path/to/scratch`，再在该副本按上面的方式构建并复制为 wx-dev-groups。脚本仅改变合成事件发生器，让它可以生成带 atuserlist 元数据的群文本和带 refermsg 的引用。切勿将测试二进制作为用户后端。Hub 始终由原版 WX_DEV 启动。

在只有回环接口的可丢弃 Linux 用户和网络命名空间中，以非 root 用户从桥接仓库执行。命名空间中仅挂载测试依赖、构建产物和空的可写临时目录。不要挂载生产凭据、真实 HOME、容器管理套接字等。

```bash
export HERMES_BIN=/path/to/hermes/.venv/bin/hermes
export WX_DEV=/path/to/wx-dev-stock
export WX_GROUP_SOURCE=/path/to/wx-dev-groups
python3 -u tests/simulator.py
```

不设置 WX_GROUP_SOURCE 时使用全原版模拟器，可验收私聊和群聊拒绝路径。不要用 python -O 关闭断言。

## 预期与边界

- 用模拟器注册合成账号，给单个账号签发 read 和 send 令牌，媒体测试增加 media。验证联系人、群和成员搜索，安装前诊断、群授权清除与恢复、安装预览、安装后验证。
- 运行真正的 `hermes gateway run`，本地 HTTP 服务代替模型。没有替换 Gateway、SDK、权限钩子或版本检查。测试配置关闭自动标题和长期记忆，便于准确计算对话调用和检查会话隔离。
- 扩展模式共六条授权回复。首轮一次私聊、两位成员在一个群分别 @、同一成员在另一个群 @。正常停止并重启 Gateway 后引用首轮同群回复，最后再发私聊。验证每个会话实际保存的出站消息、调用数量、工具列表和禁止串入的合成标记。
- 两轮均插入陌生私聊、斜杠指令、手打 @、群背景文本、未授权成员和未授权群。额外插入跨群引用和私聊回执引用。要求这些消息不产生对话回复。
- 验收停止后的插件清理和账本保留。比较 Gateway 启动后除桥接字段外的全部配置，再重装和卸载，检查文件完整恢复。
- 以上不能证明外部模型、线上多配置网关、真实微信回执和手机送达。参见[试用检查表](trial.md)。

## v0.2 媒体验收

按上述方式启用隔离环境，在运行 tests/simulator.py 前设置 `HAW_MEDIA=1`。原版 wx-dev 的 receive_media 控制接口产生本地测试数据。启用 WX_GROUP_SOURCE 时还会在测试群引用前一轮的回复并附上图片，要求普通群图、越权成员、未授权群与跨群引用均不产生新回复。

检查模型请求中包含文件节选、图像输入、表情预览与模拟语音转写。测试服务实现 audio/transcriptions 和 audio/speech，返回合成文本与测试音频。检查 Native 出站记录中的实际消息类型，包括预录语音、合成回复、图片和文件。最后发起一次本地表情准备和提交。在该版本模拟器中预期 needs_review / unsupported_media，验证它保持 unknown，不改发图片或文本。

纯文本安装应另外在不设置 HAW_MEDIA 的情况下重跑。该模式不需要 media 权限，也不会安装或启用额外模型工具。
