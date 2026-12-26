"""Real FastMCP routing with an ephemeral tool and state, without importing Haven."""
import ast
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from mcp.server.fastmcp import FastMCP
from starlette.testclient import TestClient

from claude_mcp_oauth import CALLBACK, ClaudeOAuth, GRANT_TTL, MCPAuthMiddleware, PREFIX

BASE = "https://haven.example"
APPROVAL = "synthetic-approval-for-test-only-" * 2
ENV = {PREFIX + k: v for k, v in {
    "PUBLIC_BASE_URL": BASE, "CLIENT_ID": "demo", "CLIENT_SECRET": "synthetic",
    "APPROVAL_SECRET": APPROVAL, "INTERNAL_HOSTS": "private-service", "PROTECTED_HOSTS": "",
    "ACCESS_TOKEN": "obsolete", "REFRESH_TOKEN": "old",
}.items()}
VERIFIER = "a" * 64
QUERY = dict(response_type="code", client_id="demo", redirect_uri=CALLBACK, state="s+&1",
             resource=BASE + "/mcp", code_challenge_method="S256",
             code_challenge=base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode()[:-1])
CLIENT = dict(client_id="demo", client_secret="synthetic")
YES = dict(approval=APPROVAL, confirm="yes")
ORIGIN = {"Origin": BASE}
SOURCE = Path(__file__).resolve().parents[1] / "server.py"
TREE = ast.parse(SOURCE.read_text(encoding="utf8"))


class ClaudeTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = temp.name
        self.provider = ClaudeOAuth(temp.name, ENV)
        mcp = FastMCP("synthetic", host="0.0.0.0", stateless_http=True, json_response=True)
        data = []

        @mcp.tool()
        def synthetic(value: str = "") -> str:
            if value:
                data.append(value)
            return ",".join(data)

        names = {"claude_consent", "claude_exchange", "claude_metadata"}
        nodes = [n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name in names]
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE), "exec"),
             {"mcp": mcp, "claude_oauth": self.provider})
        app = mcp.streamable_http_app()
        app.add_middleware(MCPAuthMiddleware, provider=self.provider)
        self.c = self.enterContext(TestClient(app, base_url=BASE, follow_redirects=False))

    def code(self):
        r = self.c.post("/oauth/authorize", params=QUERY, headers=ORIGIN, data=YES)
        self.assertEqual(r.status_code, 303)
        dest = r.headers["location"]
        self.assertEqual(dest.split("?")[0], CALLBACK)
        params = parse_qs(urlsplit(dest).query)
        self.assertEqual(params["state"], [QUERY["state"]])
        return dict(grant_type="authorization_code", code=params["code"][0],
                    code_verifier=VERIFIER, redirect_uri=CALLBACK)

    def token(self, **params):
        return self.c.post("/oauth/token", data=CLIENT | params)

    def issue(self):
        return self.token(**self.code()).json()

    def call(self, access="", value="", **headers):
        if access:
            headers["authorization"] = "Bearer " + access
        return self.c.post("/mcp", headers={"accept": "application/json, text/event-stream", **headers},
                           json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                 "params": {"name": "synthetic", "arguments": {"value": value}}})

    def test_discovery_and_boundaries(self):
        r = self.call()
        self.assertEqual(r.status_code, 401)
        self.assertIn(BASE + "/.well-known/oauth-protected-resource/mcp", r.headers["www-authenticate"])
        self.assertEqual(self.c.get("/.well-known/oauth-protected-resource/mcp").json()["resource"], BASE + "/mcp")
        self.assertEqual(self.c.get("/.well-known/oauth-authorization-server").json()["code_challenge_methods_supported"], ["S256"])
        for host in ("haven.example.:443", "alias.example", "HAVEN.EXAMPLE"):
            self.assertEqual(self.call("obsolete", host=host).status_code, 401)
        for host in ("haven-brain:8000", "127.0.0.1", "private-service"):
            self.assertEqual(self.call(host=host).status_code, 200)
        self.assertEqual(self.call(host="brain", **{"x-forwarded-host": "haven.example"}).status_code, 401)
        for path in ["/sse", "/messages/", "/mcp/", "/mcp/unknown"]:
            self.assertEqual(self.c.get(path).status_code, 401)
        self.assertEqual(self.c.get("/health").status_code, 404)
        self.provider.enabled = False
        self.assertEqual(self.call().status_code, 401)
        self.assertEqual(self.c.get("/oauth/authorize", params=QUERY).status_code, 404)

    def test_consent(self):
        r = self.c.get("/oauth/authorize", params=QUERY)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["referrer-policy"], "same-origin")
        self.assertNotIn(APPROVAL, r.text)
        self.assertFalse(self.provider.path.exists())
        for diff in [dict(state=""), dict(client_id="other"), dict(redirect_uri=CALLBACK + "/"),
                     dict(redirect_uri="https://chatgpt.com/connector/oauth/test"), dict(resource=BASE),
                     dict(code_challenge_method="plain"), dict(code_challenge="")]:
            self.assertEqual(self.c.get("/oauth/authorize", params=QUERY | diff).status_code, 400)
        for headers, data in [({}, YES), (ORIGIN, {"approval": APPROVAL}), (ORIGIN, YES | {"approval": "bad"})]:
            self.assertEqual(self.c.post("/oauth/authorize", params=QUERY, headers=headers, data=data).status_code, 403)
        self.assertFalse(self.provider.path.exists())

    def test_code_binding_and_basic(self):
        code = self.code()
        for diff in [dict(client_secret=""), dict(client_id="other"), dict(code_verifier="b"*64),
                     dict(redirect_uri=""), dict(resource=BASE), dict(code_verifier="")]:
            self.assertGreaterEqual(self.token(**(code | diff)).status_code, 400)
        r = self.c.post("/mcp/oauth/token", auth=("demo", "synthetic"), data=code)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertEqual(self.token(**code).status_code, 400)
        self.assertEqual(self.token(grant_type="refresh_token", refresh_token="old").status_code, 400)
        token = r.json()["access_token"]
        self.assertEqual(self.call(token, "test").status_code, 200)
        self.assertEqual(self.call(token).json()["result"]["content"][0]["text"], "test")
        self.assertTrue(ClaudeOAuth(self.root, ENV).valid(token))
        self.assertFalse(ClaudeOAuth(self.root, ENV | {PREFIX+"CLIENT_SECRET": "changed"}).valid(token))
        for key in ("access_token", "refresh_token"):
            self.assertNotIn(r.json()[key].encode(), self.provider.path.read_bytes())

    def test_deadlines_and_rotation(self):
        with patch("claude_mcp_oauth.time.time", return_value=100000) as clock:
            code = self.code()
            clock.return_value += 300
            self.assertEqual(self.token(**code).status_code, 400)
            pair = self.issue()
            clock.return_value += pair["expires_in"]
            self.assertEqual(self.call(pair["access_token"]).status_code, 401)
            grant = dict(grant_type="refresh_token", refresh_token=pair["refresh_token"])
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(lambda _: self.token(**grant), range(2)))
            self.assertEqual(sorted(r.status_code for r in results), [200, 400])
            new = next(r.json() for r in results if r.status_code == 200)
            self.assertEqual(self.call(new["access_token"]).status_code, 200)
            clock.return_value = 100300 + GRANT_TTL
            self.assertEqual(self.token(grant_type="refresh_token", refresh_token=new["refresh_token"]).status_code, 400)

    def test_config_and_reauthorization(self):
        for key in ["CLIENT_SECRET", "CLIENT_ID", "PUBLIC_BASE_URL", "APPROVAL_SECRET"]:
            self.assertFalse(ClaudeOAuth(self.root, ENV | {PREFIX + key: ""}).enabled)
        self.assertFalse(ClaudeOAuth(self.root, ENV | {PREFIX + "PUBLIC_BASE_URL": "http://haven.example"}).enabled)
        first = self.issue()
        second = self.issue()
        self.assertFalse(self.provider.valid(first["access_token"]))
        self.assertTrue(self.provider.valid(second["access_token"]))
        self.assertEqual(self.token(grant_type="refresh_token", refresh_token=first["refresh_token"]).status_code, 400)
        other = ClaudeOAuth(self.root, ENV | {PREFIX + "CLIENT_ID": "other"})
        with other.store(write=True):
            pass
        self.assertFalse(other.valid(second["access_token"]))
        self.assertTrue(self.provider.valid(second["access_token"]))

    def test_revoke_and_disconnect(self):
        pair = self.issue()
        old = pair["access_token"]
        self.assertEqual(self.c.post("/oauth/revoke", data={"token": old}).status_code, 401)
        self.assertTrue(self.provider.valid(old))
        self.assertEqual(self.c.post("/oauth/revoke", data=CLIENT | {"token": old}).status_code, 200)
        self.assertEqual(self.call(old).status_code, 401)
        self.assertEqual(self.token(grant_type="refresh_token", refresh_token=pair["refresh_token"]).status_code, 400)
        pair = self.issue()
        code = self.code()
        self.assertEqual(self.c.post("/oauth/disconnect", headers=ORIGIN, data=YES).status_code, 200)
        self.assertFalse(ClaudeOAuth(self.root, ENV).valid(pair["access_token"]))
        self.assertEqual(self.token(**code).status_code, 400)
