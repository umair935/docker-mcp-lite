"""Drive the server over stdio against a real Docker daemon.

Usage: python examples/smoke_test.py <container-name>
Used in CI with a throwaway nginx container; also handy to check your own setup.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    name = sys.argv[1] if len(sys.argv) > 1 else "mcp-smoke"
    env = {**os.environ, "DOCKER_MCP_ALLOW_RESTART": name, "PYTHONPATH": str(ROOT)}
    proc = subprocess.Popen([sys.executable, "-m", "docker_mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            text=True, env=env, cwd=ROOT)
    next_id = 0

    def request(method, params=None):
        nonlocal next_id
        next_id += 1
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": next_id, "method": method, "params": params or {}}) + "\n")
        proc.stdin.flush()
        reply = json.loads(proc.stdout.readline())
        if "error" in reply:
            raise SystemExit(f"{method} failed: {reply['error']}")
        return reply["result"]

    def tool(name_, **args):
        result = request("tools/call", {"name": name_, "arguments": args})
        text = result["content"][0]["text"]
        print(f"--- {name_} {args or ''}\n{text}\n")
        if result["isError"]:
            raise SystemExit(f"{name_} returned an error")
        return text

    init = request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                  "clientInfo": {"name": "smoke-test", "version": "1"}})
    proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
    print("Connected to", init["serverInfo"])

    assert name in tool("list_containers")
    assert "State: running" in tool("inspect_container", container=name)
    tool("container_logs", container=name, tail=20)
    assert "CPU" in tool("container_stats", container=name)
    assert "Current state: running" in tool("restart_container", container=name)

    proc.stdin.close()
    proc.wait(timeout=10)
    print("Smoke test passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
