"""Media stays opt-in, account-bound and limited to one final response."""

import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import sdk_shim

sdk_shim.install()

from test_engine import Fixture, event  # noqa: E402

from hermes_wechat.config import KINDS, BridgeError, MediaOptions, Settings  # noqa: E402
from hermes_wechat.engine import Engine  # noqa: E402
from hermes_wechat.ledger import digest, summary  # noqa: E402
from hermes_wechat.media import (  # noqa: E402
    Attachment,
    download,
    incoming_kind,
    library_command,
    library_item,
    media_receipt,
    prepare_source,
    read_file,
    requested_format,
    select_asset,
    synthesize,
)
from hermes_wechat.native import Native  # noqa: E402


def asset(**changes):
    row = dict(
        accountId="acct",
        messageId="mid",
        id="asset",
        kind="file",
        variant="original",
        state="available",
        contentType="application/octet-stream",
        byteLength=3,
        contentUrl="/v1/accounts/acct/media/asset/content",
        filename="../../private.txt",
        sha256=hashlib.sha256(b"abc").hexdigest(),
    )
    return {**row, **changes}


class MediaTests(unittest.TestCase):
    def test_kinds(self):
        for typ, kind in [(3, "image"), (34, "voice"), (47, "sticker"), (43, None), ("3", None)]:
            self.assertEqual(incoming_kind(dict(type=typ)), kind)
        for sub in (6, 130, 74, 131, 57, 19):
            self.assertEqual(
                incoming_kind(dict(type=49, appMessageType=sub)),
                "file" if sub in (6, 130) else None,
            )

    def test_opt_in(self):
        self.assertFalse(MediaOptions.parse({}).send)
        for raw in (
            {"send": ["image", "image"]},
            {"receive": ["video"]},
            {"groups": 1},
            {"max_bytes": True},
            {"max_bytes": 100000000},
            {"tts": True},
            {"library": {"foo": {"kind": "file", "file": "note.txt"}}},
            {"send": ["file"], "library": {"k": {"kind": "file", "file": "../key"}}},
            {"send": ["sticker"], "library": {"k": {"kind": "sticker", "saved": "unknown"}}},
        ):
            with self.assertRaises(BridgeError):
                MediaOptions.parse(raw)

    def test_mediatoken(self):
        c = Native.__new__(Native)
        c.cfg = NS(account="acct", media=MediaOptions(receive=KINDS))
        scopes = ["send", "read"]
        c.request = Mock(
            return_value={"auth": {"kind": "scoped", "accounts": ["acct"], "scopes": scopes}}
        )
        with self.assertRaises(BridgeError):
            c.permissions()
        scopes.append("media")
        c.permissions()
        scopes.append("admin")
        with self.assertRaises(BridgeError):
            c.permissions()

    def test_local_sticker_preparation_needs_media_scope(self):
        opts = MediaOptions.parse(
            {"send": ["sticker"], "library": {"happy": {"kind": "sticker", "file": "happy.gif"}}}
        )
        self.assertTrue(opts.needs_media)
        self.assertFalse(MediaOptions(send=("image", "file", "voice")).needs_media)

    def test_private_outbox(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            good = root / "good.txt"
            good.write_bytes(b"abc")
            good.chmod(0o600)
            (root / "link.txt").symlink_to(good)
            self.assertEqual(read_file(root, "good.txt", 3), b"abc")
            for name, limit in [
                ("../key", 8),
                ("link.txt", 8),
                ("good.txt", 2),
                ("/etc/passwd", 4096),
            ]:
                with self.assertRaises((BridgeError, OSError)):
                    read_file(root, name, limit)
            good.chmod(0o644)
            with self.assertRaises(BridgeError):
                read_file(root, "good.txt", 3)

    def test_owner_only_alias(self):
        turn = NS(text="发送表情包 开心", kind="dm", media_kind=None)
        self.assertEqual(library_command(turn), ("sticker", "开心"))
        turn.kind = "group"
        self.assertIsNone(library_command(turn))
        turn.kind = "dm"
        turn.text = "发送图片 ../../other"
        self.assertIsNone(library_command(turn))
        cfg = NS(media=MediaOptions(send=KINDS))
        with self.assertRaises(BridgeError):
            library_item(cfg, "image", "missing")

    def test_format(self):
        turn = NS(text="用语音回复我", kind="dm", media_kind=None)
        opts = MediaOptions(send=KINDS, tts=True)
        self.assertEqual(requested_format(turn, opts), "voice")
        turn.text = "Reply with voice: hello"
        self.assertEqual(requested_format(turn, opts), "voice")
        turn.kind = "group"
        self.assertIsNone(requested_format(turn, opts))
        turn.kind = "dm"
        turn.text = "用文件回复问题"
        self.assertEqual(requested_format(turn, opts), "file")
        turn.text = "Reply as file: report"
        self.assertEqual(requested_format(turn, opts), "file")
        turn.media_kind = "file"
        self.assertIsNone(requested_format(turn, opts))
        # Opt-in auto_voice_reply replies with voice when inbound is voice
        turn.media_kind = "voice"
        self.assertIsNone(requested_format(turn, opts))
        auto_opts = MediaOptions(send=KINDS, tts=True, auto_voice_reply=True)
        self.assertEqual(requested_format(turn, auto_opts), "voice")

    def test_foreign_asset_and_size_refused(self):
        for rows in [
            [asset(accountId="other")],
            [asset(messageId="other")],
            [asset(advertisedByteLength=33)],
            [asset(id="..")],
            [asset(), asset()],
        ]:
            with self.assertRaises(BridgeError):
                select_asset(rows, "acct", "mid", "file", 32)

    def client(self, *responses):
        return NS(
            cfg=NS(account="acct", media=MediaOptions(receive=KINDS)),
            base="/v1/accounts/acct",
            request=Mock(side_effect=responses),
        )

    def test_content_integrity_and_path(self):
        for change in [
            dict(sha256="0" * 64),
            dict(byteLength=5),
            dict(contentUrl="https://example.invalid"),
            dict(contentType="application/zip"),
        ]:
            c = self.client(
                {"items": [asset(**change)]}, (b"abc", "application/octet-stream", None, None)
            )
            with self.assertRaises(BridgeError):
                download(c, NS(mid="mid", media_kind="file"))
            if "contentUrl" in change:
                self.assertEqual(c.request.call_count, 1)

    def test_transfer(self):
        ready = dict(
            id="transfer",
            accountId="acct",
            assetId="asset",
            kind="download",
            state="available",
            phase="completed",
        )
        for changed in (False, True):
            c = self.client(
                {"items": [asset(state="pending")]},
                ready,
                asset(messageId="other" if changed else "mid"),
                (b"abc", "application/octet-stream", None, None),
            )
            if changed:
                with self.assertRaises(BridgeError):
                    download(c, NS(mid="mid", media_kind="file"))
            else:
                result = download(c, NS(mid="mid", media_kind="file"))
                self.assertEqual(result.name, "attachment.txt")
                self.assertEqual(result.data, b"abc")
                self.assertEqual(c.request.call_args_list[1].kwargs["body"]["assetId"], "asset")

    def test_sticker_preparation_never_counts_as_a_send(self):
        c = self.client(
            dict(
                id="prep",
                kind="sticker_prepare",
                accountId="acct",
                sourceId="src",
                phase="completed",
                state="available",
                result=dict(id="prep", sourceId="src"),
            )
        )
        c.upload = Mock(return_value="src")
        item = Attachment("sticker", "square.png", b"fixture")
        self.assertEqual(
            prepare_source(c, NS(key="k"), "sticker", item),
            {"source": {"kind": "prepared", "preparationId": "prep"}},
        )
        self.assertEqual(c.request.call_count, 1)
        self.assertEqual(c.request.call_args.kwargs["key"], "k-prepare")

    def test_sticker_confirmation_requires_profile_writeback(self):
        result = dict(
            serverAcceptance="accepted",
            profileWriteback="complete",
            messageId="m",
            serverMessageId="42",
            sticker=dict(kind="sticker", accountId="acct", messageId="m"),
        )
        job = dict(
            accountId="acct",
            threadId="chat",
            kind="sticker_send",
            id="id",
            state="available",
            phase="completed",
            result=result,
        )

        def receipt():
            return media_receipt("acct", digest("chat"), "sticker", digest(None), job)

        self.assertEqual(receipt(), ("accepted", "42"))
        for k, v in [
            ("sticker", {}),
            ("profileWriteback", "pending"),
            ("serverAcceptance", "unknown"),
        ]:
            job["result"] = {**result, k: v}
            self.assertEqual(receipt(), ("unknown", None))

    def test_voice_receipts(self):
        job = dict(
            accountId="acct",
            threadId="chat",
            kind="send",
            sourceId="src",
            serverMessageId="43",
            id="id",
            state="accepted",
            phase="completed",
            result={"chunks": [{"index": 0, "state": "accepted"}]},
        )

        def receipt(**changes):
            return media_receipt(
                "acct", digest("chat"), "voice", digest("src"), {**job, **changes}
            )[0]

        self.assertEqual(receipt(), "accepted")
        for changes in [
            dict(sourceId="unknown"),
            dict(threadId="other"),
            dict(accountId="other"),
            dict(result={}),
            dict(result={"chunks": [{"index": 0, "state": "unknown"}]}),
        ]:
            self.assertEqual(receipt(**changes), "unknown")

    def test_synthesize_uses_sdk_media_service(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            root.chmod(0o700)
            cfg = Settings(
                root,
                "http://127.0.0.1:6174",
                "test",
                "owner",
                media=MediaOptions(send=("voice",), tts=True),
                token_value="synthetic",
            )
            out = root / "answer.mp3"
            out.write_bytes(b"ID3fake-mp3")
            out.chmod(0o644)

            class FakeMedia:
                def __init__(self):
                    self.called_with = None

                def synthesize(self, text):
                    self.called_with = text
                    return NS(paths=(str(out),), provider="edge", voice_compatible=True)

            media_service = FakeMedia()
            item = synthesize(cfg, "你好，圣诞快乐", media_service=media_service)
            self.assertEqual(media_service.called_with, "你好，圣诞快乐")
            self.assertEqual(item.kind, "voice")
            self.assertEqual(item.name, "answer.mp3")
            self.assertEqual(item.data, b"ID3fake-mp3")


class MediaTurns(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cfg = Settings(
            Path(folder.name),
            "http://127.0.0.1:6174",
            "test",
            "owner",
            {"room@chatroom": ["bob"]},
            media=MediaOptions(KINDS, KINDS),
            token_value="synthetic-token",
        )
        self.api = Fixture()
        self.api.upload = Mock(return_value="source")
        self.api.request = Mock(side_effect=BridgeError("timeout"))
        self.engine = Engine(self.cfg, self.api)
        await self.engine.start()
        self.addCleanup(self.engine.ledger.close)
        self.api.events = [event()]

    async def test_denied_sender_and_group_never_download(self):
        self.api.message_data.update(type=3, body=None, senderId="other")
        await self.engine.process(lambda t: self.fail("unexpected dispatch"))
        self.api.events = [event(chat="room@chatroom", pos="2")]
        self.api.message_data.update(
            senderId="bob",
            threadId="room@chatroom",
            mentions={"state": "known", "self": True, "userIds": ["robot"], "all": False},
        )
        await self.engine.process(lambda t: self.fail("unexpected group dispatch"))
        self.api.request.assert_not_called()

    async def test_recall_during_upload(self):
        def upload(*args):
            self.api.message_data["recall"] = {}
            return "source"

        self.api.upload.side_effect = upload

        async def dispatch(t):
            self.assertFalse(
                await self.engine.reply_asset(t, "file", Attachment("file", "a.txt", b"x"))
            )

        await self.engine.process(dispatch)
        self.api.request.assert_not_called()
        self.assertEqual(summary(self.engine.ledger.path)["turns"], {"withheld": 1})

    async def test_sticker_send_is_bound_to_the_original_job(self):
        self.api.request = Mock(
            return_value=dict(
                id="sticker_job",
                threadId="owner",
                accountId="test",
                kind="sticker_send",
                phase="submitting",
                state="running",
            )
        )
        result = dict(
            messageId="message",
            serverMessageId="772",
            serverAcceptance="accepted",
            profileWriteback="complete",
            sticker=dict(kind="sticker", accountId="test", messageId="message"),
        )
        self.api.result = dict(
            self.api.request.return_value, phase="completed", state="available", result=result
        )

        async def send(turn):
            self.assertTrue(
                await self.engine.reply_asset(
                    turn, "sticker", {"kind": "saved", "stickerId": "a" * 32}
                )
            )
            switched = dict(self.api.result, id="another_job")
            self.assertEqual(
                self.engine.verdict(turn.key, digest("owner"), switched), ("unknown", None)
            )

        await self.engine.process(send)
        self.api.request.assert_called_once()
        self.assertEqual(
            summary(self.engine.ledger.path)["media_sends"], {"sticker": {"accepted": 1}}
        )

    async def test_timeout_survives_restart_no_text_resend(self):
        async def dispatch(t):
            self.assertFalse(
                await self.engine.reply_asset(t, "file", Attachment("file", "a.txt", b"x"))
            )
            self.assertFalse(await self.engine.reply(t, "fallback"))

        await self.engine.process(dispatch)
        self.api.request.assert_called_once()
        self.engine.ledger.close()
        recovered = Engine(self.cfg, self.api)
        await recovered.start()
        self.addCleanup(recovered.ledger.close)
        self.api.result.update(
            id="job",
            kind="send",
            threadId="owner",
            sourceId="wrong",
            state="accepted",
            phase="completed",
            result={},
            serverMessageId="99",
        )
        await recovered.reconcile()
        self.assertEqual(summary(recovered.ledger.path)["turns"], {"unknown": 1})
        self.api.result["sourceId"] = "source"
        await recovered.reconcile()
        self.assertEqual(summary(recovered.ledger.path)["turns"], {"accepted": 1})
        self.assertFalse(self.api.sent)
        self.api.request.assert_called_once()
