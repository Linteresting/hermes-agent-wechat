"""The bridge holds only one active turn. All sends belong to an authorized event."""

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import datetime

from . import media
from .config import BridgeError, check, identifier
from .ledger import Ledger, digest
from .native import Native, cursor

log = logging.getLogger(__name__)


@dataclass(frozen=True, repr=False)
class Turn:
    key: str
    mid: str
    chat: str
    sender: str
    kind: str
    text: str
    created: float
    media_kind: str | None = None
    server_id: str | None = None


def timestamp(value):
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is not None:
            return dt.timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    raise BridgeError("invalid event time")


def fresh(cfg, created):
    return -30 <= time.time() - created <= cfg.max_age_seconds


def receipt_state(account, room, data):
    if not (
        isinstance(data, dict)
        and data.get("accountId") == account
        and isinstance(data.get("destination"), str)
        and digest(data["destination"]) == room
        and type(data.get("id")) is str
        and data["id"]
    ):
        return "unknown", None
    sid = data.get("serverId")
    if data.get("state") == "accepted":
        valid = (
            type(sid) is str
            and 0 < len(sid) <= 20
            and sid.isascii()
            and sid.isdecimal()
            and int(sid) > 0
        )
        return "accepted", sid if valid else None
    if data.get("state") == "failed" and not sid:
        return "failed", None
    return "unknown", None


