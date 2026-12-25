"""At most one model dispatch and one submission per input, even after a crash."""

import fcntl
import hashlib
import json
import os
import sqlite3
import stat
import time
from contextlib import closing

from .config import FatalNativeError, check, private_dir

_SCHEMA = """
    CREATE TABLE IF NOT EXISTS feed(
        id INTEGER PRIMARY KEY CHECK(id=1), scope TEXT NOT NULL,
        cursor INTEGER NOT NULL, tick INTEGER NOT NULL, status TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS turns(
        key TEXT PRIMARY KEY, room TEXT NOT NULL, state TEXT NOT NULL, reply TEXT);
    CREATE TABLE IF NOT EXISTS media_intents(
        key TEXT PRIMARY KEY REFERENCES turns(key), kind TEXT NOT NULL,
        source_hash TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS media_jobs(
        key TEXT PRIMARY KEY REFERENCES media_intents(key), job_hash TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS proactive_sends(
        key TEXT PRIMARY KEY, created INTEGER NOT NULL, source TEXT NOT NULL,
        state TEXT NOT NULL, reply TEXT);
    CREATE TABLE IF NOT EXISTS friend_usage(
        key TEXT PRIMARY KEY, sender TEXT NOT NULL, created INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS replies ON turns(room,reply);
    CREATE INDEX IF NOT EXISTS proactive_created ON proactive_sends(created);
    CREATE INDEX IF NOT EXISTS friend_usage_sender ON friend_usage(sender,created);
"""


def digest(*fields):
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


def _ensure_private_db(path):
    check(not path.is_symlink(), "unsafe ledger path")
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        check(
            stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and info.st_uid == os.getuid()
            and not info.st_mode & 0o077,
            "expected a private ledger (0600)",
        )
    finally:
        os.close(fd)


def _open_rw(path):
    _ensure_private_db(path)
    db = sqlite3.connect(path, timeout=5.0)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    db.execute("PRAGMA busy_timeout=5000")
    db.executescript(_SCHEMA)
    return db


def summary(path, *, scope=None):
    if not path.exists():
        return {"status": "not started"}
    check(not path.is_symlink(), "unsafe ledger path")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        # Startup creates the private file before the schema and the first cursor.
        ready = db.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('feed','turns')"
        ).fetchone()
        if ready != (2,):
            return {"status": "initializing"}
        feed = db.execute("SELECT cursor,tick,status FROM feed").fetchone()
        if feed is None:
            return {"status": "initializing"}
        if scope is not None:
            check(
                db.execute("SELECT scope FROM feed").fetchone() == (digest(*scope),),
                "account or owner changed; do not reuse this ledger",
                fatal=True,
            )
        cursor, tick, status = feed
        counts = dict(db.execute("SELECT state,count(*) FROM turns GROUP BY state"))
        media = {}
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='media_intents'"
        ).fetchone():
            for kind, state, n in db.execute(
                "SELECT kind,state,count(*) FROM media_intents JOIN turns USING(key) GROUP BY kind,state"
            ):
                media.setdefault(kind, {})[state] = n
        result = {
            "media_sends": media,
            "status": status,
            "cursor": cursor,
            "heartbeat_age": int(time.time()) - tick,
            "turns": counts,
        }
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='proactive_sends'"
        ).fetchone():
            pro = dict(db.execute("SELECT state,count(*) FROM proactive_sends GROUP BY state"))
            if pro:
                result["proactive_sends"] = pro
        return result


