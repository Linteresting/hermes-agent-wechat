"""Opt-in integration test with Agent WeChat's wx-dev and Hermes Gateway."""

import json
import os
import signal
import socket
import sqlite3
import subprocess
import time
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote
from urllib.request import ProxyHandler, Request, build_opener

from model_server import model_server


def wait_for(condition, timeout=75):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := condition():
            return result
        time.sleep(0.25)
    raise TimeoutError("simulator assertion timed out")


def request(base, token, path, body=None, key=None):
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    if key:
        headers["Idempotency-Key"] = key
    req = Request(
        base + path, headers=headers, data=None if body is None else json.dumps(body).encode()
    )
    with build_opener(ProxyHandler({})).open(req, timeout=10) as result:
        return json.load(result)


def stop(p):
    if p.poll() is None:
        p.send_signal(signal.SIGINT)
        try:
            p.wait(20)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


def check_simulator(root, stack):
    def launch(*args):
        child = subprocess.Popen(
            [
                os.environ.get("WX_GROUP_SOURCE", os.environ["WX_DEV"])
                if args[0] == "upstream"
                else os.environ["WX_DEV"],
                args[0],
                "--data-dir",
                str(root / "wx"),
                *args[1:],
            ],
            stdout=subprocess.PIPE,
            text=True,
        )
        stack.callback(stop, child)
        ready = json.loads(child.stdout.readline())
        assert ready["state"] == "ready"
        return ready

    remote = launch("upstream")
    hub = launch("hub", "--upstream", remote["upstream"])
    control_token = Path(remote["controlTokenFile"]).read_text().strip()
    token_file = Path(hub["tokenFile"])
    token = token_file.read_text().strip()

    def control(op, **data):
        return request(
            "http://" + remote["upstream"],
            control_token,
            "/control",
            dict(op=op, account="personal", **data),
        )

    def api(path, body=None, key=None):
        return request(hub["endpoint"], token, "/v1/accounts" + path, body, key)

    media = os.getenv("HAW_MEDIA") == "1"
    extended = bool(os.getenv("WX_GROUP_SOURCE"))
    rooms = control("seed_groups", count=3)["groups"]
    one, two, denied = rooms
    api("", {"id": "personal"})
    login = api(
        "/personal/auth/login",
        {"strategy": "qr", "qrRefresh": {"mode": "manual", "maxRefreshes": 0}},
        "simulator-login",
    )
    wait_for(lambda: api("/personal/account-operations/" + login["id"])["state"] == "awaiting_scan")
    control("login", status="approved")
    wait_for(lambda: api("/personal")["incomingTransport"] == "simulator_push")
    wait_for(lambda: api("/personal/threads/sim_mei/messages")["items"])
    print("synthetic Native online", flush=True)
    # Only the fixture uses the owner token, for login and issuing a scoped token.
    grant = request(
        hub["endpoint"],
        token,
        "/v1/tokens",
        dict(
            name="trial",
            accounts=["personal"],
            scopes=["read", "send", "media"] if media else ["read", "send"],
        ),
    )
    token = grant["token"]
    token_file = root / "trial.token"
    token_file.write_text(token)
    token_file.chmod(0o600)
    endpoint, calls = stack.enter_context(model_server())
    for room in rooms:
        control("inbound", peer=room, sender="sim_mei", body="history")
    wait_for(
        lambda: all(
            api("/personal/groups/" + quote(room) + "/members/sim_mei")["state"] == "present"
            for room in rooms
        )
    )
    time.sleep(1)
    home = root / "profile"
    home.mkdir(mode=0o700)
    (home / "config.yaml").write_text(
        json.dumps(
            {
                "model": {
                    "provider": "custom",
                    "base_url": endpoint,
                    "default": "mock-model",
                    "context_length": 128000,
                },
                "agent": {"max_turns": 3, "api_max_retries": 0},
                "updates": {"check": False},
                "auxiliary": {"title_generation": {"enabled": False}},
                "compression": {"enabled": False},
                "memory": {"memory_enabled": False, "user_profile_enabled": False},
            }
        )
    )

    def cli(*args):
        subprocess.run([os.environ["HAW_CLI"], "--home", str(home), *args], check=True)

    # Search is explicit and must not reveal snippets from the thread list.
    for option, term, entry in [
        (["--kind", "direct"], "Mei", "sim_mei"),
        (["--kind", "group"], "Seeded group 1", one),
        (["--room", one], "Mei", "sim_mei"),
    ]:
        cmd = [
            os.environ["HAW_CLI"],
            "--home",
            str(home),
            "lookup",
            "--account",
            "personal",
            "--token-file",
            str(token_file),
            "--url",
            hub["endpoint"],
            "--search",
            term,
            *option,
        ]
        found = json.loads(subprocess.check_output(cmd))
        assert entry in [r["id"] for r in found["matches"]], (option, found)
        assert all(set(row) == {"name", "id"} for row in found["matches"])
    print("Lookup passed for direct, group and member")
    config = home / "config.yaml"
    before = config.read_bytes()
    cli(
        "init",
        "--account",
        "personal",
        "--owner",
        "sim_mei",
        "--url",
        hub["endpoint"],
        "--token-file",
        str(token_file),
        "--group",
        one + "=sim_mei,sim_daniel",
        "--group",
        two + "=sim_mei",
    )
    if media:
        from media_smoke import configure, exercise

        configure(home, endpoint)
        before = config.read_bytes()
    cli("doctor")
    group_config = home / "wechat-native/bridge.json"
    saved = group_config.read_bytes()
    cli("groups", "--clear")
    assert group_config.read_bytes() == saved
    cli("groups", "--clear", "--apply")
    assert not json.loads(group_config.read_bytes())["groups"]
    cli("groups", "--group", one + "=sim_mei,sim_daniel", "--group", two + "=sim_mei", "--apply")
    cli("install")
    assert config.read_bytes() == before and not (home / "plugins/wechat-native").exists()
    cli("install", "--apply")
    cli("doctor")
    state = home / "wechat-native/state.db"
    log = Path(os.environ.get("TEST_LOG_DIR", root)) / "gateway.log"
    env = dict(
        HOME=str(root),
        HERMES_HOME=str(home),
        LANG="C.UTF-8",
        PATH=os.defpath,
        OPENAI_API_KEY="synthetic",
        HERMES_GATEWAY_LOCK_DIR=str(root / "locks"),
        HERMES_GATEWAY_MAX_STARTS="0",
        PYTHONDONTWRITEBYTECODE="1",
    )

    def status():
        if not state.exists():
            return None, 0
        with sqlite3.connect(state.as_uri() + "?mode=ro", uri=True) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='feed'").fetchone():
                return None, 0
            feed = db.execute("SELECT status FROM feed").fetchone()
            return (feed[0] if feed else None), db.execute(
                "SELECT count(*) FROM turns WHERE state='accepted'"
            ).fetchone()[0]

    def replies(thread):
        items = api("/personal/threads/" + quote(thread) + "/messages")["items"]
        return [m for m in items if m["direction"] == "outgoing"]

    expected = []

    def roundtrip(thread, body, sender=None):
        expected.append(thread)
        control("inbound", peer=thread, body=body, **({"sender": sender} if sender else {}))
        print("Expect", len(expected), body, flush=True)
        wait_for(lambda: status()[1] == len(expected))
        wait_for(lambda: len(replies(thread)) == expected.count(thread))
        assert all(m["body"] == "synthetic-reply" for m in replies(thread))
        assert len(calls) == len(expected) and all(not tools for _, tools in calls), len(calls)
        return max(int(m["serverId"]) for m in replies(thread))

    def forbidden(thread, sender, body):
        control("inbound", peer=thread, sender=sender, body=body)

    for cycle in (1, 2):
        with log.open("a") as output:
            p = subprocess.Popen(
                [os.environ["HERMES_BIN"], "gateway", "run"],
                env=env,
                cwd=root,
                stdout=output,
                stderr=subprocess.STDOUT,
            )
            stack.callback(stop, p)

            def running():
                assert p.poll() is None, "gateway exited"
                return status()[0] == "running"

            wait_for(running)
            print("Gateway consumer running", flush=True)
            control("inbound", peer="sim_daniel", body="trial-denied-dm")
            control("inbound", peer="sim_mei", body="/update")
            forbidden(one, "sim_mei", "@sim_personal trial-fake")
            forbidden(one, "sim_mei", "trial-background")
            forbidden(two, "sim_daniel", "mention:trial-denied-member")
            forbidden(denied, "sim_mei", "mention:trial-denied-room")
            if cycle == 1:
                dm_id = roundtrip("sim_mei", "synthetic question private")
                if extended:
                    forbidden(one, "sim_mei", f"quote:{dm_id}:trial-dm-quote")
                    original = roundtrip(one, "mention:trial-first", "sim_mei")
                    roundtrip(one, "mention:trial-second", "sim_daniel")
                    forbidden(two, "sim_mei", f"quote:{original}:trial-cross-quote")
                    roundtrip(two, "mention:trial-other-room", "sim_mei")
            else:
                if extended:
                    roundtrip(one, f"quote:{original}:trial-after-restart", "sim_mei")
                roundtrip("sim_mei", "synthetic question second")
            if cycle == 2 and media:
                if extended:
                    from media_smoke import group_media

                    group_media(control, calls, replies, wait_for, one, two, denied, original)
                exercise(control, api, calls, replies, state, wait_for)
            assert not replies(denied)
            print("Verified", len(expected), "replies", flush=True)
            stop(p)
            assert status()[0] == "stopped"
    for index, (messages, tools) in enumerate(calls[: len(expected)]):
        raw = json.dumps(messages)
        for marker in [
            "trial-denied",
            "trial-fake",
            "trial-background",
            "trial-dm-quote",
            "trial-cross-quote",
        ]:
            assert marker not in raw, marker
        if expected[index] != "sim_mei":
            assert "synthetic question private" not in raw
        if "trial-second" in raw or "trial-other-room" in raw:
            assert "trial-first" not in raw
    cli("doctor")
    cli("status")

    def profile_data():
        python = Path(os.environ["HAW_CLI"]).with_name("python")
        return json.loads(
            subprocess.check_output(
                [
                    str(python),
                    "-I",
                    "-c",
                    "import json,sys,yaml;print(json.dumps(yaml.safe_load(open(sys.argv[1])),default=str))",
                    str(config),
                ]
            )
        )

    # Hermes may enrich the profile. Require the exact post-start settings minus our entries.
    migrated = profile_data()
    del migrated["platforms"]["wechat_native"]
    del migrated["platform_toolsets"]["wechat_native"]
    migrated["plugins"]["enabled"].remove("wechat-native")
    if not migrated["plugins"]["enabled"]:
        del migrated["plugins"]["enabled"]
    for section in ("plugins", "platforms", "platform_toolsets"):
        if not migrated[section]:
            del migrated[section]
    start_config = json.loads(before)
    print(
        "Hermes changed keys",
        sorted(
            k for k in set(start_config) | set(migrated) if start_config.get(k) != migrated.get(k)
        ),
        flush=True,
    )
    cli("uninstall", "--apply")
    assert not (home / "plugins/wechat-native").exists() and state.exists()
    assert profile_data() == migrated
    clean = config.read_bytes()
    cli("install", "--apply")
    cli("doctor")
    cli("uninstall", "--apply")
    assert config.read_bytes() == clean
    print("PASS: clean CLI, stock Gateway + Native, two cycles, group fixtures:", extended)


if __name__ == "__main__":
    if {name for _, name in socket.if_nameindex()} != {"lo"} or not __debug__:
        raise SystemExit("Run with assertions in a loopback-only network namespace")
    with TemporaryDirectory() as tmp, ExitStack() as stack:
        check_simulator(Path(tmp), stack)
