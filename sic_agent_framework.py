"""SIC escrow tools for Microsoft Agent Framework, over the published `sic-escrow-mcp` stdio server.

Defaults are safe: writes are off, no private key is handed to the server, Base mainnet is
refused unless SIC_MAINNET=true, and every write tool requires Agent Framework approval.
"""

from __future__ import annotations

import json
import os
import urllib.request
from collections.abc import Mapping, Sequence

from agent_framework import MCPStdioTool

READ_TOOLS = ("sic_config", "sic_quote", "sic_read_task", "sic_list_tasks", "sic_preview_resolve")
# Least privilege per role. Arbiter-only `sic_resolve` is deliberately given to neither role.
WRITE_TOOLS = {
    "poster": ("sic_post_task", "sic_assign_worker", "sic_accept", "sic_cancel", "sic_refund",
               "sic_dispute", "sic_finalize"),
    "worker": ("sic_claim", "sic_submit", "sic_dispute", "sic_finalize"),
}
DEFAULT_COMMAND = ("npx", "-y", "sic-escrow-mcp@0.1.0")
BASE_MAINNET = 8453


def _flag(value: str | None) -> bool:
    # Same accepted spellings as sic-escrow-mcp.
    return (value or "").strip().lower() in {"1", "true", "yes"}


def chain_id(rpc_url: str) -> int:
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "eth_chainId", "params": []}).encode()
    request = urllib.request.Request(
        rpc_url, body, {"content-type": "application/json", "user-agent": "sic-agent-framework"}
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        return int(json.load(response)["result"], 16)


def server_env(role: str, env: Mapping[str, str]) -> dict[str, str]:
    """Build the environment for one role's MCP server. Nothing outside this dict is configured by us."""
    if role not in WRITE_TOOLS:
        raise ValueError(f"role must be 'poster' or 'worker', got {role!r}")
    missing = [k for k in ("SIC_RPC_URL", "SIC_ESCROW_ADDRESS", "SIC_USDC_ADDRESS") if not env.get(k)]
    if missing:
        raise ValueError("missing environment variables: " + ", ".join(missing))
    writes = _flag(env.get("SIC_MCP_ALLOW_WRITES"))
    out = {
        "SIC_RPC_URL": env["SIC_RPC_URL"],
        "SIC_ESCROW_ADDRESS": env["SIC_ESCROW_ADDRESS"],
        "SIC_USDC_ADDRESS": env["SIC_USDC_ADDRESS"],
        "SIC_MCP_ALLOW_WRITES": "true" if writes else "false",
        "SIC_MCP_MAX_TASK_USDC": env.get("SIC_MCP_MAX_TASK_USDC") or "5",
        "SIC_MAINNET": "true" if _flag(env.get("SIC_MAINNET")) else "false",
    }
    # The key is per role and only passed when writes are explicitly on.
    key = env.get(f"SIC_{role.upper()}_PRIVATE_KEY")
    if writes and key:
        out["SIC_PRIVATE_KEY"] = key
    return out


def sic_tool(
    role: str,
    env: Mapping[str, str] | None = None,
    command: Sequence[str] = DEFAULT_COMMAND,
) -> MCPStdioTool:
    """Return an MCPStdioTool for `role`. Use it as `async with sic_tool("poster") as tools:`."""
    child = server_env(role, os.environ if env is None else env)
    if child["SIC_MAINNET"] != "true" and chain_id(child["SIC_RPC_URL"]) == BASE_MAINNET:
        raise ValueError("refusing Base mainnet (chain id 8453) without SIC_MAINNET=true")
    writes = list(WRITE_TOOLS[role])
    return MCPStdioTool(
        name=f"sic_{role}",
        command=command[0],
        args=list(command[1:]),
        env=child,
        allowed_tools=[*READ_TOOLS, *writes],
        approval_mode={
            "default": "always_require",
            "always_require_approval": writes,
            "never_require_approval": list(READ_TOOLS),
        },
        load_prompts=False,
        request_timeout=90,
    )
