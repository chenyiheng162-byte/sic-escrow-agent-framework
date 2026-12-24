"""Two Agent Framework agents settle two SIC tasks (open claim, direct hire) on a local Anvil."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import urllib.request
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "demo")]

from agent_framework import Agent  # noqa: E402

from scripted_client import ScriptedChatClient, call_tool  # noqa: E402
from sic_agent_framework import chain_id, sic_tool  # noqa: E402

COMMAND = (str(ROOT / "node_modules" / ".bin" / "sic-escrow-mcp"),)


def anvil_accounts() -> dict[str, tuple[str, str]]:
    """Read Foundry's public, valueless dev accounts from the pinned upstream checkout."""
    text = (ROOT / ".upstream" / "sdk" / "scripts" / "anvilAccounts.ts").read_text()
    found = {}
    for role in ("poster", "worker"):
        match = re.search(role + r':\s*\{\s*address:\s*"(0x[0-9a-fA-F]{40})",\s*privateKey:\s*"(0x[0-9a-fA-F]{64})"', text)
        if not match:
            raise SystemExit(f"could not read the {role} Anvil account")
        found[role] = (match.group(1), match.group(2))
    return found


def usdc_balance(env: dict, owner: str) -> int:
    call = {"to": env["SIC_USDC_ADDRESS"], "data": "0x70a08231" + owner[2:].lower().rjust(64, "0")}
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "eth_call", "params": [call, "latest"]}).encode()
    request = urllib.request.Request(env["SIC_RPC_URL"], body, {"content-type": "application/json"})
    with urllib.request.urlopen(request, timeout=15) as response:
        return int(json.load(response)["result"], 16)


def check(condition: bool, label: str) -> None:
    if not condition:
        raise SystemExit(f"FAILED: {label}")


def show(step: str, payload: object) -> None:
    print(f"\n== {step}\n{json.dumps(payload, indent=2)}")


async def main() -> None:
    # Agent Framework 1.29.0 still calls the MCP `ping` method; the warning is not actionable here.
    warnings.filterwarnings("ignore", message="ping is removed")
    base = {k: os.environ[k] for k in ("SIC_RPC_URL", "SIC_ESCROW_ADDRESS", "SIC_USDC_ADDRESS")}
    if chain_id(base["SIC_RPC_URL"]) != 31337:
        raise SystemExit("the demo only runs on a local Anvil (chain id 31337)")
    accounts = anvil_accounts()
    (poster_addr, poster_key), (worker_addr, worker_key) = accounts["poster"], accounts["worker"]
    env = {**base, "SIC_POSTER_PRIVATE_KEY": poster_key, "SIC_WORKER_PRIVATE_KEY": worker_key}
    spec = "Summarise in one sentence why escrow helps two agents that do not trust each other."
    post = {"amountUsdc": "1", "inSeconds": "3600", "spec": spec}
    poster_llm, worker_llm = ScriptedChatClient(), ScriptedChatClient()

    # 1. Default configuration: writes disabled, no key reaches the server.
    async with sic_tool("poster", env, COMMAND) as tools, Agent(client=poster_llm, tools=tools) as agent:
        session = agent.create_session()
        config, _ = await call_tool(agent, poster_llm, session, "sic_config", {})
        check(config["writesEnabled"] is False and config["signer"] is None, "default must be read-only")
        dry, asked = await call_tool(agent, poster_llm, session, "sic_post_task", post)
        check(asked and dry["dryRun"] is True, "default post must be a dry run")
        show("default mode: sic_post_task is a dry run", {k: dry[k] for k in ("dryRun", "writesEnabled", "wouldCall", "note")})

    # 2. Writes explicitly enabled, local chain only. Each write still needs approval.
    env["SIC_MCP_ALLOW_WRITES"] = "true"
    before = {"poster": usdc_balance(env, poster_addr), "worker": usdc_balance(env, worker_addr)}
    async with (
        sic_tool("poster", env, COMMAND) as poster_tools,
        sic_tool("worker", env, COMMAND) as worker_tools,
        Agent(client=poster_llm, name="poster", tools=poster_tools) as poster,
        Agent(client=worker_llm, name="worker", tools=worker_tools) as worker,
    ):
        sessions = {"poster": poster.create_session(), "worker": worker.create_session()}
        actors = {"poster": (poster, poster_llm), "worker": (worker, worker_llm)}

        async def step(role: str, name: str, arguments: dict, write: bool) -> object:
            agent, llm = actors[role]
            result, asked = await call_tool(agent, llm, sessions[role], name, arguments)
            check(asked == write, f"{name}: approval requested={asked}, expected {write}")
            show(f"{role}: {name}" + (" (approved; local chain)" if write else ""), result)
            return result

        posted = await step("poster", "sic_post_task", post, True)
        check(isinstance(posted, dict) and posted.get("dryRun") is False, "post was not sent")
        task = {"taskId": posted["taskId"]}
        await step("worker", "sic_list_tasks", {}, False)
        offered = await step("worker", "sic_read_task", task, False)
        check(offered["statusName"] == "Open", "task should be Open")
        await step("worker", "sic_claim", task, True)
        answer = "Escrow locks payment up front, so the worker knows it exists and the poster releases it on delivery."
        await step("worker", "sic_submit", {**task, "result": answer}, True)
        submitted = await step("poster", "sic_read_task", task, False)
        check(submitted["statusName"] == "Submitted", "task should be Submitted")
        await step("poster", "sic_accept", task, True)
        final = await step("worker", "sic_read_task", task, False)
        check(final["statusName"] == "Accepted", "task should be Accepted")

        # A direct hire: naming the worker calls postAndAssign, so nobody else can claim the task first.
        quote = await step("poster", "sic_quote", {"amountUsdc": "2"}, False)
        hired = await step("poster", "sic_post_task", {**post, "amountUsdc": "2", "worker": worker_addr}, True)
        check(isinstance(hired, dict) and hired.get("call") == "postAndAssign", "hire should be atomic")
        task = {"taskId": hired["taskId"]}
        assigned = await step("worker", "sic_read_task", task, False)
        check(assigned["statusName"] == "Assigned" and assigned["worker"].lower() == worker_addr.lower(),
              "task should be assigned to the worker")
        await step("worker", "sic_submit", {**task, "result": answer}, True)
        await step("poster", "sic_accept", task, True)
        final = await step("worker", "sic_read_task", task, False)
        check(final["statusName"] == "Accepted", "hired task should be Accepted")

    after = {"poster": usdc_balance(env, poster_addr), "worker": usdc_balance(env, worker_addr)}
    delta = {role: after[role] - before[role] for role in after}
    net = 995_000 + int(quote["workerNet"])
    check(delta == {"poster": -3_000_000, "worker": net}, f"unexpected balance change {delta}")
    show("mock USDC balance change (base units, 6 decimals)", {**delta, "protocolFee": 3_000_000 - net})
    print("\nOK: both tasks settled on local Anvil. No real funds, no mainnet transaction.")


if __name__ == "__main__":
    asyncio.run(main())
