import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from sic_agent_framework import READ_TOOLS, WRITE_TOOLS, server_env, sic_tool  # noqa: E402

ENV = {
    "SIC_RPC_URL": "http://127.0.0.1:1",
    "SIC_ESCROW_ADDRESS": "0x" + "1" * 40,
    "SIC_USDC_ADDRESS": "0x" + "2" * 40,
    "SIC_POSTER_PRIVATE_KEY": "poster-placeholder",
    "SIC_WORKER_PRIVATE_KEY": "worker-placeholder",
}


def test_read_only_by_default_and_no_key():
    child = server_env("poster", ENV)
    assert child["SIC_MCP_ALLOW_WRITES"] == "false"
    assert child["SIC_MAINNET"] == "false"
    assert "SIC_PRIVATE_KEY" not in child
    assert "placeholder" not in json.dumps(child)


def test_each_role_only_gets_its_own_key():
    child = server_env("worker", {**ENV, "SIC_MCP_ALLOW_WRITES": "true"})
    assert child["SIC_PRIVATE_KEY"] == "worker-placeholder"
    assert "poster-placeholder" not in json.dumps(child)


def test_bad_role_and_missing_config():
    with pytest.raises(ValueError, match="role"):
        server_env("arbiter", ENV)
    with pytest.raises(ValueError, match="SIC_RPC_URL"):
        server_env("poster", {})


def test_role_tool_sets():
    assert "sic_resolve" not in {*READ_TOOLS, *WRITE_TOOLS["poster"], *WRITE_TOOLS["worker"]}
    assert not {"sic_post_task", "sic_accept"} & set(WRITE_TOOLS["worker"])
    assert not {"sic_claim", "sic_submit"} & set(WRITE_TOOLS["poster"])


@pytest.fixture
def fake_mainnet_rpc():
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["content-length"]))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"jsonrpc":"2.0","id":1,"result":"0x2105"}')

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def test_mainnet_refused_without_opt_in(fake_mainnet_rpc):
    env = {**ENV, "SIC_RPC_URL": fake_mainnet_rpc}
    with pytest.raises(ValueError, match="8453"):
        sic_tool("poster", env)
    with pytest.raises(ValueError, match="8453"):
        sic_tool("poster", {**env, "SIC_MAINNET": "false"})
    assert sic_tool("poster", {**env, "SIC_MAINNET": "true"}).name == "sic_poster"  # constructed, not started
