import asyncio
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import sdk_shim

sdk_shim.install()

from hermes_wechat.config import (  # noqa: E402
    BridgeError,
    FatalNativeError,
    Settings,
    TransientNativeError,
    endpoint,
)
from hermes_wechat.engine import Engine  # noqa: E402
from hermes_wechat.ledger import summary  # noqa: E402
from hermes_wechat.native import Native, cursor  # noqa: E402


def event(mid="m1", pos="1", chat="owner"):
    return {
        "kind": "message.committed",
        "cursor": pos,
        "createdAt": datetime.now(timezone.utc).isoformat(),
        "data": {"messageId": mid, "threadId": chat, "origin": "live", "direction": "incoming"},
    }


class Fixture:
    def __init__(self):
        self.events = []
        self.sent = []
        self.own = "robot"
        self.message_data = dict(
            id="m1",
            accountId="test",
            senderId="owner",
            threadId="owner",
            body="sensitive-text",
            direction="incoming",
            type=1,
        )
        self.result = dict(
            id="send1", accountId="test", destination="owner", state="accepted", serverId="8412"
        )
        self.timeout = False

    def permissions(self):
        pass

    def member(self, room, sender):
        return True

    def identity(self):
        return self.own

    def page(self, after=None):
        newest = int(self.events[-1]["cursor"]) if self.events else 0
        if after is None:
            return self.events[-1:], newest
        return [e for e in self.events if int(e["cursor"]) > after], newest

    def message(self, mid):
        return self.message_data

    def thread(self, chat):
        return dict(
            accountId="test",
            id=chat,
            peerId=chat,
            kind="group" if chat.endswith("@chatroom") else "direct",
        )

    def send(self, chat, text, key):
        self.sent.append((chat, text, key))
        if self.timeout:
            raise BridgeError("timeout")
        return self.result

    def receipt(self, key):
        return self.result


class DispatchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = Settings(
            self.root,
            "http://127.0.0.1:6174",
            "test",
            "owner",
            {"room@chatroom": ["bob"]},
            token_value="synthetic-token",
        )
        self.api = Fixture()
        self.calls = []
        await self.start()
        self.api.events = [event()]

    async def start(self):
        self.engine = Engine(self.cfg, self.api)
        await self.engine.start()
        self.db = self.engine.ledger
        self.addCleanup(self.db.close)

    async def answer(self, turn):
        self.calls.append(turn)
        await self.engine.reply(turn, "reply")

    async def run_turn(self):
        await self.engine.process(self.answer)

    async def test_first_connection_skips_history(self):
        self.db.close()
        self.cfg = Settings(
            self.root / "fresh", self.cfg.url, "test", "owner", {}, token_value="synthetic-token"
        )
        self.cfg.directory.mkdir(mode=0o700)
        await self.start()
        await self.run_turn()
        self.assertEqual(self.db.cursor, 1)
        self.assertFalse(self.calls)

    async def test_no_duplicate_after_restart_even_with_new_cursor(self):
        await self.run_turn()
        self.db.close()
        await self.start()
        self.api.events.append(event(pos="4"))
        await self.run_turn()
        self.assertEqual(len(self.api.sent), 1)
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(await self.engine.reply(self.calls[0], "again"))
        self.assertNotIn("sensitive-text", "".join(self.db.db.iterdump()))

    async def test_competing_consumer_denied(self):
        with self.assertRaises(BridgeError):
            await Engine(self.cfg, self.api).start()

    async def test_new_login_cannot_take_over(self):
        self.api.own = "changed"
        with self.assertRaises(BridgeError):
            await self.run_turn()
        self.db.close()
        with self.assertRaises(BridgeError):
            await self.start()

    async def test_skip_non_live_and_old(self):
        self.api.events[0]["data"]["origin"] = "catchup"
        old = event(pos="2")
        old["createdAt"] = "2000-01-01T00:00:00+00:00"
        self.api.events.append(old)
        await self.run_turn()
        self.assertFalse(self.calls)

    async def test_wrong_id_never_advances(self):
        self.api.message_data["accountId"] = "other"
        with self.assertRaises(BridgeError):
            await self.run_turn()
        self.assertEqual(self.db.cursor, 0)

    async def test_skip_untrusted_messages(self):
        for i, changes in enumerate(
            [
                {"senderId": "guest"},
                {"senderId": "robot"},
                {"body": "/update"},
                {"body": "  /approve"},
                {"type": 3},
                {"direction": "outgoing"},
                {"recall": {}},
            ],
            1,
        ):
            self.api.events = [event(pos=str(i))]
            original = self.api.message_data.copy()
            self.api.message_data.update(changes)
            await self.run_turn()
            self.api.message_data = original
        self.assertFalse(self.calls)
        self.assertFalse(self.api.sent)

    async def test_group_requires_exact_member_and_native_trigger(self):
        msg = self.api.message_data
        msg.update(threadId="room@chatroom", senderId="bob", body="@robot hi")
        self.api.events = [event(pos="1", chat=msg["threadId"])]
        await self.run_turn()
        self.assertFalse(self.calls)
        self.assertEqual(summary(self.db.path)["turns"], {})
        msg.update(
            senderId="mallory",
            mentions={"state": "known", "self": True, "all": False, "userIds": ["robot"]},
        )
        self.api.events = [event(pos="2", chat=msg["threadId"])]
        await self.run_turn()
        self.assertFalse(self.calls)
        msg.update(senderId="bob")
        self.api.events = [event(pos="3", chat=msg["threadId"])]
        self.api.result["destination"] = msg["threadId"]
        await self.run_turn()
        self.assertEqual(self.api.sent[0][0], "room@chatroom")
        msg.update(
            id="m2",
            mentions=None,
            type=49,
            appMessageType=57,
            quote={
                "state": "embedded",
                "serverId": "9999",
                "senderId": "robot",
                "direction": "outgoing",
            },
        )
        self.api.events = [event("m2", "4", msg["threadId"])]
        await self.run_turn()
        self.assertEqual(len(self.calls), 1)
        msg["quote"]["serverId"] = "8412"
        self.api.events = [event("m2", "5", msg["threadId"])]
        await self.run_turn()
        self.assertEqual(len(self.calls), 2)

    async def test_ambiguous_mentions_and_quotes_are_silent(self):
        room = "room@chatroom"
        msg = self.api.message_data
        msg.update(threadId=room, senderId="bob", body="do not send")
        for n, mentions in enumerate(
            [
                {"state": "known", "self": True, "all": True, "userIds": ["robot"]},
                {"state": "unknown", "self": True, "all": False, "userIds": ["robot"]},
                {"state": "known", "self": True, "all": False, "userIds": ["other"]},
                {"state": "known", "self": True},
            ],
            1,
        ):
            msg.update(mentions=mentions)
            self.api.events = [event(pos=str(n), chat=room)]
            await self.run_turn()
        self.assertFalse(self.calls)
        self.assertEqual(summary(self.db.path)["turns"], {})

    async def test_removed_member_is_rechecked_before_reply(self):
        room = "room@chatroom"
        self.api.message_data.update(
            threadId=room,
            senderId="bob",
            mentions={"state": "known", "self": True, "all": False, "userIds": ["robot"]},
        )
        self.api.events = [event(chat=room)]

        async def kicked(turn):
            self.api.member = lambda room, sender: False
            self.assertFalse(await self.engine.reply(turn, "suppressed"))

        await self.engine.process(kicked)
        self.assertFalse(self.api.sent)
        self.assertEqual(summary(self.db.path)["turns"], {"withheld": 1})

    async def test_recall_during_generation(self):
        async def recall(turn):
            self.api.message_data["recall"] = {"observedAt": "now"}
            self.assertFalse(await self.engine.reply(turn, "late"))

        await self.engine.process(recall)
        self.assertFalse(self.api.sent)

    async def test_interrupted_turn_is_not_reissued(self):
        async def interrupted(turn):
            raise asyncio.CancelledError()

        with self.assertRaises(asyncio.CancelledError):
            await self.engine.process(interrupted)
        self.db.close()
        await self.start()
        await self.run_turn()
        self.assertFalse(self.api.sent)
        self.assertFalse(self.calls)

    async def test_timeout_only_checks_receipt(self):
        self.api.timeout = True
        await self.run_turn()
        self.assertEqual(summary(self.db.path)["turns"], {"unknown": 1})
        self.db.close()
        await self.start()
        self.api.result["destination"] = "other"
        await self.engine.reconcile()
        self.assertEqual(len(self.db.unresolved()), 1)
        self.api.result["destination"] = "owner"
        await self.engine.reconcile()
        self.assertEqual(summary(self.db.path)["turns"], {"accepted": 1})
        self.assertEqual(len(self.api.sent), 1)

    async def test_queued_send_settles_by_reading_the_original_key(self):
        keys = []
        self.api.result["state"] = "queued"

        def lookup(key):
            keys.append(key)
            return dict(self.api.result, state="accepted")

        self.api.receipt = lookup
        await self.run_turn()
        self.assertEqual(keys, [self.api.sent[0][2]])
        self.assertEqual(len(self.api.sent), 1)
        self.assertEqual(summary(self.db.path)["turns"], {"accepted": 1})

    async def test_crash_while_sending_is_quarantined_on_reopen(self):
        turn = await self.engine.read("m1", "owner", datetime.now(timezone.utc).timestamp())
        self.assertTrue(self.db.advance(1, turn))
        self.assertTrue(self.db.transition(turn.key, "running", "sending"))
        self.db.close()
        await self.start()
        self.assertEqual(summary(self.db.path)["turns"], {"unknown": 1})
        await self.run_turn()
        self.assertFalse(self.api.sent)

    async def test_only_one_final(self):
        async def twice(turn):
            results = await asyncio.gather(
                self.engine.reply(turn, "a"), self.engine.reply(turn, "b")
            )
            self.assertEqual(sum(results), 1)

        await self.engine.process(twice)
        self.assertEqual(len(self.api.sent), 1)

    async def test_transient_poll_error_retries_and_recovers_while_fatal_halts(self):
        statuses = []

        async def on_status(status, reason):
            statuses.append((status, reason))

        calls = {"n": 0}
        orig_page = self.api.page

        def flaky_page(after=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise TransientNativeError("Native connection failure")
            self.engine.stopping = True
            return orig_page(after)

        self.api.page = flaky_page
        self.engine._sleep_interruptible = lambda s: asyncio.sleep(0)
        await self.engine.run(lambda t: asyncio.sleep(0), on_status=on_status)
        self.assertEqual([s for s, _ in statuses], ["retrying", "connected"])

        self.engine.stopping = False

        def expired_page(after=None):
            raise FatalNativeError("Native cursor expired (HTTP 410)")

        self.api.page = expired_page
        with self.assertRaises(FatalNativeError):
            await self.engine.run(lambda t: asyncio.sleep(0), on_status=on_status)

    async def test_dm_link_card_and_quoted_message_extracted(self):
        self.api.events = [event(mid="m_card", pos="1")]
        self.api.message_data = dict(
            id="m_card",
            accountId="test",
            senderId="owner",
            threadId="owner",
            direction="incoming",
            type=49,
            appMessageType=5,
            link={"title": "Weekly", "description": "Notes", "url": "https://example.org/w"},
            quote={
                "body": "Previous note",
                "senderId": "robot",
                "direction": "outgoing",
                "serverId": "77",
            },
        )
        seen = []

        async def dispatch(turn):
            seen.append(turn)

        await self.engine.process(dispatch)
        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0].link_card)
        self.assertIn("https://example.org/w", seen[0].text)
        self.assertEqual(seen[0].quote_text, "Previous note")
        self.assertTrue(seen[0].quote_is_own)
        self.assertEqual(seen[0].quote_server_id, "77")


