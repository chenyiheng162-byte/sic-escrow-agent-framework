"""examples/chat.py as a user runs it: default npx server, real OpenAI adapter, stub model endpoint, local Anvil."""

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from test_anvil import ROOT, anvil_accounts, env, usdc_balance

pytestmark = pytest.mark.skipif("SIC_ESCROW_ADDRESS" not in os.environ, reason="needs ./demo.sh test")


@pytest.fixture
def stub_model():
    """Answers like a chat-completions endpoint: first a sic_post_task call, then text."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["content-length"])))
            seen.append(request)
            if any(m["role"] == "tool" for m in request["messages"]):
                message, reason = {"role": "assistant", "content": "finished"}, "stop"
            else:
                arguments = json.dumps({"amountUsdc": "1", "inSeconds": "3600", "spec": "stub task"})
                call = {"id": "call_1", "type": "function", "function": {"name": "sic_post_task", "arguments": arguments}}
                message, reason = {"role": "assistant", "content": None, "tool_calls": [call]}, "tool_calls"
            body = json.dumps({
                "id": "stub", "object": "chat.completion", "created": 0, "model": "stub",
                "choices": [{"index": 0, "message": message, "finish_reason": reason}],
            }).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/v1", seen
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("answer, spent", [("yes\n", 1_000_000), ("no\n", 0), ("", 0)])
def test_writes_follow_the_typed_answer(stub_model, answer, spent):
    url, seen = stub_model
    settings, poster = env(True), anvil_accounts()["poster"]
    before = usdc_balance(settings, poster[0])
    run = subprocess.run(
        [sys.executable, str(ROOT / "examples" / "chat.py"), "poster", "Post a 1 USDC task."],
        env={**os.environ, **settings, "OPENAI_API_KEY": "stub", "OPENAI_MODEL": "stub", "OPENAI_BASE_URL": url},
        input=answer, capture_output=True, text=True, timeout=240,
    )
    assert run.returncode == 0, run.stderr
    assert "Approve sic_post_task?" in run.stdout and "finished" in run.stdout
    assert before - usdc_balance(settings, poster[0]) == spent
    assert "sic_post_task" in {t["function"]["name"] for t in seen[0]["tools"]}
    assert poster[1][2:] not in run.stdout + run.stderr + json.dumps(seen)
