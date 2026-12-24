"""Runs demo/silent.py, which checks its own balances and statuses. Run via `./demo.sh test`."""

import asyncio
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "demo")]

import silent  # noqa: E402

pytestmark = pytest.mark.skipif("SIC_ESCROW_ADDRESS" not in os.environ, reason="needs ./demo.sh test")


def test_silent_poster_and_silent_worker(capsys):
    url = os.environ["SIC_RPC_URL"]
    snapshot = silent.rpc(url, "evm_snapshot")
    try:
        asyncio.run(silent.main())
    finally:
        # Puts the clock back too, so other tests can keep using relative deadlines.
        assert silent.rpc(url, "evm_revert", snapshot) is True
    assert "a silent poster cannot keep the payment" in capsys.readouterr().out
