"""Native media I/O. No paths or destinations supplied by messages or model output."""

import hashlib
import io
import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path

from .config import BridgeError, check, identifier, private_dir
from .ledger import digest
from .native import segment

VARIANTS = {
    "image": ("original", "standard", "best", "thumbnail"),
    "file": ("original", "normal", "best"),
    "voice": ("normal",),
    "sticker": ("original", "thumbnail"),
}
LABELS = {"图片": "image", "文件": "file", "表情包": "sticker", "表情": "sticker", "语音": "voice"}
TEXT_EXTS = {".txt", ".csv", ".json", ".md"}
IMAGE_MIMES = {"image/jpeg", "image/png", "image/gif", "image/webp"}


@dataclass(frozen=True, repr=False)
class Attachment:
    kind: str
    name: str
    data: bytes
    mime: str = "application/octet-stream"


def incoming_kind(msg):
    value = msg.get("type")
    if type(value) is not int:
        return None
    if value == 49 and type(msg.get("appMessageType")) is int and msg["appMessageType"] in (6, 130):
        return "file"
    return {3: "image", 34: "voice", 47: "sticker"}.get(value)


def wait_job(api, job, kind, *, asset=None, source=None):
    jid = job.get("id")
    check(identifier(jid), "invalid media job ID")
    deadline = time.monotonic() + 25
    while True:
        check(
            job.get("id") == jid
            and job.get("accountId") == api.cfg.account
            and job.get("kind") == kind
            and (asset is None or job.get("assetId") == asset)
            and (source is None or job.get("sourceId") == source),
            "media job identity mismatch",
        )
        if job.get("state") == "available" and job.get("phase") == "completed":
            return job
        check(
            job.get("state") in ("queued", "running") and time.monotonic() < deadline,
            "media preparation unavailable",
        )
        time.sleep(0.35)
        job = api.request("/media-jobs/" + segment(jid))


def select_asset(rows, account, mid, kind, limit):
    check(type(rows) is list and 0 < len(rows) <= 12, "media list unavailable")
    candidates = {}
    ids = set()
    for row in rows:
        check(
            type(row) is dict
            and row.get("accountId") == account
            and row.get("messageId") == mid
            and identifier(row.get("id"))
            and row["id"] not in ids,
            "media identity mismatch",
        )
        ids.add(row["id"])
        variant = row.get("variant")
        if (
            row.get("kind") != kind
            or variant not in VARIANTS[kind]
            or row.get("state") not in ("pending", "available")
        ):
            continue
        size = row.get("advertisedByteLength")
        if size is not None and (type(size) is not int or not 0 < size <= limit):
            continue
        check(variant not in candidates, "ambiguous media variant")
        candidates[variant] = row
    for v in VARIANTS[kind]:
        if v in candidates:
            return candidates[v]
    raise BridgeError("no eligible media variant")


