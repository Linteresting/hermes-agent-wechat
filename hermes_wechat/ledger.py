"""At most one model dispatch and one submission per input, even after a crash."""

import fcntl
import hashlib
import json
import os
import sqlite3
import stat
import time

from .config import BridgeError, check, private_dir


def digest(*fields):
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


def summary(path, *, scope=None):
    if not path.exists():
        return {"status": "not started"}
    from contextlib import closing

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
        return {
            "media_sends": media,
            "status": status,
            "cursor": cursor,
            "heartbeat_age": int(time.time()) - tick,
            "turns": counts,
        }


class Ledger:
    def __init__(self, cfg, own, newest):
        private_dir(cfg.directory)
        self.path = cfg.directory / "state.db"
        self.fd = os.open(
            cfg.directory / "consumer.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
        )
        self.db = None
        try:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise BridgeError("another consumer owns this state directory") from None
            check(not self.path.is_symlink(), "unsafe ledger path")
            fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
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
            self.db = sqlite3.connect(self.path)
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.executescript("""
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
                CREATE INDEX IF NOT EXISTS replies ON turns(room,reply);
            """)
            scope = digest(cfg.account, own, cfg.owner)
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO feed VALUES(1,?,?,0,'new')", (scope, newest))
                saved, position = self.db.execute("SELECT scope,cursor FROM feed").fetchone()
                check(saved == scope, "account or owner changed; choose a new state directory")
                check(position <= newest, "Native event log moved backwards")
                self.db.execute("UPDATE turns SET state='interrupted' WHERE state='running'")
                self.db.execute("UPDATE turns SET state='unknown' WHERE state='sending'")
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
