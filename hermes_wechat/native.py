"""Small, bounded HTTP client for Agent WeChat Native. Never retries a POST."""

import http.client
import json
import re
from urllib.parse import quote

from .config import BridgeError, check, endpoint, unique


def segment(value):
    check(
        type(value) is str
        and 0 < len(value) <= 1024
        and value not in (".", "..")
        and not any(ord(c) < 32 for c in value),
        "invalid Native ID",
    )
    return quote(value, safe="")


def cursor(value):
    check(
        type(value) is str and re.fullmatch(r"0|[1-9][0-9]{0,18}", value) and int(value) < 2**63,
        "invalid Native cursor",
    )
    return int(value)


class Native:
    def __init__(self, cfg):
        self.cfg = cfg
        self.host, self.port = endpoint(cfg.url)
        self.base = "/v1/accounts/" + segment(cfg.account)
        self._token = cfg.token()

    def request(self, path, *, body=None, key=None, missing=False):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=6)
        headers = {"Authorization": "Bearer " + self._token, "Accept": "application/json"}
        payload = None
        if body is not None:
            headers.update({"Idempotency-Key": key, "Content-Type": "application/json"})
            payload = json.dumps(body, ensure_ascii=False).encode()
        try:
            conn.request("POST" if payload else "GET", self.base + path, payload, headers)
            r = conn.getresponse()
            if missing and r.status == 404:
                return None
            if r.status == 410:
                raise BridgeError("Native cursor expired; inspect backlog before rebasing")
            check(r.status == (202 if payload else 200), f"Native HTTP {r.status}")
            data = r.read(1_048_577)
            check(len(data) <= 1_048_576, "Native response too large")
            result = json.loads(data, object_pairs_hook=unique)
            check(type(result) is dict, "invalid Native object")
            return result
        except (OSError, http.client.HTTPException, ValueError, RecursionError):
            raise BridgeError("Native connection or JSON failure") from None
        finally:
            conn.close()

    def identity(self):
        result = self.request("")
        own = result.get("ownUsername")
        check(
            result.get("id") == self.cfg.account
            and result.get("authenticated") is True
            and result.get("connection") == "online"
            and type(own) is str
            and own,
            "Native account is not online or identity is unavailable",
        )
        check(own != self.cfg.owner, "owner must be a distinct WeChat contact")
        return own

    def page(self, after=None):
        query = "newest=true&limit=1" if after is None else f"after={after}&limit=25"
        result = self.request("/events?" + query)
        items = result.get("items")
        check(
            isinstance(items, list) and len(items) <= (1 if after is None else 25),
            "invalid Native event page",
        )
        last = after or 0
        for item in items:
            check(
                isinstance(item, dict)
                and type(item.get("kind")) is str
                and isinstance(item.get("data"), dict),
                "invalid Native event",
            )
            position = cursor(item.get("cursor"))
            # Native compacts some progress events. Only the ordered after= API advances us.
            check(position > last, "unordered Native event page")
            last = position
        check(cursor(result.get("nextCursor")) == last, "inconsistent Native cursor")
        return items, last

    def message(self, mid):
        return self.request("/messages/" + segment(mid), missing=True)

    def thread(self, chat):
        return self.request("/threads/" + segment(chat), missing=True)

    def send(self, chat, text, key):
        return self.request("/sends", body={"threadId": chat, "text": text}, key=key)

    def receipt(self, key):
        return self.request("/sends/by-idempotency-key?key=" + segment(key), missing=True)