def inspect_ledger(path, *, scope=None, limit=20):
    """Detailed, privacy-safe diagnostics of state.db (hashes and states only, never bodies)."""
    base = summary(path, scope=scope)
    if base.get("status") in ("not started", "initializing"):
        return base
    now = int(time.time())
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        unresolved_turns = [
            {"key": key, "room": room[:12]}
            for key, room in db.execute(
                "SELECT key,room FROM turns WHERE state='unknown' ORDER BY rowid DESC LIMIT ?",
                (limit,),
            )
        ]
        unresolved_proactive = []
        proactive_window = {"last_hour": 0, "last_day": 0}
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='proactive_sends'"
        ).fetchone():
            proactive_window["last_hour"] = db.execute(
                "SELECT count(*) FROM proactive_sends WHERE created >= ? AND state != 'failed'",
                (now - 3600,),
            ).fetchone()[0]
            proactive_window["last_day"] = db.execute(
                "SELECT count(*) FROM proactive_sends WHERE created >= ? AND state != 'failed'",
                (now - 86400,),
            ).fetchone()[0]
            unresolved_proactive = [
                {"key": key, "source": source, "created": created}
                for key, source, created in db.execute(
                    "SELECT key,source,created FROM proactive_sends "
                    "WHERE state='unknown' ORDER BY created DESC LIMIT ?",
                    (limit,),
                )
            ]
        friend_usage_window = {"last_hour": 0, "last_day": 0}
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='friend_usage'"
        ).fetchone():
            friend_usage_window["last_hour"] = db.execute(
                "SELECT count(*) FROM friend_usage WHERE created >= ?",
                (now - 3600,),
            ).fetchone()[0]
            friend_usage_window["last_day"] = db.execute(
                "SELECT count(*) FROM friend_usage WHERE created >= ?",
                (now - 86400,),
            ).fetchone()[0]
        return {
            **base,
            "unresolved_turns": unresolved_turns,
            "unresolved_proactive": unresolved_proactive,
            "proactive_window": proactive_window,
            "friend_usage_window": friend_usage_window,
        }


def rebase_cursor(cfg, own, newest, *, ack_unknown=False):
    """Advance stored feed cursor to ``newest`` without deleting idempotency history."""
    private_dir(cfg.directory)
    path = cfg.directory / "state.db"
    check(path.exists(), "ledger does not exist yet; nothing to rebase")
    scope = digest(cfg.account, own, cfg.owner)
    with closing(_open_rw(path)) as db:
        row = db.execute("SELECT scope,cursor FROM feed WHERE id=1").fetchone()
        check(row is not None, "ledger not initialized")
        saved, old_cursor = row
        check(saved == scope, "account or owner changed; do not reuse this ledger", fatal=True)
        check(newest >= old_cursor, "Native cursor is behind stored cursor")
        unknown_count = db.execute("SELECT count(*) FROM turns WHERE state='unknown'").fetchone()[0]
        check(
            unknown_count == 0 or ack_unknown,
            f"{unknown_count} unresolved turn(s) exist; inspect with `ledger` or pass --ack-unknown",
        )
        with db:
            db.execute(
                "UPDATE feed SET cursor=?,tick=?,status='rebased' WHERE id=1",
                (newest, int(time.time())),
            )
    return old_cursor, newest, unknown_count


def reserve_proactive(cfg, key, source):
    """Reserve one proactive owner send slot under rate limits. Works standalone or with gateway."""
    private_dir(cfg.directory)
    path = cfg.directory / "state.db"
    now = int(time.time())
    with closing(_open_rw(path)) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM proactive_sends WHERE key=?", (key,)).fetchone():
                return False, "duplicate proactive key"
            hour_count = db.execute(
                "SELECT count(*) FROM proactive_sends WHERE created >= ? AND state != 'failed'",
                (now - 3600,),
            ).fetchone()[0]
            if hour_count >= cfg.proactive.max_per_hour:
                return False, "proactive hourly rate limit reached"
            day_count = db.execute(
                "SELECT count(*) FROM proactive_sends WHERE created >= ? AND state != 'failed'",
                (now - 86400,),
            ).fetchone()[0]
            if day_count >= cfg.proactive.max_per_day:
                return False, "proactive daily rate limit reached"
            db.execute(
                "INSERT INTO proactive_sends(key,created,source,state,reply) VALUES(?,?,?,'sending',NULL)",
                (key, now, source[:32]),
            )
    return True, None


def finalize_proactive(cfg, key, state, server_id=None, *, previous="sending"):
    private_dir(cfg.directory)
    path = cfg.directory / "state.db"
    with closing(_open_rw(path)) as db:
        with db:
            return (
                db.execute(
                    "UPDATE proactive_sends SET state=?,reply=? WHERE key=? AND state=?",
                    (state, digest(server_id) if server_id else None, key, previous),
                ).rowcount
                == 1
            )


