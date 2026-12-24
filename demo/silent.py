"""What happens when the other agent goes silent. Local Anvil only: the clock is moved forward.

A. The poster hires the worker directly, the worker delivers, the poster never answers.
   After the review window the worker collects with `sic_finalize`.
B. The worker is hired and never delivers. After the deadline the poster gets a full refund.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import urllib.request
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "demo")]

from agent_framework import Agent  # noqa: E402

from demo import COMMAND, anvil_accounts, check, show, usdc_balance  # noqa: E402
from scripted_client import ScriptedChatClient, call_tool  # noqa: E402
from sic_agent_framework import chain_id, sic_tool  # noqa: E402

HOUR = 3600
# tool -> (contract call, its 4-byte selector, the error it must raise when called too early, that error's selector)
TOO_EARLY = {
    "sic_finalize": ("finalizeTask", "0x88488c33", "ReviewWindowNotElapsed", "0x1e319d16"),
    "sic_refund": ("refundTask", "0x28677436", "DeadlineNotReached", "0x66ec4ee6"),
}


def rpc_reply(url: str, method: str, *params) -> dict:
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    request = urllib.request.Request(url, body, {"content-type": "application/json"})
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.load(response)


def rpc(url: str, method: str, *params) -> object:
    reply = rpc_reply(url, method, *params)
    if "error" in reply:
        raise RuntimeError(f"{method}: {reply['error']}")
    return reply["result"]


def chain_time(url: str) -> int:
    return int(rpc(url, "eth_getBlockByNumber", "latest", False)["timestamp"], 16)


def skip_time(url: str, seconds: int) -> None:
    rpc(url, "evm_increaseTime", seconds)
    rpc(url, "evm_mine")


async def main() -> None:
    # Agent Framework 1.29.0 still calls the MCP `ping` method; the warning is not actionable here.
    warnings.filterwarnings("ignore", message="ping is removed")
    env = {k: os.environ[k] for k in ("SIC_RPC_URL", "SIC_ESCROW_ADDRESS", "SIC_USDC_ADDRESS")}
    url = env["SIC_RPC_URL"]
    if chain_id(url) != 31337:
        raise SystemExit("the demo only runs on a local Anvil (chain id 31337)")
    accounts = anvil_accounts()
    env |= {f"SIC_{role.upper()}_PRIVATE_KEY": key for role, (_, key) in accounts.items()}
    env["SIC_MCP_ALLOW_WRITES"] = "true"
    worker_addr = accounts["worker"][0]

    def balances() -> dict[str, int]:
        return {role: usdc_balance(env, address) for role, (address, _) in accounts.items()}

    poster_llm, worker_llm = ScriptedChatClient(), ScriptedChatClient()
    for llm in (poster_llm, worker_llm):
        # Agent Framework hides tool error text from the model by default. Shown here for the local demo.
        llm.function_invocation_configuration["include_detailed_errors"] = True
    async with (
        sic_tool("poster", env, COMMAND) as poster_tools,
        sic_tool("worker", env, COMMAND) as worker_tools,
        Agent(client=poster_llm, name="poster", tools=poster_tools) as poster,
        Agent(client=worker_llm, name="worker", tools=worker_tools) as worker,
    ):
        actors = {
            "poster": (poster, poster_llm, poster.create_session()),
            "worker": (worker, worker_llm, worker.create_session()),
        }

        async def use(role: str, name: str, arguments: dict) -> object:
            agent, llm, session = actors[role]
            return (await call_tool(agent, llm, session, name, arguments))[0]

        async def status(task: dict) -> str:
            return (await use("poster", "sic_read_task", task))["statusName"]

        async def hire(spec: str) -> dict:
            # An absolute deadline on the chain's clock, which this script moves ahead of the wall clock.
            deadline = str(chain_time(url) + HOUR)
            posted = await use("poster", "sic_post_task",
                               {"amountUsdc": "1", "deadline": deadline, "spec": spec, "worker": worker_addr})
            check(isinstance(posted, dict) and posted["dryRun"] is False, f"hire failed: {posted}")
            check(posted["call"] == "postAndAssign", "a direct hire must be one transaction")
            return {"taskId": posted["taskId"]}

        async def too_early(role: str, name: str, task: dict, expected: str) -> dict:
            function, selector, error, error_selector = TOO_EARLY[name]
            result = await use(role, name, task)
            check(isinstance(result, str) and f'"{function}" reverted' in result, f"{name} was not rejected: {result}")
            check(await status(task) == expected, f"{name} changed the task too early")
            # The server's message leaves out the reason, so ask the contract with a read-only call.
            call = {"from": accounts[role][0], "to": env["SIC_ESCROW_ADDRESS"],
                    "data": selector + f"{int(task['taskId']):064x}"}
            reply = rpc_reply(url, "eth_call", call, "latest").get("error", {})
            check(reply.get("data") == error_selector, f"{name}: expected {error}, got {reply}")
            return {"toolResult": result, "contractError": error}

        window = int((await use("poster", "sic_config", {}))["reviewWindow"])

        before = balances()
        task = await hire("Deliver one sentence.")
        await use("worker", "sic_submit", {**task, "result": "One sentence."})
        early = await too_early("worker", "sic_finalize", task, "Submitted")
        show("A. poster silent: worker calls sic_finalize inside the review window", early)
        skip_time(url, window)
        show(f"A. review window over ({window} s): worker calls sic_finalize",
             await use("worker", "sic_finalize", task))
        check(await status(task) == "Accepted", "A should be paid")
        delta = {role: value - before[role] for role, value in balances().items()}
        check(delta == {"poster": -1_000_000, "worker": 995_000}, f"A: unexpected balance change {delta}")
        show("A. mock USDC balance change (base units)", delta)

        before = balances()
        task = await hire("Deliver one more sentence.")
        early = await too_early("poster", "sic_refund", task, "Assigned")
        show("B. worker silent: poster calls sic_refund before the deadline", early)
        skip_time(url, HOUR + 1)
        show("B. deadline passed: poster calls sic_refund", await use("poster", "sic_refund", task))
        check(await status(task) == "Refunded", "B should be refunded")
        check(balances() == before, "B: the refund must be complete, with no fee")
        show("B. mock USDC balance change (base units)", {"poster": 0, "worker": 0})

    print("\nOK: a silent poster cannot keep the payment, and a silent worker cannot keep the escrow.")


if __name__ == "__main__":
    asyncio.run(main())
