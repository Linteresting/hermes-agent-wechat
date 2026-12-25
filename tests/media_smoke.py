"""Generated inputs for the loopback-only wx-dev integration suite."""

import io
import json
import math
import sqlite3
import struct
import wave
import zlib


def sample_wave():
    with io.BytesIO() as data:
        with wave.open(data, "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(
                b"".join(struct.pack("<h", int(4000 * math.sin(i * 0.14))) for i in range(16000))
            )
        return data.getvalue()


def sample_png():
    def chunk(kind, data):
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress((b"\x00" + b"\x12\x56\x99" * 64) * 64))
        + chunk(b"IEND", b"")
    )


def configure(home, endpoint):
    profile = home / "config.yaml"
    raw = json.loads(profile.read_text())
    raw["model"]["supports_vision"] = True
    raw["agent"]["image_input_mode"] = "native"
    raw["stt"] = {
        "enabled": True,
        "provider": "openai",
        "openai": {"base_url": endpoint, "model": "whisper-1"},
    }
    raw["tts"] = {
        "provider": "openai",
        "openai": {"base_url": endpoint, "model": "tts-1", "voice": "alloy"},
    }
    profile.write_text(json.dumps(raw))
    folder = home / "plugin-data" / "wechat-native" / "outbox"
    folder.mkdir(mode=0o700, parents=True)
    for name, body in [
        ("square.png", sample_png()),
        ("tone.wav", sample_wave()),
        ("note.txt", b"sample file"),
    ]:
        path = folder / name
        path.write_bytes(body)
        path.chmod(0o600)
    kinds = ["image", "file", "sticker", "voice"]
    extra = raw["platforms"]["wechat_native"]["extra"]
    extra["media"] = {
        "receive": kinds,
        "send": kinds,
        "tts": True,
        "groups": True,
        "library": {
            k: {"kind": k, "file": f}
            for k, f in zip(kinds, ["square.png", "note.txt", "square.png", "tone.wav"])
        },
    }
    extra["poll_seconds"] = 1
    profile.write_text(json.dumps(raw))


def exercise(control, api, calls, replies, state, wait_for):
    def counts():
        with sqlite3.connect(state.as_uri() + "?mode=ro", uri=True) as db:
            return dict(db.execute("SELECT state,count(*) FROM turns GROUP BY state"))

    def step(description, expected_type, **kw):
        before = counts().get("accepted", 0)
        previous = {m["id"] for m in replies("sim_mei")}
        print("MEDIA", description, flush=True)
        control(peer="sim_mei", **kw)
        wait_for(lambda: counts().get("accepted", 0) == before + 1)
        fresh = wait_for(lambda: [m for m in replies("sim_mei") if m["id"] not in previous])
        print("outgoing", [m["type"] for m in fresh], flush=True)
        assert len(fresh) == 1 and fresh[0]["type"] == expected_type, description
        return fresh[0]

    for kind in ["file", "image", "sticker", "voice"]:
        start = len(calls)
        msg = step("receive " + kind, 1, op="receive_media", kind=kind)
        assert msg["body"] == "synthetic-reply" and len(calls) == start + 1, kind
        user = next(m for m in reversed(calls[-1][0]) if m["role"] == "user")
        content = json.dumps(user, ensure_ascii=False)
        if kind in ("image", "sticker"):
            assert "data:image/" in content, kind
        elif kind == "file":
            assert "local AgentWechat simulator" in content
        else:
            assert "transcribed fixture" in content
    for kind, typ in [
        ("发送图片 image", 3),
        ("发送文件 file", 49),
        ("发送语音 voice", 34),
        ("用文件回复这一条", 49),
        ("用语音回复这一条", 34),
    ]:
        step(kind, typ, op="inbound", body=kind)
    # The upstream simulator does not implement the final sticker submission.
    # Never mistake the preparation for a confirmed delivery or retry that send.
    control("inbound", peer="sim_mei", body="发送表情包 sticker")
    wait_for(lambda: counts().get("unknown") == 1)
    with sqlite3.connect(state.as_uri() + "?mode=ro", uri=True) as db:
        (key,) = db.execute("SELECT key FROM media_intents WHERE kind='sticker'").fetchone()
    job = api("/personal/sends/by-idempotency-key?key=" + key)
    assert (
        job["kind"] == "sticker_send"
        and job["state"] == "needs_review"
        and job["reason"] == "unsupported_media"
    )
    print("PASS: media, unconfirmed sticker isolated", flush=True)


def group_media(control, calls, replies, wait_for, one, two, denied, original):
    before = len(replies(one))
    initial = len(calls)

    def inject(peer, reply, sender):
        opts = {} if reply is None else {"reply_to": str(reply)}
        control("receive_media", kind="image", peer=peer, sender=sender, **opts)

    # None of these may reach the model: untriggered, crossed room, member and room not granted.
    inject(one, None, "sim_mei")
    inject(two, original, "sim_mei")
    inject(two, original, "sim_daniel")
    inject(denied, original, "sim_mei")
    inject(one, original, "sim_mei")
    wait_for(lambda: len(replies(one)) == before + 1)
    assert len(calls) == initial + 1 and not replies(denied)
    user = next(m for m in reversed(calls[-1][0]) if m["role"] == "user")
    assert "data:image/" in json.dumps(user)
    print(
        "PASS: authorized group photo quote, no untriggered or cross-group attachment replies",
        flush=True,
    )
