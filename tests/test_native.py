import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import sdk_shim

sdk_shim.install()

from hermes_wechat.config import BridgeError  # noqa: E402
from hermes_wechat.native import Native  # noqa: E402


class DirectoryChecks(unittest.TestCase):
    def setUp(self):
        self.client = Native.__new__(Native)
        self.client.cfg = SimpleNamespace(account="demo")

    def test_token_scope(self):
        grant = dict(kind="scoped", accounts=["demo"], scopes=["read", "send"])
        self.client.request = Mock(return_value={"auth": grant})
        self.client.permissions()
        for variant in [
            dict(accounts=["*"]),
            dict(accounts=["other"]),
            dict(kind="owner"),
            dict(scopes=["read"]),
            dict(scopes=["read", "send", "admin"]),
        ]:
            self.client.request = Mock(return_value={"auth": dict(grant, **variant)})
            with self.assertRaises(BridgeError):
                self.client.permissions()

    def test_membership_is_bound_to_user_and_room(self):
        room = "one@chatroom"
        group = dict(id=room, roomId=room, isInGroup=True)
        result = dict(
            groupId=room, username="bob", state="present", member=dict(id="bob", username="bob")
        )
        for changes in [
            {},
            dict(groupId="two@chatroom"),
            dict(username="sam"),
            dict(member=None),
            dict(state="unconfirmed"),
            dict(member=dict(id="bob", username="sam")),
        ]:
            self.client.request = Mock(side_effect=[group, dict(result, **changes)])
            self.assertEqual(self.client.member(room, "bob"), not changes)
        self.client.request = Mock(return_value=dict(group, isInGroup=None))
        self.assertFalse(self.client.member(room, "bob"))

    def test_search_redacts_unrelated_content(self):
        thread = dict(
            accountId="demo",
            id="bob",
            peerId="bob",
            kind="direct",
            displayName="Bob",
            snippet="private conversation",
        )
        self.client.request = Mock(
            return_value=dict(
                items=[
                    thread,
                    dict(thread, accountId="other"),
                    dict(thread, deleted=True),
                    dict(thread, kind="group"),
                ],
                nextCursor="x",
            )
        )
        result = self.client.lookup("Bob & Sam", "direct")
        self.assertEqual(result, {"matches": [{"id": "bob", "name": "Bob"}], "more": True})
        self.assertIn("Bob+%26+Sam", self.client.request.call_args.args[0])
