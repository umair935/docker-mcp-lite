"""A tiny fake Docker Engine API served over a Unix socket, for tests."""
import json
import os
import socketserver
import struct
import tempfile
import threading
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, unquote, urlparse

CONTAINERS = {
    "web": {
        "Id": "a1b2c3d4e5f6a7b8c9d0",
        "Name": "/web",
        "Image": "nginx:1.27",
        "State": {"Status": "running", "StartedAt": "2026-12-01T10:00:00Z", "ExitCode": 0, "OOMKilled": False,
                  "Health": {"Status": "healthy"}},
        "Config": {"Image": "nginx:1.27", "Tty": False, "Cmd": ["nginx", "-g", "daemon off;"],
                   "Env": ["APP_MODE=production", "DB_PASSWORD=hunter2"]},
        "HostConfig": {"RestartPolicy": {"Name": "unless-stopped"}},
        "RestartCount": 0,
        "Mounts": [{"Source": "/srv/site", "Destination": "/usr/share/nginx/html", "RW": False}],
        "NetworkSettings": {"Networks": {"frontend": {"IPAddress": "172.20.0.2"}}},
        "list": {"Names": ["/web"], "State": "running", "Status": "Up 2 hours (healthy)",
                 "Ports": [{"PrivatePort": 80, "PublicPort": 8080, "Type": "tcp"}]},
    },
    "worker": {
        "Id": "f0e1d2c3b4a59687",
        "Name": "/worker",
        "Image": "python:3.13-alpine",
        "State": {"Status": "exited", "StartedAt": "2026-12-01T09:00:00Z", "ExitCode": 1, "OOMKilled": False,
                  "Error": ""},
        "Config": {"Image": "python:3.13-alpine", "Tty": True, "Cmd": ["python", "worker.py"], "Env": []},
        "HostConfig": {"RestartPolicy": {"Name": "no"}},
        "RestartCount": 3,
        "Mounts": [],
        "NetworkSettings": {"Networks": {}},
        "list": {"Names": ["/worker"], "State": "exited", "Status": "Exited (1) 5 minutes ago", "Ports": []},
    },
}

STATS = {
    "cpu_stats": {"cpu_usage": {"total_usage": 1200}, "system_cpu_usage": 11000, "online_cpus": 2},
    "precpu_stats": {"cpu_usage": {"total_usage": 1000}, "system_cpu_usage": 10000},
    "memory_stats": {"usage": 60 * 1024 * 1024, "limit": 512 * 1024 * 1024, "stats": {"inactive_file": 10 * 1024 * 1024}},
    "networks": {"eth0": {"rx_bytes": 2 * 1024 * 1024, "tx_bytes": 1024 * 1024}},
    "pids_stats": {"current": 5},
}


def frame(stream: int, text: str) -> bytes:
    data = text.encode()
    return struct.pack(">BxxxI", stream, len(data)) + data


class Handler(BaseHTTPRequestHandler):
    server_version = "FakeDocker"

    def address_string(self):
        return "unix"

    def log_message(self, *args):
        pass

    def _send(self, code, body=b"", ctype="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _container(self, parts):
        c = CONTAINERS.get(unquote(parts[1]))
        if c is None:
            for v in CONTAINERS.values():
                if v["Id"].startswith(unquote(parts[1])):
                    return v
        return c

    def do_GET(self):
        url = urlparse(self.path)
        q = parse_qs(url.query)
        parts = url.path.strip("/").split("/")
        if url.path == "/containers/json":
            show_all = q.get("all", ["0"])[0] == "1"
            rows = [{"Id": c["Id"], "Image": c["Image"], **c["list"]}
                    for c in CONTAINERS.values() if show_all or c["State"]["Status"] == "running"]
            return self._send(200, rows)
        if len(parts) == 3 and parts[0] == "containers":
            c = self._container(parts)
            if c is None:
                return self._send(404, {"message": f"No such container: {unquote(parts[1])}"})
            if parts[-1] == "json":
                return self._send(200, {k: v for k, v in c.items() if k != "list"})
            if parts[-1] == "logs":
                self.server.log_queries.append(q)
                if c["Config"]["Tty"]:
                    return self._send(200, b"tty line one\ntty line two\n", "text/plain")
                body = frame(1, "GET / 200\n") + frame(2, "warn: slow upstream\n") + frame(1, "GET /health 200\n")
                return self._send(200, body, "application/vnd.docker.multiplexed-stream")
            if parts[-1] == "stats":
                return self._send(200, STATS)
        self._send(404, {"message": "page not found"})

    def do_POST(self):
        url = urlparse(self.path)
        parts = url.path.strip("/").split("/")
        if len(parts) == 3 and parts[0] == "containers" and parts[-1] == "restart":
            c = self._container(parts)
            if c is None:
                return self._send(404, {"message": f"No such container: {unquote(parts[1])}"})
            self.server.restarts.append(c["Name"].lstrip("/"))
            return self._send(204)
        self._send(404, {"message": "page not found"})


class FakeDocker:
    """Context manager that runs the fake daemon on a temporary socket."""

    def __enter__(self):
        self._dir = tempfile.mkdtemp()
        self.socket_path = os.path.join(self._dir, "docker.sock")
        self.server = socketserver.ThreadingUnixStreamServer(self.socket_path, Handler)
        self.server.restarts = []
        self.server.log_queries = []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        os.unlink(self.socket_path)
        os.rmdir(self._dir)