class Ledger:
    def __init__(self, cfg, own, newest):
        private_dir(cfg.directory)
        self.cfg = cfg
        self.path = cfg.directory / "state.db"
        self.fd = os.open(
            cfg.directory / "consumer.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
        )
        self.db = None
        try:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise FatalNativeError("another consumer owns this state directory") from None
            self.db = _open_rw(self.path)
            scope = digest(cfg.account, own, cfg.owner)
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO feed VALUES(1,?,?,0,'new')", (scope, newest))
                saved, position = self.db.execute("SELECT scope,cursor FROM feed").fetchone()
                check(
                    saved == scope,
                    "account or owner changed; choose a new state directory",
                    fatal=True,
                )
                check(position <= newest, "Native event log moved backwards", fatal=True)
                self.db.execute("UPDATE turns SET state='interrupted' WHERE state='running'")
                self.db.execute("UPDATE turns SET state='unknown' WHERE state='sending'")
                self.db.execute("UPDATE proactive_sends SET state='unknown' WHERE state='sending'")
            self.beat("running")
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    @property
    def cursor(self):
        return self.db.execute("SELECT cursor FROM feed").fetchone()[0]

    def beat(self, status):
        with self.db:
            self.db.execute("UPDATE feed SET tick=?,status=?", (int(time.time()), status))

    def advance(self, position, turn=None):
        with self.db:
            check(self.cursor < position, "cursor must advance")
            self.db.execute("UPDATE feed SET cursor=? WHERE id=1", (position,))
            if turn is None:
                return False
            if getattr(turn, "role", None) == "friend":
                if self.db.execute("SELECT 1 FROM turns WHERE key=?", (turn.key,)).fetchone():
                    return False
                now = int(time.time())
                sender_hash = digest(turn.sender)
                policy = self.cfg.friend_policy
                hour_count = self.db.execute(
                    "SELECT count(*) FROM friend_usage WHERE sender=? AND created >= ?",
                    (sender_hash, now - 3600),
                ).fetchone()[0]
                if hour_count >= policy.max_per_hour:
                    return False
                day_count = self.db.execute(
                    "SELECT count(*) FROM friend_usage WHERE sender=? AND created >= ?",
                    (sender_hash, now - 86400),
                ).fetchone()[0]
                if day_count >= policy.max_per_day:
                    return False
                self.db.execute(
                    "INSERT INTO turns(key,room,state) VALUES(?,?,'running')",
                    (turn.key, digest(turn.chat)),
                )
                self.db.execute(
                    "INSERT INTO friend_usage(key,sender,created) VALUES(?,?,?)",
                    (turn.key, sender_hash, now),
                )
                return True
            return (
                self.db.execute(
                    "INSERT OR IGNORE INTO turns(key,room,state) VALUES(?,?,'running')",
                    (turn.key, digest(turn.chat)),
                ).rowcount
                == 1
            )

    def reserve_media(self, key, kind, source_hash):
        with self.db:
            if not self.db.execute(
                "UPDATE turns SET state='sending' WHERE key=? AND state='running'", (key,)
            ).rowcount:
                return False
            self.db.execute("INSERT INTO media_intents VALUES(?,?,?)", (key, kind, source_hash))
            return True

    def bind_job(self, key, jid):
        # Never substitute a later job for one already returned on this send key.
        value = digest(jid)
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO media_jobs VALUES(?,?)", (key, value))
            return self.db.execute(
                "SELECT job_hash FROM media_jobs WHERE key=?", (key,)
            ).fetchone() == (value,)

    def media_intent(self, key):
        return self.db.execute(
            "SELECT kind,source_hash FROM media_intents WHERE key=?", (key,)
        ).fetchone()

    def transition(self, key, previous, state, server_id=None):
        with self.db:
            return (
                self.db.execute(
                    "UPDATE turns SET state=?,reply=? WHERE key=? AND state=?",
                    (state, digest(server_id) if server_id else None, key, previous),
                ).rowcount
                == 1
            )

    def our_reply(self, room, server_id):
        return bool(
            self.db.execute(
                "SELECT 1 FROM turns WHERE state='accepted' AND room=? AND reply=?",
                (digest(room), digest(server_id)),
            ).fetchone()
        )

    def unresolved(self, after=0):
        return self.db.execute(
            "SELECT rowid,key,room FROM turns WHERE state='unknown' ORDER BY rowid <= ?,rowid LIMIT 8",
            (after,),
        ).fetchall()

    def unresolved_proactive(self, limit=8):
        return self.db.execute(
            "SELECT key FROM proactive_sends WHERE state='unknown' ORDER BY created ASC LIMIT ?",
            (limit,),
        ).fetchall()

    def transition_proactive(self, key, previous, state, server_id=None):
        with self.db:
            return (
                self.db.execute(
                    "UPDATE proactive_sends SET state=?,reply=? WHERE key=? AND state=?",
                    (state, digest(server_id) if server_id else None, key, previous),
                ).rowcount
                == 1
            )