def image_preview(data, mime, limit):
    # Decode only a bounded first frame. Keep original animations for outbound stickers.
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "WEBP", "GIF"]) as img:
            check(
                img.width * img.height <= 16_000_000 and Image.MIME.get(img.format) == mime,
                "image format or dimensions rejected",
            )
            img.thumbnail((2048, 2048))
            preview = ImageOps.exif_transpose(img.convert("RGB"))
            preview.info.clear()
            buf = io.BytesIO()
            preview.save(buf, format="JPEG", quality=88)
            check(0 < buf.tell() <= limit, "preview too large")
            return buf.getvalue()
    except (ValueError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise BridgeError("invalid media image") from exc


def download(api, turn):
    kind, mid = turn.media_kind, turn.mid
    limit = api.cfg.media.max_bytes
    prefix = "/messages/" + segment(mid)
    item = select_asset(
        api.request(prefix + "/media").get("items"), api.cfg.account, mid, kind, limit
    )
    aid, variant = item["id"], item["variant"]
    if item["state"] == "pending":
        jid = item.get("jobId")
        if jid is None:
            job = api.request(
                prefix + "/media-transfers",
                body={"messageId": mid, "assetId": aid, "quality": variant},
            )
        else:
            check(identifier(jid), "invalid download ID")
            job = api.request("/media-jobs/" + segment(jid))
            check(job.get("id") == jid, "download job changed")
        wait_job(api, job, "download", asset=aid)
        item = select_asset(
            [api.request("/media/" + segment(aid))], api.cfg.account, mid, kind, limit
        )
    path = "/media/" + segment(aid) + "/content"
    size = item.get("byteLength")
    fingerprint = item.get("sha256")
    check(
        item.get("state") == "available"
        and item["id"] == aid
        and item["variant"] == variant
        and type(size) is int
        and 0 < size <= limit
        and item.get("contentUrl") == api.base + path
        and type(fingerprint) is str
        and re.fullmatch("[0-9a-f]{64}", fingerprint),
        "invalid media metadata",
    )
    preview = kind == "sticker" and item.get("contentType") == "image/x-wxgf"
    data, mime, etag, source = api.request(
        path + ("?representation=preview" if preview else ""), limit=limit
    )
    sha = hashlib.sha256(data).hexdigest()
    if preview:
        check(source == fingerprint and etag == '"' + sha + '"', "sticker preview mismatch")
    else:
        check(
            len(data) == size and sha == fingerprint and mime == item.get("contentType"),
            "media content mismatch",
        )
    if kind in ("image", "sticker"):
        check(mime in IMAGE_MIMES, "unsupported image")
        return Attachment(kind, "image.jpg", image_preview(data, mime, limit), "image/jpeg")
    if kind == "voice":
        check(
            mime in ("audio/wav", "audio/x-wav") and data[:4] == b"RIFF" and data[8:12] == b"WAVE",
            "Native normalized WAV required",
        )
        return Attachment(kind, "voice.wav", data, "audio/wav")
    # Do not expose user-controlled names, HTML, executables or archive contents to the model.
    name = item.get("filename")
    ext = Path(name).suffix.lower() if type(name) is str else ""
    if ext in TEXT_EXTS:
        return Attachment(kind, "attachment" + ext, data, "text/plain")
    if ext == ".pdf" and data.startswith(b"%PDF-"):
        return Attachment(kind, "attachment.pdf", data, "application/pdf")
    return Attachment(kind, "attachment.bin", data)


def read_file(root, name, limit, *, require_private_mode=True, require_private_dir=True):
    if require_private_dir:
        private_dir(root)
    else:
        check(root.is_absolute() and root.resolve() == root, "expected an absolute directory")
    check(
        type(name) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,126}", name),
        "invalid filename",
    )
    dfd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
    finally:
        os.close(dfd)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(fd)
        check(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
            and info.st_nlink == 1
            and (not require_private_mode or not info.st_mode & 0o077)
            and 0 < info.st_size <= limit,
            "invalid private file",
        )
        data = f.read(limit + 1)
        check(len(data) == info.st_size, "file changed during read")
        return data


def requested_format(turn, options):
    if turn.kind == "group" and not options.groups:
        return None
    if turn.media_kind == "voice":
        if options.auto_voice_reply and options.tts and "voice" in options.send:
            return "voice"
        return None
    if turn.media_kind:
        return None
    text = turn.text.strip()
    # Only reached after Native mention / own-quote and membership validation.
    if turn.kind == "group":
        text = re.sub(r"^@[^\n\u2005]{1,96}\u2005\s*", "", text, count=1)
    lower = text.lower()
    if (
        options.tts
        and "voice" in options.send
        and (text.startswith("用语音回复") or lower.startswith("reply with voice"))
    ):
        return "voice"
    if "file" in options.send and (
        text.startswith("用文件回复") or lower.startswith("reply as file")
    ):
        return "file"
    return None


def library_command(turn):
    if turn.kind != "dm" or turn.media_kind:
        return None
    match = re.fullmatch(r"发送?(图片|文件|表情包|表情|语音)\s+([\w-]{1,48})", turn.text.strip())
    return (LABELS[match[1]], match[2]) if match else None


