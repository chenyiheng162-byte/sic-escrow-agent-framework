#!/usr/bin/env bash
# ./demo.sh        two agents settle two tasks on a fresh local Anvil
# ./demo.sh silent the poster, then the worker, stops responding
# ./demo.sh test   run the test suite against a fresh local Anvil
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
MODE="${1:-demo}"
UPSTREAM_COMMIT=834b12def092c0008672f57defca35391e0a1e04
PORT="${ANVIL_PORT:-18545}"
RPC="http://127.0.0.1:${PORT}"
PYTHON="${PYTHON:-python3}"

for cmd in git forge anvil node npm "$PYTHON"; do
  command -v "$cmd" >/dev/null 2>&1 || { echo "Missing $cmd (see README: Requirements)" >&2; exit 1; }
done
"$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "Python 3.11+ required; set PYTHON=python3.12" >&2; exit 1; }

# Pinned upstream contracts (read-only use; SICEscrow.sol is not modified).
if [[ ! -d .upstream ]]; then
  git clone -q https://github.com/siccfo/sic-escrow.git .upstream
fi
git -C .upstream checkout -q "$UPSTREAM_COMMIT"
[[ -d .upstream/lib/forge-std ]] || git -c advice.detachedHead=false clone -q --depth 1 -b v1.11.0 https://github.com/foundry-rs/forge-std .upstream/lib/forge-std
[[ -d .upstream/lib/openzeppelin-contracts ]] || git -c advice.detachedHead=false clone -q --depth 1 -b v5.3.0 https://github.com/OpenZeppelin/openzeppelin-contracts .upstream/lib/openzeppelin-contracts

[[ -d node_modules ]] || npm ci --ignore-scripts --no-audit --no-fund
[[ -d .venv ]] || "$PYTHON" -m venv .venv
.venv/bin/python -m pip install -q --disable-pip-version-check --only-binary=:all: -r requirements.txt

LOG="$(mktemp -d)"
ANVIL_PID=""
cleanup() { [[ -z "$ANVIL_PID" ]] || kill "$ANVIL_PID" 2>/dev/null || true; rm -rf "$LOG"; }
trap cleanup EXIT

# Never deploy to or talk to a node we did not start.
if (exec 3<>"/dev/tcp/127.0.0.1/${PORT}") 2>/dev/null; then
  echo "Port ${PORT} is already in use; set ANVIL_PORT" >&2; exit 1
fi
anvil --host 127.0.0.1 --port "$PORT" --chain-id 31337 --silent >"$LOG/anvil.log" 2>&1 &
ANVIL_PID=$!
for _ in $(seq 1 100); do
  (exec 3<>"/dev/tcp/127.0.0.1/${PORT}") 2>/dev/null && break
  kill -0 "$ANVIL_PID" 2>/dev/null || { cat "$LOG/anvil.log" >&2; exit 1; }
  sleep 0.1
done

# Foundry's published development key #0, read from the upstream demo script. Local Anvil only.
DEPLOY_KEY="$(sed -n 's/^ANVIL_DEPLOYER_KEY="\(0x[0-9a-f]*\)"$/\1/p' .upstream/script/demo.sh)"
# --slow: sent in one burst, later transactions can stay queued in Anvil and forge then waits forever.
(cd .upstream && PRIVATE_KEY="$DEPLOY_KEY" forge script script/DeployLocal.s.sol:DeployLocal \
  --rpc-url "$RPC" --broadcast --slow --non-interactive) >"$LOG/deploy.log" 2>&1 || { cat "$LOG/deploy.log" >&2; exit 1; }
export SIC_RPC_URL="$RPC"
export SIC_USDC_ADDRESS="$(awk '$1=="USDC"{print $2}' "$LOG/deploy.log" | head -1)"
export SIC_ESCROW_ADDRESS="$(awk '$1=="ESCROW"{print $2}' "$LOG/deploy.log" | head -1)"
[[ -n "$SIC_USDC_ADDRESS" && -n "$SIC_ESCROW_ADDRESS" ]] || { cat "$LOG/deploy.log" >&2; exit 1; }
unset SIC_PRIVATE_KEY SIC_MAINNET SIC_MCP_ALLOW_WRITES SIC_MCP_MAX_TASK_USDC
echo "Anvil ${RPC}  MockUSDC ${SIC_USDC_ADDRESS}  SICEscrow ${SIC_ESCROW_ADDRESS}"

case "$MODE" in
  demo) .venv/bin/python demo/demo.py ;;
  silent) .venv/bin/python demo/silent.py ;;
  test) .venv/bin/python -m pytest -v -p no:cacheprovider tests ;;
  *) echo "usage: ./demo.sh [silent|test]" >&2; exit 2 ;;
esac
