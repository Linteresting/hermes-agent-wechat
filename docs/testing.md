# 开发与验收

## 离线测试

在源码根目录执行。测试使用临时目录、合成数据与替身，不访问真实微信。

```bash
python3 -m pip install .
python3 -m unittest discover -s tests -v
```

单元测试覆盖 ACL、群提及、引用回执、身份漂移、过期与补录、消息撤回、游标、断电恢复、发送不确定性、锁、安装预览、冲突和卸载。CI 运行这些测试并检查 wheel。

## 双上游集成测试

目标为 [Hermes Agent v1.0.8](https://github.com/NousResearch/hermes-agent/tree/v1.0.8) 和 [Agent WeChat v4.14.0](https://github.com/thisnick/agent-wechat/tree/v4.14.0)。单独检出两份官方源码。使用能够导入 Hermes Gateway 的 Python 3.14 环境及 Native 的 Rust 工具链。无需真实账号和模型密钥。

在 Agent WeChat 源码目录构建上游的开发模拟器。

```bash
cargo build --locked --manifest-path packages/native-client-rust/Cargo.toml \
  -p wechat-simulator --bin wx-dev --no-default-features
```

为测试提供绝对路径。WX_DEV 指向刚构建的 wx-dev，HERMES_SOURCE 指向 Hermes 仓库根目录，HERMES_PYTHON 指向已安装其依赖的解释器。请使用可销毁的 Linux 测试环境，确保网络命名空间中只有启用的回环接口。不要挂载真实 HOME、凭据或 Docker socket。进入该环境后在桥接源码根目录执行以下命令。

```bash
export WX_DEV HERMES_SOURCE
"$HERMES_PYTHON" -B tests/simulator.py
```

测试通过 wx-dev 的本地 upstream 与 hub 构造合成账户，检查账号、线程、事件、投递和已保存的出站消息。两轮分别注入陌生人消息、主人指令和主人普通文本，中间停止并重启真实 Gateway。预期总计两次合成模型调用、每次工具列表为空、两条已受理的文本。末尾验证卸载。

Hermes 加载实际平台插件。测试入口替换主模型 SDK 返回值，跳过安装环境同步、早期恢复和进程登记。断网时辅助标题生成会给出不可用告警。该测试没有验证外部模型、官方安装器、真实手机投递或群聊正向触发。发布到新上游前需重跑测试并核查 send_final_ledgered、处理完成钩子、用户准入和 Native 事件语义。
