"""Hermes Gateway adapter. Only a final from the active, verified event may send."""

import asyncio
import logging
from copy import copy

from gateway.config import Platform
from gateway.platforms.base import BasePlatformAdapter, SendResult
from gateway.platforms.event import MessageEvent, MessageType

from . import PLATFORM
from .config import Settings, check
from .engine import Engine
from .ledger import digest

log = logging.getLogger(__name__)


class WeChatAdapter(BasePlatformAdapter):
    def __init__(self, config):
        self.settings = cfg = Settings.load(config.extra["bridge_config"])
        config = copy(config)
        config.extra = dict(
            config.extra,
            allow_from=[cfg.owner],
            group_allow_from=sorted({u for members in cfg.groups.values() for u in members}),
        )
        super().__init__(config=config, platform=Platform(PLATFORM))
        self.engine = self.worker = self.pending = self.submitting = None

    def toolsets_for_source(self, source):
        return ["no_mcp"]

    async def connect(self, *, is_reconnect=False):
        check(self.worker is None, "consumer still active")
        check(
            callable(getattr(BasePlatformAdapter, "send_final_ledgered", None)),
            "unsupported Hermes final delivery API",
        )
        self.engine = Engine(self.settings)
        await self.engine.start()
        self._mark_connected()
        self.worker = asyncio.create_task(self._consume())
        return True

    async def _consume(self):
        try:
            await self.engine.run(self._dispatch)
        except Exception as exc:  # noqa: BLE001 - report fatal background failures without payloads
            log.error("WeChat consumer halted (%s)", type(exc).__name__)
            self.engine.ledger.beat("halted")
            self._set_fatal_error("bridge_stopped", "Inspect the bridge ledger", retryable=False)
            await self._notify_fatal_error()

    async def cancel_background_tasks(self):
        if self.engine:
            self.engine.stopping = True
        if self.worker and self.worker is not asyncio.current_task():
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
        if self.submitting and self.submitting is not asyncio.current_task():
            await asyncio.gather(self.submitting, return_exceptions=True)
        await super().cancel_background_tasks()

    async def disconnect(self):
        await self.cancel_background_tasks()
        if self.engine and self.engine.ledger:
            self.engine.ledger.beat("stopped")
            self.engine.ledger.close()
        self.worker = self.engine = None
        self._mark_disconnected()

    async def _dispatch(self, turn):
        # Even if a user disables per-user group sessions, do not share members' sessions.
        chat = digest(self.settings.account, self.engine.own, turn.kind, turn.chat, turn.sender)
        source = self.build_source(
            chat_id=chat, chat_type=turn.kind, user_id=turn.sender, message_id=turn.key
        )
        check(
            not source.is_bot and not source.profile_route_rejected,
            "Hermes rejected the incoming route",
        )
        event = MessageEvent(
            text=turn.text,
            message_type=MessageType.TEXT,
            source=source,
            message_id=turn.key,
            user_id=turn.sender,
            allow_gateway_control=False,
        )
        done = asyncio.Event()
        self.pending = (turn, event, chat, done)
        self.submitting = None
        try:
            await self.handle_message(event)
            if getattr(event, "_gateway_accepted", True):
                await asyncio.wait_for(done.wait(), timeout=300)
        finally:
            self.pending = None

    async def on_processing_complete(self, event, outcome):
        if self.pending and self.pending[1] is event:
            self.pending[3].set()

    async def get_chat_info(self, chat_id):
        kind = self.pending[0].kind if self.pending and self.pending[2] == chat_id else "dm"
        return {"name": "WeChat", "type": kind}

    async def send(self, chat_id, content, reply_to=None, metadata=None):
        # No proactive, interim, fallback or replay lane. The original event must be present.
        return SendResult(success=False, retryable=False, error="Active final reply required")

    async def ledger_attempted_final(self, event, session_key, response, *, error):
        return False

    async def send_final_ledgered(
        self, event, session_key, text_content, metadata, *, reply_to, is_ephemeral_response=False
    ):
        ok = False
        if (
            self.pending
            and self.pending[1] is event
            and not is_ephemeral_response
            and not self.submitting
        ):
            turn, _, chat, _ = self.pending
            source = event.source
            if (
                source.platform == self.platform
                and source.user_id == turn.sender
                and source.chat_id == chat
                and source.chat_type == turn.kind
                and event.message_id == source.message_id == turn.key
            ):
                self.submitting = asyncio.create_task(self.engine.reply(turn, text_content))
                try:
                    ok = await self.submitting
                finally:
                    self.submitting = None
        return SendResult(
            success=ok, retryable=False, error=None if ok else "No confirmed Native submission"
        ), self
