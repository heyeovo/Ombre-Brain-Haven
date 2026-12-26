"""FastMCP with an in-memory tool only. Never import Haven or read its data."""
import unittest
from mcp.server.fastmcp import FastMCP
from starlette.testclient import TestClient

from claude_mcp_auth import MCPAuthMiddleware

KEY = "test-only_" * 4
ENV = {"OMBRE_CLAUDE_MCP_API_KEY": KEY, "OMBRE_MCP_INTERNAL_HOSTS": "brain-container"}


class ClaudeKeyTest(unittest.TestCase):
    def client(self, env=None, peer="172.19.0.5"):
        mcp = FastMCP("synthetic", host="0.0.0.0", stateless_http=True, json_response=True)
        rows = []

        @mcp.tool()
        def synthetic(value: str = "") -> str:
            if value:
                rows.append(value)
            return ",".join(rows)

        app = mcp.streamable_http_app()
        app.add_middleware(MCPAuthMiddleware, env=ENV if env is None else env)

        async def adapter(scope, receive, send):
            await app({**scope, "client": (peer, 5010)}, receive, send)

        return self.enterContext(TestClient(adapter, base_url="https://haven.example"))

    def call(self, c, key=None, value="", headers=None):
        h = {"accept": "application/json, text/event-stream", **(headers or {})}
        if key:
            h["authorization"] = "Bearer " + key
        return c.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                      "params": {"name": "synthetic", "arguments": {"value": value}}})

    def test_public_read_write(self):
        c = self.client()
        self.assertEqual(self.call(c, value="blocked").status_code, 401)
        self.assertEqual(self.call(c, KEY, "saved").status_code, 200)
        r = self.call(c, KEY)
        self.assertEqual(r.json()["result"]["content"][0]["text"], "saved")
        self.assertNotIn(KEY, r.text)

    def test_invalid_credentials(self):
        c = self.client()
        for auth in ("", "Basic " + KEY, "Bearer wrong", "Bearer " + KEY + "x"):
            r = self.call(c, headers={"authorization": auth})
            self.assertEqual(r.status_code, 401)
            self.assertNotIn(KEY, r.text)
            self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertEqual(c.get("/mcp", params={"key": KEY}).status_code, 401)
        self.assertEqual(c.get("/mcp", headers=[("Authorization", "Bearer " + KEY)] * 2).status_code, 401)

    def test_replace_or_disable(self):
        replacement = "new_" + KEY
        c = self.client({"OMBRE_CLAUDE_MCP_API_KEY": replacement})
        self.assertEqual(self.call(c, KEY).status_code, 401)
        self.assertEqual(self.call(c, replacement).status_code, 200)
        for env in ({}, {"OMBRE_CHATGPT_OAUTH_ACCESS_TOKEN": KEY},
                    {"OMBRE_CLAUDE_MCP_API_KEY": "weak"}, {"OMBRE_CLAUDE_MCP_API_KEY": KEY + "!"}):
            c = self.client(env)
            self.assertEqual(self.call(c, env.get("OMBRE_CLAUDE_MCP_API_KEY", KEY)).status_code, 401)

    def test_no_secret_reuse(self):
        for name in ("OMBRE_GATEWAY_TOKEN", "TRPG_PLAYER_MCP_TOKEN", "TRPG_DM_MCP_TOKEN",
                     "OMBRE_CHATGPT_OAUTH_CLIENT_SECRET", "OMBRE_CHATGPT_OAUTH_ACCESS_TOKEN"):
            self.assertEqual(self.call(self.client({**ENV, name: KEY}), KEY).status_code, 401)

    def test_direct_internal_only(self):
        c = self.client({"OMBRE_MCP_INTERNAL_HOSTS": "brain-container"})
        for host in ("haven-brain:8000", "brain-container:8000", "brain"):
            self.assertEqual(self.call(c, headers={"host": host}).status_code, 200)
        for name in ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-real-ip"):
            self.assertEqual(self.call(c, headers={"host": "brain", name: "proxy"}).status_code, 401)
        self.assertEqual(self.call(self.client(peer="8.8.8.8"), headers={"host": "brain"}).status_code, 401)

    def test_protected_host_priority(self):
        for env in ({"OMBRE_CHATGPT_OAUTH_PROTECTED_HOSTS": "brain"},
                    {"OMBRE_CHATGPT_OAUTH_PUBLIC_BASE_URL": "https://brain"}):
            self.assertEqual(self.call(self.client(env), headers={"host": "BRAIN.:8000"}).status_code, 401)

    def test_boundaries(self):
        c = self.client()
        for path in ("/sse", "/messages/", "/mcp/", "/mcp/unknown"):
            self.assertEqual(c.get(path).status_code, 401)
        for path in ("/health", "/oauth/authorize", "/oauth/token", "/.well-known/oauth-authorization-server"):
            self.assertEqual(c.get(path).status_code, 404)
