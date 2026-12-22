"""Integration tests: real Agent Framework, real sic-escrow-mcp, local Anvil. Run via `./demo.sh test`."""

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "demo")]

from agent_framework import Agent  # noqa: E402

from demo import COMMAND, anvil_accounts  # noqa: E402
from scripted_client import ScriptedChatClient, call_tool  # noqa: E402
from sic_agent_framework import READ_TOOLS, WRITE_TOOLS, chain_id, sic_tool  # noqa: E402

pytestmark = pytest.mark.skipif("SIC_ESCROW_ADDRESS" not in os.environ, reason="needs ./demo.sh test")

POST = {"amountUsdc": "1", "inSeconds": "3600", "spec": "test task"}


def env(writes: bool, with_key: bool = True) -> dict:
    out = {k: os.environ[k] for k in ("SIC_RPC_URL", "SIC_ESCROW_ADDRESS", "SIC_USDC_ADDRESS")}
    assert chain_id(out["SIC_RPC_URL"]) == 31337
    if with_key:
        out["SIC_POSTER_PRIVATE_KEY"] = anvil_accounts()["poster"][1]
    if writes:
        out["SIC_MCP_ALLOW_WRITES"] = "true"
    return out


async def with_poster(environment, body):
    llm = ScriptedChatClient()
    async with sic_tool("poster", environment, COMMAND) as tools, Agent(client=llm, tools=tools) as agent:
        session = agent.create_session()

        async def call(name, arguments, approve=True):
            return await call_tool(agent, llm, session, name, arguments, approve)

        return await body(tools, call)


async def task_count(call) -> int:
    result, _ = await call("sic_list_tasks", {})
    return len(result)


@pytest.mark.parametrize("role", ["poster", "worker"])
def test_server_exposes_exactly_the_role_tools(role):
    async def run():
        async with sic_tool(role, env(False), COMMAND) as tools:
            return {f.name: f.approval_mode for f in tools.functions}

    modes = asyncio.run(run())
    assert set(modes) == {*READ_TOOLS, *WRITE_TOOLS[role]}
    assert all(modes[n] == "always_require" for n in WRITE_TOOLS[role])
    assert all(modes[n] == "never_require" for n in READ_TOOLS)


def test_dry_run_creates_no_task():
    async def body(tools, call):
        before = await task_count(call)
        result, asked = await call("sic_post_task", POST)
        return before, result, asked, await task_count(call)

    before, result, asked, after = asyncio.run(with_poster(env(False), body))
    assert asked and result["dryRun"] is True and before == after


def test_rejected_approval_sends_nothing():
    async def body(tools, call):
        before = await task_count(call)
        result, asked = await call("sic_post_task", POST, approve=False)
        return before, result, asked, await task_count(call)

    before, _, asked, after = asyncio.run(with_poster(env(True), body))
    assert asked and before == after


def test_parent_process_key_is_not_inherited(monkeypatch):
    monkeypatch.setenv("SIC_PRIVATE_KEY", anvil_accounts()["poster"][1])

    async def body(tools, call):
        config, _ = await call("sic_config", {})
        return config

    assert asyncio.run(with_poster(env(True, with_key=False), body))["signer"] is None


def test_key_never_appears_in_tool_output():
    key = anvil_accounts()["poster"][1]

    async def body(tools, call):
        outputs = []
        for name, args in [("sic_config", {}), ("sic_post_task", {**POST, "spec": key[:10] + " note"})]:
            outputs.append((await call(name, args))[0])
        # Over the server's spend limit: an error path.
        outputs.append((await call("sic_post_task", {**POST, "amountUsdc": "50"}))[0])
        return json.dumps(outputs)

    text = asyncio.run(with_poster(env(True), body))
    assert key not in text and key[2:] not in text
