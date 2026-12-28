# 媒体设置与验收

默认不开启任何媒体能力。可按接收、发送、群聊与自动语音回复分别授权。每轮最多发出一条最终回复，已有账本会自动增加媒体任务表并沿用旧游标。请先在独立测试账号上验证，避免与其他程序共用同一个微信身份。

## 支持范围

| 类型 | 接收 | 发送 |
|---|---|---|
| 图片 | 校验大小、来源和 SHA-256，生成最长边不超过 2048 像素的 JPEG 预览供 Hermes 视觉输入 | 发送预先授权的图片，使用 Native 的标准画质 |
| 文件 | 传入 Hermes 文档事件。TXT、MD、CSV、JSON 以内嵌的 UTF-8 节选提供给模型，最多取前 12000 字节。其他格式只作为附件，不自动解压、执行或解析 | 发送预先授权的文件，或把当前模型回复生成为 reply.txt |
| 表情包 | GIF、PNG、JPEG、WebP 使用首帧预览。WXGF 需要 Native 提供已验证的预览 | 通过官方 Saved ID 或本地图片、动图准备原生表情。本地图片准备并发送原生表情已通过真机验证；Saved ID 请在个人账号上单独核对 |
| 语音 | 选取 Native 解码的 WAV，交由 Hermes 的 STT 转写 | 可用预录素材发送微信语音，可明确要求把本轮回复合成为语音，也可选开 `auto_voice_reply` 实现“语音来、语音回” |

仅支持单条附件。视频、合并转发、任意路径、远程 URL 与对外部工具的通用授权不在此版本范围内（受控的主人纯文本主动投递见[运行与数据边界](operations.md)）。模型不会自行访问素材目录。非文本文件能否被理解取决于 Hermes 的处理能力，不保证可提取 PDF 或办公文档全文。

## 1. 准备权限

仅使用一个账号的 scoped 令牌。需要读取任意媒体，或需要将本地图片制作成表情时，精确指定 read、send、media。其余配置采用 read、send。附加的 admin、login、calls 或通配账号均会被拒绝。制作本地表情时，Native 的准备任务查询也需要 media。

独立 Compose 初次签发令牌时，若需要 media，请用以下命令替代文本版 token 步骤。

```bash
sh deploy/native.sh token-media
```

使用指定槽位时在命令末尾追加账号 ID。已有令牌的用户要先停下测试 Gateway，按 Native 的令牌管理流程撤销旧授权，确认 local/native.token 是权限 0600 的空文件后再签发。已有独立 Native 服务的用户可以自行签发后替换本地令牌文件。切勿复制用于管理账号的主令牌。

## 2. 设置媒体

Compose 用户在 `local/bridge.json` 中编辑 `media`；原生 Hermes 插件用户在 `<HERMES_HOME>/config.yaml` 的 `plugins.entries.wechat-native.settings.media`（或兼容旧位置 `platforms.wechat_native.extra.media`）下编辑。下列示例须合并到原有配置中，删除没有相应素材的 `library` 条目。

```json
{
  "media": {
    "receive": ["image", "file", "sticker", "voice"],
    "send": ["image", "file", "sticker", "voice"],
    "groups": false,
    "tts": true,
    "auto_voice_reply": false,
    "max_bytes": 8388608,
    "library": {
      "风景": {"kind": "image", "file": "landscape.jpg"},
      "说明书": {"kind": "file", "file": "guide.pdf"},
      "开心": {"kind": "sticker", "file": "happy.gif"},
      "问候": {"kind": "voice", "file": "hello.wav"}
    }
  }
}
```