class Engine:
    def __init__(self, cfg, api=None):
        self.cfg = cfg
        self.api = api or Native(cfg)
        self.ledger = None
        self.active = None
        self.stopping = False
        self._last_review = 0

    async def start(self):
        await asyncio.to_thread(self.api.permissions)
        self.own = await asyncio.to_thread(self.api.identity)
        _, newest = await asyncio.to_thread(self.api.page)
        self.ledger = Ledger(self.cfg, self.own, newest)

    async def reconcile(self):
        # A missing receipt never authorizes another POST.
        for seq, key, room in self.ledger.unresolved(self._last_review):
            self._last_review = seq
            if self.stopping:
                return
            data = await asyncio.to_thread(self.api.receipt, key)
            state, sid = self.verdict(key, room, data)
            if state != "unknown":
                self.ledger.transition(key, "unknown", state, sid)

    def verdict(self, key, room, data):
        intent = self.ledger.media_intent(key)
        if intent:
            if not media.matches_job(
                self.cfg.account, room, *intent, data
            ) or not self.ledger.bind_job(key, data["id"]):
                return "unknown", None
            return media.media_receipt(self.cfg.account, room, *intent, data)
        return receipt_state(self.cfg.account, room, data)

    async def read(self, mid, chat, created):
        if not fresh(self.cfg, created) or (chat != self.cfg.owner and chat not in self.cfg.groups):
            return None
        msg = await asyncio.to_thread(self.api.message, mid)
        if not msg or msg.get("recall") is not None:
            return None
        check(
            msg.get("id") == mid
            and msg.get("threadId") == chat
            and msg.get("accountId") == self.cfg.account,
            "message identity mismatch",
        )
        sender, text = msg.get("senderId"), msg.get("body")
        attachment = media.incoming_kind(msg)
        if attachment:
            if attachment not in self.cfg.media.receive or (
                chat != self.cfg.owner and not self.cfg.media.groups
            ):
                return None
            text = {
                "image": "请查看这张图片。",
                "file": "请查看这个附件。",
                "sticker": "请查看这个表情包。",
                "voice": "请根据这条语音回复。",
            }[attachment]
        if (
            msg.get("direction") != "incoming"
            or not identifier(sender)
            or sender == self.own
            or type(text) is not str
            or not text.strip()
            or len(text) > 8192
            or "\0" in text
            or text.lstrip().startswith(("/", "／"))
        ):
            return None
        quoted = msg.get("type") == 49 and msg.get("appMessageType") == 57
        if type(msg.get("type")) is not int or (msg["type"] != 1 and not quoted and not attachment):
            return None
        if chat == self.cfg.owner:
            if sender != chat:
                return None
            kind = "dm"
        else:
            if sender not in self.cfg.groups[chat]:
                return None
            mentions = msg.get("mentions")
            mentioned = (
                type(mentions) is dict
                and mentions.get("state") == "known"
                and mentions.get("self") is True
                and mentions.get("all") is False
                and type(mentions.get("userIds")) is list
                and self.own in mentions["userIds"]
            )
            if not mentioned:
                ref = msg.get("quote")
                if not (
                    (quoted or attachment in ("image", "voice", "sticker"))
                    and type(ref) is dict
                    and ref.get("state") in ("embedded", "missing")
                    and ref.get("senderId") == self.own
                    and ref.get("direction") == "outgoing"
                    and isinstance(ref.get("serverId"), str)
                    and self.ledger.our_reply(chat, ref["serverId"])
                ):
                    return None
            if not await asyncio.to_thread(self.api.member, chat, sender):
                return None
            kind = "group"
        thread = await asyncio.to_thread(self.api.thread, chat)
        if not thread or thread.get("deleted") is True:
            return None
        check(
            thread.get("accountId") == self.cfg.account
            and thread.get("id") == chat
            and thread.get("peerId") == chat
            and thread.get("kind") == ("direct" if kind == "dm" else "group"),
            "thread identity mismatch",
        )
        key = "hw-" + digest(self.cfg.account, self.own, mid)
        return Turn(key, mid, chat, sender, kind, text, created, attachment, msg.get("serverId"))

    async def process(self, dispatch):
        check(await asyncio.to_thread(self.api.identity) == self.own, "Native identity changed")
        items, _ = await asyncio.to_thread(self.api.page, self.ledger.cursor)
        for row in items:
            if self.stopping:
                return
            pos = cursor(row.get("cursor"))
            data = row["data"]
            for record in (row, data):
                check(
                    record.get("accountId", self.cfg.account) == self.cfg.account,
                    "Native event scope mismatch",
                )
            turn = None
            if (
                row["kind"] == "message.committed"
                and data.get("direction") == "incoming"
                and data.get("origin") == "live"
            ):
                mid, chat = data.get("messageId"), data.get("threadId")
                check(
                    type(mid) is str and mid and type(chat) is str and chat, "invalid message event"
                )
                turn = await self.read(mid, chat, timestamp(row.get("createdAt")))
            if self.stopping:
                return
            if not self.ledger.advance(pos, turn):
                continue
            self.active = turn
            self.ledger.beat("processing")
            try:
                await dispatch(turn)
            except (Exception, asyncio.CancelledError):
                self.ledger.transition(turn.key, "running", "interrupted")
                raise
            finally:
                self.active = None
                self.ledger.transition(turn.key, "running", "no_reply")
        self.ledger.beat("running")
        return len(items)

    async def valid(self, turn):
        if self.stopping or self.active is not turn:
            return False
        own = current = None
        try:
            own = await asyncio.to_thread(self.api.identity)
            current = await self.read(turn.mid, turn.chat, turn.created)
        except BridgeError:
            pass
        if (
            current != turn
            or own != self.own
            or self.stopping
            or self.active is not turn
            or not fresh(self.cfg, turn.created)
        ):
            self.ledger.transition(turn.key, "running", "withheld")
            return False
        return True

    async def receive(self, turn):
        check(
            self.active is turn and turn.media_kind in self.cfg.media.receive, "inactive media turn"
        )
        attachment = await asyncio.to_thread(media.download, self.api, turn)
        check(await self.valid(turn), "message changed during download")
        return attachment

    async def reply_asset(self, turn, kind, attachment):
        if (
            kind not in self.cfg.media.send
            or (turn.kind == "group" and not self.cfg.media.groups)
            or not await self.valid(turn)
        ):
            return False
        source = await asyncio.to_thread(media.prepare_source, self.api, turn, kind, attachment)
        if not await self.valid(turn):
            return False
        if not self.ledger.reserve_media(turn.key, kind, digest(source.get("sourceId"))):
            return False
        body = {"threadId": turn.chat, "kind": kind, **source}
        return await self._submit(
            turn, asyncio.to_thread(self.api.request, "/sends", body=body, key=turn.key)
        )

    async def reply(self, turn, text):
        if (
            type(text) is not str
            or not text.strip()
            or len(text.encode("utf-8")) > 4096
            or "\0" in text
            or not await self.valid(turn)
        ):
            return False
        if not self.ledger.transition(turn.key, "running", "sending"):
            return False
        return await self._submit(turn, asyncio.to_thread(self.api.send, turn.chat, text, turn.key))

    async def _submit(self, turn, call):
        # From this point even a timeout or cancellation is a possible submission.
        state, sid = "unknown", None
        try:
            submission = asyncio.create_task(call)
            try:
                response = await asyncio.shield(submission)
            except asyncio.CancelledError:
                # A thread may still be writing. Keep ownership until its bounded HTTP call ends.
                await asyncio.gather(submission, return_exceptions=True)
                raise
            state, sid = self.verdict(turn.key, digest(turn.chat), response)
            # Native normally queues a send. Give the receipt a short chance to settle
            # before reporting the final outcome to Hermes. There is still only one POST.
            for delay in (0.25, 0.5, 1.0):
                if state != "unknown" or self.stopping:
                    break
                await asyncio.sleep(delay)
                response = await asyncio.to_thread(self.api.receipt, turn.key)
                state, sid = self.verdict(turn.key, digest(turn.chat), response)
        except BridgeError:
            pass
        finally:
            self.ledger.transition(turn.key, "sending", state, sid)
        return state == "accepted"

    async def run(self, dispatch):
        retry, next_check = 1, 0
        while not self.stopping:
            try:
                count = await self.process(dispatch)
                if time.monotonic() >= next_check:
                    next_check = time.monotonic() + 30
                    await self.reconcile()
                retry = 1
                await asyncio.sleep(0 if count == 25 else self.cfg.poll_seconds)
            except BridgeError as exc:
                self.ledger.beat("degraded")
                log.warning("WeChat paused: %s", exc)
                await asyncio.sleep(retry)
                retry = min(60, retry * 2)
