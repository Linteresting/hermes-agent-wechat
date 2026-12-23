"""Opt-in integration test with Agent WeChat's wx-dev and Hermes Gateway."""

import json
import os
import signal
import socket
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import ProxyHandler, Request, build_opener

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from hermes_wechat.cli import main  # noqa: E402
from hermes_wechat.ledger import summary  # noqa: E402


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
            [os.environ["WX_DEV"], args[0], "--data-dir", str(root / "wx"), *args[1:]],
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
    home = root / "profile"
    home.mkdir(mode=0o700)
    (home / "config.yaml").write_text(
        yaml.safe_dump(
            {
                "model": {
                    "provider": "custom",
                    "base_url": "http://127.0.0.1:1/v1",
                    "default": "mock-model",
                    "context_length": 128000,
                },
                "agent": {"max_turns": 3, "api_max_retries": 0},
                "updates": {"check": False},
                "compression": {"enabled": False},
                "memory": {"memory_enabled": False, "user_profile_enabled": False},
            }
        )
    )

    def cli(*args):
        assert main(["--home", str(home), *args]) == 0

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
    )
    cli("doctor")
    cli("install", "--apply")
    state = home / "wechat-native/state.db"
    log = Path(os.environ.get("TEST_LOG_DIR", root)) / "gateway.log"
    record = root / "calls"
    env = dict(
        HOME=str(root),
        HERMES_HOME=str(home),
        LANG="C.UTF-8",
        PATH=os.defpath,
        OPENAI_API_KEY="synthetic",
        HERMES_GATEWAY_LOCK_DIR=str(root / "locks"),
        HAW_SYNTHETIC="1",
        HAW_RECORD=str(record),
        HERMES_SOURCE=os.environ["HERMES_SOURCE"],
        HERMES_GATEWAY_MAX_STARTS="0",
        PYTHONDONTWRITEBYTECODE="1",
    )

    for cycle in (1, 2):
        with log.open("a") as output:
            p = subprocess.Popen(
                [sys.executable, "-I", str(ROOT / "tests/gateway_fixture.py")],
                env=env,
                cwd=root,
                stdout=output,
                stderr=subprocess.STDOUT,
            )
            stack.callback(stop, p)

            def running():
                assert p.poll() is None, "gateway exited"
                return state.exists() and summary(state)["status"] == "running"

            wait_for(running)
            print("Gateway consumer running", flush=True)
            control("inbound", peer="sim_daniel", body="not permitted")
            control("inbound", peer="sim_mei", body="/update")
            control("inbound", peer="sim_mei", body=f"synthetic question {cycle}")
            wait_for(lambda: summary(state)["turns"].get("accepted") == cycle)
            wait_for(
                lambda: (
                    sum(
                        row.get("body") == "synthetic-reply" and row.get("direction") == "outgoing"
                        for row in api("/personal/threads/sim_mei/messages")["items"]
                    )
                    == cycle
                )
            )
            print("model requests:", record.read_text(), flush=True)
            assert record.read_text().splitlines() == ["tools []"] * cycle
            stop(p)
    cli("status")
    cli("uninstall", "--apply")
    print("PASS: original Hermes Gateway + Native simulator, allowlisted roundtrip")


if __name__ == "__main__":
    if {name for _, name in socket.if_nameindex()} != {"lo"} or not __debug__:
        raise SystemExit("Run with assertions in a loopback-only network namespace")
    with TemporaryDirectory() as tmp, ExitStack() as stack:
        check_simulator(Path(tmp), stack)
