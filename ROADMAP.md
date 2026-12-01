# Roadmap

- [x] Docker Engine API client over the Unix socket, standard library only
- [x] Multiplexed log stream decoding
- [x] MCP stdio server: initialize with version negotiation, ping, tools/list, tools/call
- [x] Read-only tools: list, inspect, logs, stats
- [x] Restart tool behind a name allowlist
- [x] Environment values hidden by default, secret-looking keys always hidden
- [x] Tests against a fake Docker daemon and an end-to-end stdio test
- [x] Dockerfile and CI with a smoke test against a real daemon
- [x] README with client setup for Claude Desktop and Claude Code

Possible next steps

- [ ] Compose project view (group containers by `com.docker.compose.project`)
- [ ] `tcp://` and TLS Docker hosts
