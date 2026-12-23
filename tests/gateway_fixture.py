"""Hermes boot wrapper for the no-network simulator test only."""

import os
import runpy
import socket
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

if os.environ.get("HAW_SYNTHETIC") != "1" or {i for _, i in socket.if_nameindex()} != {"lo"}:
    raise SystemExit("an isolated loopback network is required")
sys.path.insert(0, os.environ["HERMES_SOURCE"])
from hermes_agent.compat import install

install()
import agent.process_bootstrap  # noqa: E402, F401 - initialize the SDK before stubbing


def model(**kwargs):
    tools = [item.get("function", {}).get("name") for item in kwargs.get("tools", [])]
    with Path(os.environ["HAW_RECORD"]).open("a") as f:
        print("tools", tools, file=f)
    message = SimpleNamespace(
        content="synthetic-reply", tool_calls=None, reasoning=None, reasoning_content=None
    )
    usage = SimpleNamespace(
        prompt_tokens=8,
        completion_tokens=3,
        total_tokens=11,
        prompt_tokens_details=None,
        completion_tokens_details=None,
    )
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason="stop")],
        usage=usage,
        model="mock-model",
        id="synthetic",
    )


client = MagicMock()
client.chat.completions.create.side_effect = model
with (
    patch("agent.process_bootstrap.OpenAI", return_value=client),
    patch("hermes_cli.venv_sync.check_runtime", return_value=None),
    patch("hermes_cli.boot_bootstrap.maybe_run_boot_bootstrap", return_value=None),
    patch("hermes_cli._early_recovery.restore_interrupted_pull", return_value=False),
    patch("hermes_cli.process_identity.register_self", return_value=None),
    patch("hermes_cli.process_identity.attach_self_to_kill_on_close_job", return_value=None),
):
    sys.argv = ["gateway.run"]
    runpy.run_module("gateway.run", run_name="__main__", alter_sys=True)
