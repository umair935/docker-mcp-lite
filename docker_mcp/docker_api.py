"""Minimal Docker Engine API client over a Unix socket, using only the standard library."""
from __future__ import annotations

import http.client
import json
import os
import socket
import struct
from urllib.parse import quote, urlencode

DEFAULT_SOCKET = "/var/run/docker.sock"


class DockerError(Exception):
    """Raised when the Docker daemon returns an error or cannot be reached."""


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(self._path)
        except OSError:
            sock.close()
            raise
        self.sock = sock


def socket_path_from_env() -> str:
    host = os.environ.get("DOCKER_HOST", "")
    if not host:
        return DEFAULT_SOCKET
    if host.startswith("unix://"):
        return host[len("unix://"):]
    raise DockerError(f"Only unix:// sockets are supported, got DOCKER_HOST={host!r}")


class DockerClient:
    def __init__(self, socket_path: str | None = None, timeout: float = 15.0):
        self.socket_path = socket_path or socket_path_from_env()
        self.timeout = timeout

    def _request(self, method: str, path: str, params: dict | None = None) -> tuple[int, bytes, str]:
        if params:
            path = f"{path}?{urlencode(params)}"
        conn = _UnixConnection(self.socket_path, self.timeout)
        try:
            conn.request(method, path, headers={"Host": "docker"})
            resp = conn.getresponse()
            return resp.status, resp.read(), resp.getheader("Content-Type", "")
        except FileNotFoundError:
            raise DockerError(f"Docker socket not found at {self.socket_path}. Is Docker running?") from None
        except PermissionError:
            raise DockerError(f"No permission to open {self.socket_path}. Add your user to the docker group.") from None
        except (ConnectionError, socket.timeout, OSError) as e:
            raise DockerError(f"Could not talk to Docker: {e}") from None
        finally:
            conn.close()

    def _json(self, method: str, path: str, params: dict | None = None):
        status, body, _ = self._request(method, path, params)
        if status >= 400:
            raise DockerError(_error_message(status, body))
        return json.loads(body) if body else None

    # --- endpoints -------------------------------------------------------

    def version(self) -> dict:
        return self._json("GET", "/version")

    def containers(self, all_: bool = False) -> list[dict]:
        return self._json("GET", "/containers/json", {"all": int(all_)})

    def inspect(self, name: str) -> dict:
        return self._json("GET", f"/containers/{quote(name, safe='')}/json")

    def stats(self, name: str) -> dict:
        return self._json("GET", f"/containers/{quote(name, safe='')}/stats", {"stream": "false"})

    def logs(self, name: str, tail: int, timestamps: bool = False) -> str:
        info = self.inspect(name)  # also gives a clean 404 for unknown names
        params = {"stdout": 1, "stderr": 1, "tail": tail, "timestamps": int(timestamps)}
        status, body, _ = self._request("GET", f"/containers/{quote(name, safe='')}/logs", params)
        if status >= 400:
            raise DockerError(_error_message(status, body))
        tty = bool(info.get("Config", {}).get("Tty"))
        return body.decode("utf-8", "replace") if tty else demux(body)

    def restart(self, name: str, timeout: int = 10) -> None:
        status, body, _ = self._request("POST", f"/containers/{quote(name, safe='')}/restart", {"t": timeout})
        if status >= 400:
            raise DockerError(_error_message(status, body))


def demux(raw: bytes) -> str:
    """Decode Docker's multiplexed log stream (8-byte header per frame) into text."""
    out = []
    i = 0
    while i + 8 <= len(raw):
        stream, size = raw[i], struct.unpack(">I", raw[i + 4:i + 8])[0]
        if stream not in (0, 1, 2):  # not multiplexed after all
            return raw.decode("utf-8", "replace")
        out.append(raw[i + 8:i + 8 + size])
        i += 8 + size
    if i < len(raw):
        out.append(raw[i:])
    return b"".join(out).decode("utf-8", "replace")


def _error_message(status: int, body: bytes) -> str:
    try:
        msg = json.loads(body).get("message", "")
    except (ValueError, AttributeError):
        msg = body.decode("utf-8", "replace").strip()
    return f"Docker returned {status}: {msg or 'no details'}"
