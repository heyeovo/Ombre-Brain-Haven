"""Single confidential Claude connector. Only token digests enter the state volume."""
import base64
from contextlib import closing, contextmanager
import hashlib
import hmac
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, unquote_plus

from starlette.datastructures import Headers
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

CALLBACK = "https://claude.ai/api/mcp/auth_callback"
PREFIX = "OMBRE_CHATGPT_OAUTH_"
ACCESS_TTL = 3600
GRANT_TTL = 30 * 86400
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache", "Referrer-Policy": "no-referrer"}


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def matches(value, expected):
    return bool(expected and value) and hmac.compare_digest(value.encode(), expected.encode())


def error(name, status=400):
    return JSONResponse({"error": name}, status, headers=NO_STORE)


def unique(pairs):
    data = dict(pairs)
    if len(pairs) != len(data):
        raise ValueError("duplicate parameter")
    return data


async def form_data(request):
    if request.headers.get("content-type", "").split(";")[0].lower() != "application/x-www-form-urlencoded":
        raise ValueError("expected form")
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 16384:
            raise ValueError("form too large")
    return unique(parse_qsl(body.decode(), keep_blank_values=True, max_num_fields=32))


class ClaudeOAuth:
    def __init__(self, state_dir, env=None):
        env = os.environ if env is None else env

        def setting(key):
            return env.get(PREFIX + key, "").strip()

        self.base = setting("PUBLIC_BASE_URL").rstrip("/")
        self.client = setting("CLIENT_ID")
        self.secret = setting("CLIENT_SECRET")
        self.approval = setting("APPROVAL_SECRET")
        self.hosts = {h.strip().lower().rstrip(".") for h in setting("PROTECTED_HOSTS").split(",") if h.strip()}
        self.internal = {"localhost", "127.0.0.1", "[::1]", "haven-brain", "brain"}
        self.internal.update(h.strip().lower().rstrip(".") for h in setting("INTERNAL_HOSTS").split(",") if h.strip())
        self.path = Path(state_dir) / "claude-mcp.sqlite3"
        self.resource = self.base + "/mcp"
        self.enabled = False
        try:
            url = urlsplit(self.base)
            if url.hostname:
                self.hosts.add(url.hostname.lower().rstrip("."))
            self.enabled = bool(
                self.client and self.secret and len(self.approval) >= 32
                and self.approval not in (self.secret, self.client)
                and url.hostname and url.scheme == "https" and url.username is None
                and self.base == "https://" + url.netloc and url.port != 0
                and re.fullmatch(r"[a-zA-Z0-9.-]+(:[0-9]+)?", url.netloc)
            )
        except ValueError:
            pass
        self.binding = digest("\0".join((self.base, self.client, self.secret, self.approval)))

    @contextmanager
    def store(self, write=False):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            if write:
                db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS grant_state (
                binding TEXT PRIMARY KEY, code TEXT, challenge TEXT, deadline INTEGER,
                access TEXT, refresh TEXT, expires INTEGER, until_ts INTEGER)""")
            if write:
                db.execute("DELETE FROM grant_state WHERE COALESCE(deadline, 0)<=? AND COALESCE(until_ts, 0)<=?",
                           (int(time.time()), int(time.time())))
                db.execute("INSERT OR IGNORE INTO grant_state(binding) VALUES (?)", (self.binding,))
            yield db

    def valid(self, token):
        if not self.enabled or not token or not self.path.is_file():
            return False
        now = int(time.time())
        with self.store() as db:
            return db.execute("""SELECT 1 FROM grant_state WHERE binding=? AND access=?
                AND expires>? AND until_ts>?""", (self.binding, digest(token), now, now)).fetchone() is not None

    async def consent(self, request):
        if not self.enabled:
            return error("oauth_not_configured", 404)
        revoke = request.url.path.endswith("/disconnect")
        try:
            args = unique(request.query_params.multi_items())
        except ValueError:
            return error("invalid_request")
        if not revoke and not (
            args.get("response_type") == "code" and args.get("client_id") == self.client
            and args.get("redirect_uri") == CALLBACK and args.get("state")
            and args.get("resource", self.resource) == self.resource
            and args.get("code_challenge_method") == "S256"
            and re.fullmatch(r"[A-Za-z0-9_-]{43}", args.get("code_challenge", ""))
        ):
            return error("invalid_request")
        if request.method == "GET":
            title = "撤销 Claude 连接及待兑换的授权码" if revoke else "允许 Claude 使用 Haven 的全部 MCP 工具，包括读写记忆"
            return HTMLResponse(f"""<!doctype html><html lang="zh"><meta charset="utf-8">
                <meta name="viewport" content="width=device-width,initial-scale=1"><title>Haven 授权</title>
                <h2>{title}</h2><p>仅在你本人刚发起此操作时继续。请勿将口令发给聊天助手。</p>
                <form method="post"><label>独立授权口令 <input name="approval" type="password"
                autocomplete="off" required></label><button name="confirm" value="yes">确认</button></form>
                <p>关闭页面即可取消。</p></html>""", headers={**NO_STORE, "X-Frame-Options": "DENY",
                "Referrer-Policy": "same-origin",
                "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"})
        try:
            form = await form_data(request)
        except ValueError:
            return error("invalid_request")
        if (request.headers.get("origin") != self.base or form.get("confirm") != "yes"
                or not matches(form.get("approval"), self.approval)):
            return error("access_denied", 403)
        with self.store(write=True) as db:
            if revoke:
                db.execute("DELETE FROM grant_state WHERE binding=?", (self.binding,))
                return HTMLResponse("Claude 连接已撤销。", headers=NO_STORE)
            code = secrets.token_urlsafe(32)
            db.execute("UPDATE grant_state SET code=?,challenge=?,deadline=? WHERE binding=?",
                       (digest(code), args["code_challenge"], int(time.time()) + 300, self.binding))
        return RedirectResponse(CALLBACK + "?" + urlencode({"code": code, "state": args["state"]}),
                                status_code=303, headers=NO_STORE)

    def authenticated(self, request, form):
        auth = request.headers.get("authorization")
        client, secret = form.get("client_id"), form.get("client_secret")
        if auth:
            if not auth.lower().startswith("basic ") or secret is not None:
                return False
            try:
                pair = base64.b64decode(auth[6:], validate=True).decode().split(":", 1)
                username, secret = map(unquote_plus, pair)
            except ValueError:
                return False
            if client is not None and client != username:
                return False
            client = username
        return matches(client, self.client) and matches(secret, self.secret)

    async def exchange(self, request):
        if not self.enabled:
            return error("oauth_not_configured", 404)
        try:
            form = await form_data(request)
        except ValueError:
            return error("invalid_request")
        if not self.authenticated(request, form):
            return error("invalid_client", 401)
        if form.get("resource", self.resource) != self.resource:
            return error("invalid_target")
        with self.store(write=True) as db:
            now = int(time.time())
            if request.url.path.endswith("/revoke"):
                if not form.get("token"):
                    return error("invalid_request")
                token = digest(form["token"])
                db.execute("DELETE FROM grant_state WHERE binding=? AND (access=? OR refresh=?)",
                           (self.binding, token, token))
                return Response(status_code=200, headers=NO_STORE)
            kind = form.get("grant_type")
            if kind == "authorization_code":
                verifier = form.get("code_verifier", "")
                if form.get("redirect_uri") != CALLBACK or not re.fullmatch(r"[A-Za-z0-9._~-]{43,128}", verifier):
                    return error("invalid_grant")
                challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
                changed = db.execute("""UPDATE grant_state SET code=NULL,challenge=NULL,deadline=NULL
                    WHERE binding=? AND code=? AND challenge=? AND deadline>?""",
                    (self.binding, digest(form.get("code", "")), challenge, now))
                if not changed.rowcount:
                    return error("invalid_grant")
                until = now + GRANT_TTL
            elif kind == "refresh_token":
                row = db.execute("""SELECT until_ts FROM grant_state
                    WHERE binding=? AND refresh=? AND until_ts>?""",
                    (self.binding, digest(form.get("refresh_token", "")), now)).fetchone()
                if not row:
                    return error("invalid_grant")
                until = row[0]
            else:
                return error("unsupported_grant_type")
            access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            ttl = min(ACCESS_TTL, until - now)
            db.execute("UPDATE grant_state SET access=?,refresh=?,expires=?,until_ts=? WHERE binding=?",
                       (digest(access), digest(refresh), now + ttl, until, self.binding))
        return JSONResponse({"token_type": "Bearer", "access_token": access, "refresh_token": refresh,
                             "expires_in": ttl}, headers=NO_STORE)

    async def metadata(self, request):
        if not self.enabled:
            return error("oauth_not_configured", 404)
        if "oauth-protected-resource" in request.url.path:
            return JSONResponse({"resource": self.resource, "authorization_servers": [self.base],
                                 "bearer_methods_supported": ["header"]})
        return JSONResponse({
            "issuer": self.base, "authorization_endpoint": self.base + "/oauth/authorize",
            "token_endpoint": self.base + "/oauth/token", "revocation_endpoint": self.base + "/oauth/revoke",
            "response_types_supported": ["code"], "grant_types_supported": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic"],
            "code_challenge_methods_supported": ["S256"],
        })


class MCPAuthMiddleware:
    def __init__(self, app, provider):
        self.app, self.provider = app, provider

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] == "OPTIONS":
            return await self.app(scope, receive, send)
        path = scope["path"].lstrip("/").partition("/")[0]
        if path not in ("mcp", "sse", "messages"):
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        hosts = headers.getlist("host")
        host = re.sub(r":\d+$", "", hosts[0]).lower().rstrip(".") if len(hosts) == 1 else ""
        if (host and host not in self.provider.hosts and host in self.provider.internal
                and "x-forwarded-host" not in headers and "forwarded" not in headers):
            return await self.app(scope, receive, send)
        if scope["path"] in {
            "/mcp/oauth/authorize", "/mcp/oauth/token", "/mcp/.well-known/openid-configuration",
            "/mcp/.well-known/oauth-authorization-server", "/mcp/.well-known/oauth-protected-resource",
        }:
            return await self.app(scope, receive, send)
        scheme, _, token = headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer" and self.provider.valid(token):
            return await self.app(scope, receive, send)
        challenge = 'Bearer realm="Ombre Brain"'
        if self.provider.enabled:
            challenge += f', resource_metadata="{self.provider.base}/.well-known/oauth-protected-resource/mcp"'
        await JSONResponse({"error": "invalid_token"}, 401, headers={"WWW-Authenticate": challenge})(scope, receive, send)
