import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from docker_mcp.docker_api import DockerClient, DockerError, demux
from docker_mcp.server import Server
from docker_mcp.tools import Settings, call_tool

from tests.fake_docker import FakeDocker, frame

ROOT = Path(__file__).resolve().parents[1]


class DemuxTests(unittest.TestCase):
    def test_joins_stdout_and_stderr_frames(self):
        raw = frame(1, "out\n") + frame(2, "err\n")
        self.assertEqual(demux(raw), "out\nerr\n")

    def test_plain_text_passes_through(self):
        self.assertEqual(demux(b"just text, not multiplexed\n"), "just text, not multiplexed\n")


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeDocker().__enter__()
        self.docker = DockerClient(self.fake.socket_path)

    def tearDown(self):
        self.fake.__exit__(None, None, None)

    def call(self, name, args=None, settings=None):
        return call_tool(self.docker, settings or Settings(), name, args or {})

    def test_list_running_only_by_default(self):
        text, err = self.call("list_containers")
        self.assertFalse(err)
        self.assertIn("web", text)
        self.assertIn("8080->80/tcp", text)
        self.assertNotIn("worker", text)

    def test_list_all(self):
        text, _ = self.call("list_containers", {"all": True})
        self.assertIn("worker", text)
        self.assertIn("2 container(s)", text)

    def test_inspect_hides_env_values_by_default(self):
        text, err = self.call("inspect_container", {"container": "web"})
        self.assertFalse(err)
        self.assertIn("health: healthy", text)
        self.assertIn("APP_MODE=<hidden>", text)
        self.assertNotIn("hunter2", text)

    def test_inspect_never_shows_secret_looking_values(self):
        text, _ = self.call("inspect_container", {"container": "web"}, Settings(show_env=True))
        self.assertIn("APP_MODE=production", text)
        self.assertIn("DB_PASSWORD=<hidden>", text)
        self.assertNotIn("hunter2", text)

    def test_unknown_container_is_a_tool_error(self):
        text, err = self.call("inspect_container", {"container": "nope"})
        self.assertTrue(err)
        self.assertIn("No such container: nope", text)

    def test_missing_argument(self):
        text, err = self.call("container_logs", {})
        self.assertTrue(err)
        self.assertIn("'container'", text)

    def test_logs_are_demultiplexed(self):
        text, err = self.call("container_logs", {"container": "web", "tail": 3})
        self.assertFalse(err)
        self.assertIn("GET / 200\nwarn: slow upstream\nGET /health 200", text)

    def test_logs_tail_is_capped(self):
        self.call("container_logs", {"container": "web", "tail": 100000})
        self.assertEqual(self.fake.server.log_queries[-1]["tail"], ["500"])

    def test_tty_logs_are_raw(self):
        text, _ = self.call("container_logs", {"container": "worker"})
        self.assertIn("tty line one", text)

    def test_stats(self):
        text, err = self.call("container_stats", {"container": "web"})
        self.assertFalse(err)
        # (1200-1000)/(11000-10000) * 2 cpus * 100 = 40%
        self.assertIn("CPU 40.0%", text)
        self.assertIn("memory 50.0 MiB / 512.0 MiB (9.8%)", text)

    def test_restart_denied_by_default(self):
        text, err = self.call("restart_container", {"container": "web"})
        self.assertTrue(err)
        self.assertIn("not allowed", text)
        self.assertEqual(self.fake.server.restarts, [])

    def test_restart_allowed_when_listed(self):
        text, err = self.call("restart_container", {"container": "web"}, Settings(allow_restart={"web"}))
        self.assertFalse(err)
        self.assertIn("Restarted web", text)
        self.assertEqual(self.fake.server.restarts, ["web"])

    def test_restart_by_id_checks_the_real_name(self):
        _, err = self.call("restart_container", {"container": "f0e1d2"}, Settings(allow_restart={"web"}))
        self.assertTrue(err)
        self.assertEqual(self.fake.server.restarts, [])

    def test_wildcard_allows_everything(self):
        _, err = self.call("restart_container", {"container": "worker"}, Settings(allow_restart={"*"}))
        self.assertFalse(err)

    def test_missing_socket_gives_clear_error(self):
        with self.assertRaises(DockerError) as ctx:
            DockerClient("/nonexistent/docker.sock").containers()
        self.assertIn("Is Docker running?", str(ctx.exception))


class SettingsTests(unittest.TestCase):
    def test_from_env(self):
        os.environ["DOCKER_MCP_ALLOW_RESTART"] = " api, /worker ,"
        try:
            s = Settings.from_env()
        finally:
            del os.environ["DOCKER_MCP_ALLOW_RESTART"]
        self.assertEqual(s.allow_restart, {"api", "worker"})


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.server = Server(DockerClient("/nonexistent.sock"), Settings())

    def test_initialize_negotiates_version(self):
        r = self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                "params": {"protocolVersion": "2025-06-18", "capabilities": {}}})
        self.assertEqual(r["result"]["protocolVersion"], "2025-06-18")
        self.assertIn("tools", r["result"]["capabilities"])

    def test_unknown_version_falls_back_to_latest(self):
        r = self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                "params": {"protocolVersion": "1999-01-01"}})
        self.assertEqual(r["result"]["protocolVersion"], "2025-11-25")

    def test_notifications_get_no_reply(self):
        self.assertIsNone(self.server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_tools_list(self):
        r = self.server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = [t["name"] for t in r["result"]["tools"]]
        self.assertEqual(names, ["list_containers", "inspect_container", "container_logs",
                                 "container_stats", "restart_container"])
        restart = r["result"]["tools"][-1]
        self.assertFalse(restart["annotations"]["readOnlyHint"])

    def test_unknown_method(self):
        r = self.server.handle({"jsonrpc": "2.0", "id": 3, "method": "resources/list"})
        self.assertEqual(r["error"]["code"], -32601)

    def test_unknown_tool(self):
        r = self.server.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "rm_rf"}})
        self.assertEqual(r["error"]["code"], -32602)

    def test_invalid_request(self):
        r = self.server.handle({"id": 5, "method": "ping"})
        self.assertEqual(r["error"]["code"], -32600)

    def test_docker_down_is_reported_as_tool_error(self):
        r = self.server.handle({"jsonrpc": "2.0", "id": 6, "method": "tools/call",
                                "params": {"name": "list_containers", "arguments": {}}})
        self.assertTrue(r["result"]["isError"])
        self.assertIn("Is Docker running?", r["result"]["content"][0]["text"])


class StdioEndToEndTests(unittest.TestCase):
    def test_full_session_over_stdio(self):
        with FakeDocker() as fake:
            env = {**os.environ, "DOCKER_HOST": f"unix://{fake.socket_path}", "PYTHONPATH": str(ROOT)}
            messages = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                 "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                 "params": {"name": "list_containers", "arguments": {"all": True}}},
            ]
            stdin = "\n".join(json.dumps(m) for m in messages) + "\nnot json\n"
            proc = subprocess.run([sys.executable, "-m", "docker_mcp"], input=stdin, capture_output=True,
                                  text=True, env=env, timeout=20, cwd=ROOT)
        replies = [json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual([r.get("id") for r in replies], [1, 2, None])
        self.assertEqual(replies[0]["result"]["serverInfo"]["name"], "docker-mcp-lite")
        self.assertIn("worker", replies[1]["result"]["content"][0]["text"])
        self.assertEqual(replies[2]["error"]["code"], -32700)
        self.assertIn("docker-mcp-lite", proc.stderr)


if __name__ == "__main__":
    unittest.main()
