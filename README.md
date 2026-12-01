# docker-mcp-lite

A small [Model Context Protocol](https://modelcontextprotocol.io) server that lets an AI assistant look at your Docker containers: list them, inspect them, read their logs and check resource usage. It is read-only by default; restarting a container only works for names you allow.

[![CI](https://github.com/umair935/docker-mcp-lite/actions/workflows/ci.yml/badge.svg)](https://github.com/umair935/docker-mcp-lite/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat&logo=python&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-2496ED?style=flat&logo=docker&logoColor=white)
![MCP](https://img.shields.io/badge/MCP-stdio-555?style=flat)
![Dependencies](https://img.shields.io/badge/dependencies-none-success?style=flat)
![License](https://img.shields.io/badge/license-MIT-blue?style=flat)

Ask things like "why does the worker container keep restarting?" and the assistant can check the restart count, exit code and the last log lines itself instead of asking you to paste them.

## Tools

| Tool | What it does | Changes anything? |
|---|---|---|
| `list_containers` | Name, short ID, image, state, status and ports. Running only unless `all=true`. | No |
| `inspect_container` | State, health, restart count and policy, exit code, OOM kill, command, networks, mounts, environment keys | No |
| `container_logs` | Last `tail` lines (default 100, max 500) of stdout and stderr | No |
| `container_stats` | One-off CPU %, memory, network and process count | No |
| `restart_container` | Restarts a container and reports its new state | Yes, only if allowed |

## Safety

The Docker socket is powerful: anything that can talk to it can control the host. This server keeps the surface small on purpose.

- Only the five tools above exist. There is no exec, no run, no delete, no image pull.
- `restart_container` refuses unless the container's name is in `DOCKER_MCP_ALLOW_RESTART`. Passing an ID does not get around the list, because the real name is looked up first.
- Environment variable values are hidden in `inspect_container`. With `DOCKER_MCP_SHOW_ENV=1` they are shown, except keys that look like secrets (`PASS`, `SECRET`, `TOKEN`, `KEY`, `CREDENTIAL`, `AUTH`), which stay hidden.
- Log output is capped at 500 lines and 20,000 characters per call.
- Every tool carries MCP annotations (`readOnlyHint`, `destructiveHint`) so clients can ask before running the restart tool.

## Install

Requires Python 3.10 or newer and access to the Docker socket. There are no dependencies.

```bash
pipx install git+https://github.com/umair935/docker-mcp-lite
# or, from a clone
python -m docker_mcp --version
```

### Claude Desktop

Add this to `claude_desktop_config.json` (Settings → Developer → Edit config):

```json
{
  "mcpServers": {
    "docker": {
      "command": "docker-mcp-lite",
      "env": {
        "DOCKER_MCP_ALLOW_RESTART": "api,worker"
      }
    }
  }
}
```

### Claude Code

```bash
claude mcp add docker -e DOCKER_MCP_ALLOW_RESTART=api,worker -- docker-mcp-lite
```

### Running from the Docker image

```bash
docker build -t docker-mcp-lite .
```

```json
{
  "mcpServers": {
    "docker": {
      "command": "docker",
      "args": ["run", "-i", "--rm", "-v", "/var/run/docker.sock:/var/run/docker.sock", "docker-mcp-lite"]
    }
  }
}
```

Any other MCP client that can start a stdio server works the same way: run `docker-mcp-lite` (or `python -m docker_mcp`) as the command.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `DOCKER_HOST` | `unix:///var/run/docker.sock` | Docker socket. Only `unix://` is supported. |
| `DOCKER_MCP_ALLOW_RESTART` | empty | Comma-separated container names that may be restarted, or `*` for all |
| `DOCKER_MCP_SHOW_ENV` | `0` | Set to `1` to show non-secret environment values |

## How it works

```
MCP client  <-- JSON-RPC over stdin/stdout -->  docker_mcp.server
                                                     |
                                                docker_mcp.tools  (formatting, limits, allowlist)
                                                     |
                                              docker_mcp.docker_api  (HTTP over the Unix socket)
                                                     |
                                              Docker Engine API
```

- `server.py` implements the stdio transport: newline-delimited JSON-RPC 2.0 with `initialize` (version negotiation for 2024-11-05 through 2025-11-25), `ping`, `tools/list` and `tools/call`. Logs go to stderr so they never corrupt the protocol stream.
- `docker_api.py` speaks HTTP to the Docker socket with `http.client` and decodes Docker's multiplexed log frames.
- Tool failures (unknown container, Docker not running, restart not allowed) come back as tool results with `isError: true`, so the assistant can read the message and react. Protocol mistakes (unknown method or tool) return JSON-RPC errors.

## Development

```bash
python -m unittest -v
```

The tests run against a fake Docker daemon (`tests/fake_docker.py`) that serves the real Engine API endpoints over a temporary Unix socket, plus an end-to-end test that starts the server as a subprocess and talks to it over stdio. No Docker installation is needed.

`examples/smoke_test.py <container>` runs every tool against a real daemon. CI uses it with a throwaway nginx container, then builds the image and talks to the server running inside it.

## License

MIT