- 只接收时把 `send` 设为 `[]`、`tts` 设为 `false`、`auto_voice_reply` 设为 `false`、`library` 设为 `{}`。`auto_voice_reply` 开启需要同时满足 `tts: true` 且 `send` 包含 `"voice"`；开启后，入站为语音消息时会自动将最终答复合成为微信语音。
- 希望发送已收藏表情时，可以用 `{"kind":"sticker","saved":"<32位小写十六进制表情ID>"}` 替代对应的 `file` 条目。ID 来自当前账号的 Native 收藏表情列表。不会自动收藏，也不会修改其他账号。
- 单件默认上限 8 MiB，配置最大 16 MiB。Native 自己的格式、分辨率与时长限制仍有效。图片预览输入最大 1600 万像素。优先使用常见 JPEG、PNG、GIF 与单声道 PCM WAV。
- `groups` 为 `true` 才对群开放媒体。还必须通过原有群、发言人、成员缓存和触发条件的全部检查。应使用微信原生 `@` 或引用机器人在本群的已确认回复。Native 不提供合法提及或引用的普通群附件会被忽略。素材库命令仅允许主人私聊。
- 原生插件安装的语音转写、合成和视觉按用户自己的 Hermes 配置执行（TTS 通过 `hermes_sdk` 的 `services.media.synthesize` 调用）。图片解码使用 Hermes 自带的 Pillow。
- Compose 将视觉输入交给所配置的多模态模型。启用语音接收时向同一模型接口的 audio/transcriptions 请求 whisper-1。启用 tts 时使用 audio/speech、tts-1、alloy。服务需要实现相应的 OpenAI 兼容接口。不会另行索取第三方密钥。模型或语音服务可能处理和保存通信内容并计费，请先取得同意。

## 3. 配置只读素材库

不使用本地素材可跳过本节。素材别名允许中文，文件名只允许英文字母、数字、点、下划线和连字符，以字母或数字开头，禁止路径、软链接和多重硬链接。独立目录权限 0700，文件权限 0600，均归运行 Gateway 的用户所有。

- 原生 Hermes 插件默认使用 `<HERMES_HOME>/plugin-data/wechat-native/outbox`（仅通过 Hermes 当前 Profile 的 `services.secrets` 获取可选覆盖项 `HERMES_WECHAT_OUTBOX`，插件不会另查进程环境）。
- Compose 使用 local/outbox。新部署的 init.sh 已创建目录。旧部署请手动创建并按 .env 中的 BRIDGE_UID 和 BRIDGE_GID 设置属主。将下列内容追加到 .env 里已有 COMPOSE_FILE 值末尾，勿删除原有文件名。

```text
:compose.media.yaml
```

例如独立 Native 模式完整值为 `COMPOSE_FILE=compose.yaml:compose.native.yaml:compose.media.yaml`。此覆盖文件只读挂载素材目录。不要挂载主机 HOME、下载目录、令牌或个人工作区。未列入配置的文件也应移出挂载目录。

升级到新版本时先备份，停止原 Gateway 后再运行。不要清空数据卷。

```bash
docker compose build gateway
docker compose run --rm gateway doctor
docker compose up -d --force-recreate --wait gateway
docker compose exec gateway python /app/start.py status
```

## 4. 使用与验收

向机器人私聊发送图片、文件、表情或语音。需要机器人发送素材时，准确输入已配置的别名，例如“发送图片 风景”“发送文件 说明书”“发送表情包 开心”“发送语音 问候”。这些命令不需要模型读取本机路径。使用“用文件回复，请列一份计划”（或 `Reply as file: ...`）、“用语音回复，介绍一下春天”（或 `Reply with voice: ...`）可指定本轮答复的格式；开启 `auto_voice_reply: true` 后发送语音会自动以语音回复。语音合成限 500 字符，准备失败时可回退到普通文本。发信结果不确定时不会再补发文本。

状态中的 media_sends 按类型统计出站结果。accepted 表示 Native 已提供确认，不保证手机收到。unknown 时保持原幂等键，仅查询回执，不自动重传。请先确认 Native 任务和手机实际结果，再决定如何处理。

当前官方 `wx-dev` 模拟器在提交原生表情时仍返回 `needs_review / unsupported_media`（桥接保守按 `unknown` 处理）。在真实 Linux x86-64 环境与 Agent WeChat Native 上，已端到端验证私聊纯文本、四类媒体入站、受控素材图片/文件/语音/本地准备原生表情出站，以及 `用文件回复` 和 `用语音回复`（TTS）。收藏 Saved ID 与群聊媒体仍建议在隔离账号上自行核验。

桥接在本轮完成后清理临时附件，异常强杀可能留下私有临时目录。Native、Hermes 自己的缓存、会话、日志和外部模型的保留策略相互独立。撤回只能在提交前再次拦截，无法召回已经上传或提交的内容。
