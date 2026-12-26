"""Dedicated Bearer key for public Brain MCP. Other services keep their own auth."""
import hmac
import os
import re
from ipaddress import ip_address
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import JSONResponse


def _hosts(raw):
    return {host.strip().lower().rstrip(".") for host in raw.split(",") if host.strip()}


class MCPAuthMiddleware:
    def __init__(self, app, env=None):
        self.app = app
        env = os.environ if env is None else env
        self.internal = {"localhost", "127.0.0.1", "[::1]", "haven-brain", "brain"}
        self.internal.update(_hosts(env.get("OMBRE_MCP_INTERNAL_HOSTS", "")))
        # Retain existing routing restrictions during migration, never old credentials.
        public = _hosts(env.get("OMBRE_CHATGPT_OAUTH_PROTECTED_HOSTS", ""))
        try:
            hostname = urlsplit(env.get("OMBRE_CHATGPT_OAUTH_PUBLIC_BASE_URL", "")).hostname
        except ValueError:
            self.internal.clear()
        else:
            if hostname:
                public.add(hostname.lower().rstrip("."))
        self.internal.difference_update(public)
        key = env.get("OMBRE_CLAUDE_MCP_API_KEY", "")
        reserved = (
            "OMBRE_GATEWAY_TOKEN", "TRPG_PLAYER_MCP_TOKEN", "TRPG_DM_MCP_TOKEN",
            "OMBRE_CHATGPT_OAUTH_ACCESS_TOKEN", "OMBRE_CHATGPT_OAUTH_REFRESH_TOKEN",
            "OMBRE_CHATGPT_OAUTH_CLIENT_SECRET", "OMBRE_CHATGPT_OAUTH_APPROVAL_SECRET",
            "OMBRE_API_KEY", "OMBRE_DASHBOARD_PASSWORD",
        )
        self.key = None
        if re.fullmatch(r"[A-Za-z0-9_-]{32,128}", key) and all(key != env.get(k) for k in reserved):
            self.key = key.encode("ascii")

    def _direct(self, scope, headers):
        hosts = headers.getlist("host")
        if len(hosts) != 1 or not scope.get("client"):
            return False
        if any(k == "forwarded" or k.startswith("x-forwarded-") or k == "x-real-ip" for k in headers):
            return False
        host = re.sub(r":\d+$", "", hosts[0]).lower().rstrip(".")
        if host not in self.internal:
            return False
        try:
            peer = ip_address(scope["client"][0])
        except ValueError:
            return False
        return peer.is_loopback or peer.is_private and not peer.is_unspecified and not peer.is_link_local

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"].lstrip("/").partition("/")[0] not in ("mcp", "sse", "messages"):
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        if scope["method"] == "OPTIONS" or self._direct(scope, headers):
            return await self.app(scope, receive, send)
        values = headers.getlist("authorization")
        scheme, _, token = values[0].partition(" ") if len(values) == 1 else ("", "", "")
        if self.key and scheme.lower() == "bearer" and hmac.compare_digest(token.encode(), self.key):
            return await self.app(scope, receive, send)
        await JSONResponse({"error": "unauthorized"}, 401, headers={
            "WWW-Authenticate": 'Bearer realm="Ombre Brain"', "Cache-Control": "no-store",
        })(scope, receive, send)
