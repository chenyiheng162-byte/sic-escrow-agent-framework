"""Read the live SIC board on Base mainnet through `sic_tool`. No key, no writes.

    SIC_MAINNET=true python examples/read_mainnet.py
"""

import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sic_agent_framework import sic_tool

LIVE = {
    "SIC_RPC_URL": "https://base-rpc.publicnode.com",
    "SIC_ESCROW_ADDRESS": "0x6a156bb17046cb941b79ac7691b242163f98a472",
    "SIC_USDC_ADDRESS": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
}


async def main() -> None:
    # Only the public settings above and the explicit mainnet opt-in: writes stay off.
    env = {**LIVE, "SIC_MAINNET": os.environ.get("SIC_MAINNET", "")}
    command = tuple(sys.argv[1:]) or ("npx", "-y", "sic-escrow-mcp@0.1.0")
    async with sic_tool("worker", env=env, command=command) as tools:
        config = await read(tools, "sic_config")
        for key in ("chainId", "escrow", "usdc", "feeBps", "nextTaskId", "totalEscrowedUsdc", "writesEnabled", "signer"):
            print(f"{key}: {config[key]}")
        tasks = await read(tools, "sic_list_tasks")
        # `amount` is what the contract still holds for a task, so settled tasks show 0.
        print(f"\n{len(tasks)} tasks (id, status, USDC still in escrow, worker)")
        for task in tasks:
            print(f"{task['id']:>4}  {task['status']:<10} {task['amountUsdc']}  {task['worker']}")
        if tasks:
            newest = max(tasks, key=lambda task: int(task["id"]))
            print(f"\nsic_read_task {newest['id']}")
            print(json.dumps(await read(tools, "sic_read_task", taskId=newest["id"]), indent=2))


async def read(tools, name: str, **args):
    result = await tools.call_tool(name, **args)
    text = result if isinstance(result, str) else "".join(c.text or "" for c in result)
    return json.loads(text)


if __name__ == "__main__":
    asyncio.run(main())
