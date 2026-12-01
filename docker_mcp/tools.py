"""Tool definitions exposed over MCP and their implementations."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Callable

from .docker_api import DockerClient, DockerError

MAX_LOG_LINES = 500
MAX_LOG_CHARS = 20_000
SECRET_HINTS = ("PASS", "SECRET", "TOKEN", "KEY", "CREDENTIAL", "AUTH")


class ToolError(Exception):
    """A problem the assistant should see as a tool result, not a protocol error."""


@dataclass
class Settings:
    allow_restart: set[str] = field(default_factory=set)
    show_env: bool = False

    @classmethod
    def from_env(cls) -> "Settings":
        raw = os.environ.get("DOCKER_MCP_ALLOW_RESTART", "")
        names = {n.strip().lstrip("/") for n in raw.split(",") if n.strip()}
        return cls(allow_restart=names, show_env=os.environ.get("DOCKER_MCP_SHOW_ENV") == "1")

    def can_restart(self, name: str) -> bool:
        return "*" in self.allow_restart or name in self.allow_restart


@dataclass
class Tool:
    name: str
    title: str
    description: str
    schema: dict
    handler: Callable[[DockerClient, Settings, dict], str]
    read_only: bool = True

    def definition(self) -> dict:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.schema,
            "annotations": {
                "readOnlyHint": self.read_only,
                "destructiveHint": False,
                "idempotentHint": self.read_only,
                "openWorldHint": False,
            },
        }


def _name_arg(args: dict) -> str:
    name = args.get("container")
    if not isinstance(name, str) or not name.strip():
        raise ToolError("Pass the container name or ID in the 'container' argument.")
    return name.strip().lstrip("/")


def _short(cid: str) -> str:
    return cid[:12]


# --- handlers ------------------------------------------------------------

def list_containers(docker: DockerClient, settings: Settings, args: dict) -> str:
    rows = docker.containers(all_=bool(args.get("all", False)))
    if not rows:
        return "No containers found." if args.get("all") else "No running containers. Pass all=true to include stopped ones."
    lines = []
    for c in rows:
        name = (c.get("Names") or ["?"])[0].lstrip("/")
        ports = ", ".join(
            f"{p.get('PublicPort')}->{p.get('PrivatePort')}/{p.get('Type')}" if p.get("PublicPort")
            else f"{p.get('PrivatePort')}/{p.get('Type')}"
            for p in c.get("Ports") or []
        )
        restart = " (restart allowed)" if settings.can_restart(name) else ""
        lines.append(
            f"- {name} [{_short(c.get('Id', ''))}] image={c.get('Image')} state={c.get('State')} "
            f"status=\"{c.get('Status')}\"" + (f" ports={ports}" if ports else "") + restart
        )
    return f"{len(rows)} container(s):\n" + "\n".join(lines)


def inspect_container(docker: DockerClient, settings: Settings, args: dict) -> str:
    info = docker.inspect(_name_arg(args))
    state = info.get("State", {})
    config = info.get("Config", {})
    host = info.get("HostConfig", {})
    nets = info.get("NetworkSettings", {}).get("Networks", {}) or {}
    health = (state.get("Health") or {}).get("Status")

    env_lines = []
    for item in config.get("Env") or []:
        key, _, value = item.partition("=")
        if settings.show_env and not any(h in key.upper() for h in SECRET_HINTS):
            env_lines.append(f"  {key}={value}")
        else:
            env_lines.append(f"  {key}=<hidden>")

    mounts = [f"  {m.get('Source')} -> {m.get('Destination')} ({'rw' if m.get('RW') else 'ro'})" for m in info.get("Mounts") or []]
    parts = [
        f"Name: {info.get('Name', '').lstrip('/')}",
        f"ID: {_short(info.get('Id', ''))}",
        f"Image: {config.get('Image')}",
        f"State: {state.get('Status')}" + (f", health: {health}" if health else ""),
        f"Started: {state.get('StartedAt')}",
        f"Restart count: {info.get('RestartCount', 0)}, policy: {(host.get('RestartPolicy') or {}).get('Name') or 'no'}",
        f"Exit code: {state.get('ExitCode')}" + (f", error: {state.get('Error')}" if state.get("Error") else ""),
        f"OOM killed: {state.get('OOMKilled', False)}",
        f"Command: {' '.join(config.get('Cmd') or [])}",
        "Networks: " + (", ".join(f"{n} ({v.get('IPAddress') or 'no IP'})" for n, v in nets.items()) or "none"),
        "Mounts:\n" + ("\n".join(mounts) if mounts else "  none"),
        "Environment (values hidden unless DOCKER_MCP_SHOW_ENV=1; secret-looking keys always hidden):\n"
        + ("\n".join(env_lines) if env_lines else "  none"),
    ]
    return "\n".join(parts)


def container_logs(docker: DockerClient, settings: Settings, args: dict) -> str:
    name = _name_arg(args)
    tail = args.get("tail", 100)
    if not isinstance(tail, int) or tail < 1:
        raise ToolError("'tail' must be a positive integer.")
    tail = min(tail, MAX_LOG_LINES)
    text = docker.logs(name, tail=tail, timestamps=bool(args.get("timestamps", False)))
    if not text.strip():
        return f"No log output for {name}."
    if len(text) > MAX_LOG_CHARS:
        text = "[earlier output truncated]\n" + text[-MAX_LOG_CHARS:]
    return f"Last {tail} lines from {name}:\n{text}"


def container_stats(docker: DockerClient, settings: Settings, args: dict) -> str:
    name = _name_arg(args)
    s = docker.stats(name)
    cpu = s.get("cpu_stats", {})
    pre = s.get("precpu_stats", {})
    cpu_delta = cpu.get("cpu_usage", {}).get("total_usage", 0) - pre.get("cpu_usage", {}).get("total_usage", 0)
    sys_delta = cpu.get("system_cpu_usage", 0) - pre.get("system_cpu_usage", 0)
    cpus = cpu.get("online_cpus") or len(cpu.get("cpu_usage", {}).get("percpu_usage") or []) or 1
    cpu_pct = (cpu_delta / sys_delta) * cpus * 100 if sys_delta > 0 and cpu_delta > 0 else 0.0

    mem = s.get("memory_stats", {})
    cache = (mem.get("stats") or {}).get("inactive_file", 0)
    used = max(mem.get("usage", 0) - cache, 0)
    limit = mem.get("limit", 0)
    mem_pct = used / limit * 100 if limit else 0.0

    rx = sum(n.get("rx_bytes", 0) for n in (s.get("networks") or {}).values())
    tx = sum(n.get("tx_bytes", 0) for n in (s.get("networks") or {}).values())
    return (
        f"{name}: CPU {cpu_pct:.1f}%, memory {_mib(used)} / {_mib(limit)} ({mem_pct:.1f}%), "
        f"network rx {_mib(rx)} tx {_mib(tx)}, processes {s.get('pids_stats', {}).get('current', '?')}"
    )


def restart_container(docker: DockerClient, settings: Settings, args: dict) -> str:
    name = _name_arg(args)
    real_name = docker.inspect(name).get("Name", "").lstrip("/")
    if not settings.can_restart(real_name):
        raise ToolError(
            f"Restarting {real_name} is not allowed. Add it to DOCKER_MCP_ALLOW_RESTART "
            "(comma-separated names, or * for all) in the server configuration."
        )
    docker.restart(real_name)
    state = docker.inspect(real_name).get("State", {}).get("Status")
    return f"Restarted {real_name}. Current state: {state}."


def _mib(n: float) -> str:
    return f"{n / 1024 / 1024:.1f} MiB"


_container_prop = {"container": {"type": "string", "description": "Container name or ID"}}

TOOLS = [
    Tool(
        "list_containers", "List containers",
        "List Docker containers with image, state, status and ports. Running only unless all=true.",
        {"type": "object", "properties": {"all": {"type": "boolean", "description": "Include stopped containers", "default": False}}},
        list_containers,
    ),
    Tool(
        "inspect_container", "Inspect container",
        "Show state, health, restart count, exit code, networks, mounts and environment keys of a container. "
        "Environment values are hidden by default.",
        {"type": "object", "properties": _container_prop, "required": ["container"]},
        inspect_container,
    ),
    Tool(
        "container_logs", "Read container logs",
        f"Return the last lines of a container's stdout and stderr (max {MAX_LOG_LINES} lines).",
        {"type": "object", "properties": {
            **_container_prop,
            "tail": {"type": "integer", "minimum": 1, "maximum": MAX_LOG_LINES, "default": 100},
            "timestamps": {"type": "boolean", "default": False},
        }, "required": ["container"]},
        container_logs,
    ),
    Tool(
        "container_stats", "Container resource usage",
        "One-off snapshot of CPU, memory, network and process count for a running container.",
        {"type": "object", "properties": _container_prop, "required": ["container"]},
        container_stats,
    ),
    Tool(
        "restart_container", "Restart container",
        "Restart a container. Only works for containers listed in DOCKER_MCP_ALLOW_RESTART.",
        {"type": "object", "properties": _container_prop, "required": ["container"]},
        restart_container,
        read_only=False,
    ),
]

TOOLS_BY_NAME = {t.name: t for t in TOOLS}


def call_tool(docker: DockerClient, settings: Settings, name: str, args: dict[str, Any]) -> tuple[str, bool]:
    """Run a tool. Returns (text, is_error)."""
    tool = TOOLS_BY_NAME[name]
    try:
        return tool.handler(docker, settings, args or {}), False
    except (ToolError, DockerError) as e:
        return str(e), True