def library_item(cfg, kind, alias):
    item = cfg.media.library.get(alias)
    check(item and item["kind"] == kind and kind in cfg.media.send, "media alias unavailable")
    if "saved" in item:
        return {"kind": "saved", "stickerId": item["saved"]}
    if cfg.outbox is not None:
        root = cfg.outbox
    else:
        root = Path(os.environ.get("HERMES_WECHAT_OUTBOX", cfg.directory / "outbox"))
    return Attachment(kind, item["file"], read_file(root, item["file"], cfg.media.max_bytes))


def check_library(cfg):
    for alias, entry in cfg.media.library.items():
        library_item(cfg, entry["kind"], alias)


def synthesize(cfg, text, *, media_service):
    check(cfg.media.tts and len(text) <= 500, "TTS disabled or response too long")
    check(media_service is not None, "TTS service unavailable")
    try:
        audio = media_service.synthesize(text)
    except Exception as exc:  # noqa: BLE001 - SDK backends raise provider/runtime errors
        raise BridgeError("TTS synthesis failed") from exc
    paths = getattr(audio, "paths", None)
    check(
        isinstance(paths, (tuple, list)) and len(paths) == 1 and type(paths[0]) is str,
        "TTS did not return one audio file",
    )
    path = Path(paths[0]).resolve()
    data = read_file(
        path.parent,
        path.name,
        cfg.media.max_bytes,
        require_private_mode=False,
        require_private_dir=False,
    )
    return Attachment("voice", path.name, data)


def prepare_source(api, turn, kind, attachment):
    if isinstance(attachment, dict):
        check(kind == "sticker" and attachment.get("kind") == "saved", "invalid sticker selection")
        return {"source": attachment}
    check(attachment.kind == kind, "media kind changed")
    source = api.upload(attachment.name, attachment.data)
    if kind == "sticker":
        job = api.request(
            "/sticker-preparations",
            body={"sourceId": source, "fit": True},
            key=turn.key + "-prepare",
        )
        ready = wait_job(api, job, "sticker_prepare", source=source)
        result = ready.get("result")
        check(
            isinstance(result, dict)
            and result.get("id") == ready["id"]
            and result.get("sourceId") == source,
            "invalid sticker preparation",
        )
        return {"source": {"kind": "prepared", "preparationId": ready["id"]}}
    return {"sourceId": source}


def matches_job(account, room, kind, source_hash, job):
    return (
        isinstance(job, dict)
        and job.get("accountId") == account
        and identifier(job.get("id"))
        and digest(job.get("threadId")) == room
        and job.get("kind") == ("sticker_send" if kind == "sticker" else "send")
        and (kind == "sticker" or digest(job.get("sourceId")) == source_hash)
    )


def media_receipt(account, room, kind, source_hash, job):
    if not matches_job(account, room, kind, source_hash, job):
        return "unknown", None
    result = job.get("result")
    if job.get("phase") != "completed" or not isinstance(result, dict):
        return "unknown", None
    sid = job.get("serverMessageId")
    if kind == "sticker":
        asset = result.get("sticker")
        if not (
            job.get("state") == "available"
            and result.get("serverAcceptance") == "accepted"
            and result.get("profileWriteback") == "complete"
            and isinstance(asset, dict)
            and asset.get("accountId") == account
            and asset.get("kind") == "sticker"
            and result.get("messageId")
            and asset.get("messageId") == result["messageId"]
        ):
            return "unknown", None
        if not result.get("serverMessageId") or sid not in (None, result["serverMessageId"]):
            return "unknown", None
        sid = result.get("serverMessageId")
    elif job.get("state") != "accepted":
        return "unknown", None
    if kind == "voice":
        chunks = result.get("chunks")
        if not (
            type(chunks) is list
            and chunks
            and all(
                isinstance(row, dict)
                and type(row.get("index")) is int
                and row.get("index") == i
                and row.get("state") == "accepted"
                for i, row in enumerate(chunks)
            )
        ):
            return "unknown", None
    if not isinstance(sid, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", sid):
        return "unknown", None
    return "accepted", sid