class ValidationTests(unittest.TestCase):
    def test_endpoint(self):
        self.assertEqual(endpoint("http://127.0.0.1:6174"), ("127.0.0.1", 6174))
        for url in (
            "https://127.0.0.1:6174",
            "http://localhost:6174",
            "http://10.0.0.1:6174",
            "http://a@127.0.0.1:6174",
            "http://127.0.0.1:6174/x",
        ):
            with self.assertRaises(BridgeError):
                endpoint(url)

    def test_cursors(self):
        for value in (1, "-1", "01", "a", str(2**63)):
            with self.assertRaises(BridgeError):
                cursor(value)

    def test_bad_page_never_yields_partial_events(self):
        client = Native.__new__(Native)
        for items in ([event(), event()], [event(pos="2"), event()], []):
            client.request = lambda path: {"items": items, "nextCursor": "1"}
            with self.assertRaises(BridgeError):
                client.page(0)

    def test_settings(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            good = dict(
                url="http://127.0.0.1:6174",
                account="test",
                owner="owner",
            )
            root.chmod(0o755)
            with self.assertRaises(BridgeError):
                Settings.from_mapping(root, good, token="synthetic")
            root.chmod(0o700)
            cfg = Settings.from_mapping(root, good, token="synthetic")
            self.assertEqual(cfg.groups, {})
            self.assertEqual(cfg.token(), "synthetic")
            for changes in [
                dict(owner="*"),
                dict(groups={"room@chatroom": ["*"]}),
                dict(acl=[]),
                dict(poll_seconds=False),
                dict(token_file="/tmp/nope"),
            ]:
                with self.assertRaises(BridgeError):
                    Settings.from_mapping(root, {**good, **changes}, token="synthetic")
            with self.assertRaises(BridgeError):
                Settings.from_mapping(root, good, token="bad token!").token()
