"""Minimal, dependency-free HTTP framework: routing, JSON validation, auth, rate limiting, security headers, SSE, static files."""
from __future__ import annotations

import json
import logging
import mimetypes
import re
import threading
import time
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from ..saas.core import Forbidden, PlatformError, Principal, Unauthorized

log = logging.getLogger("kbpipe.api")
MAX_JSON = 1_000_000
MAX_UPLOAD = 5_000_000
SEC_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; connect-src 'self'; font-src 'self'; "
       "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


class TooLarge(PlatformError):
    status = 413


class Stream:
    """Server-sent events: `gen` yields (event, data) pairs or None for a keep-alive."""
    def __init__(self, gen, on_close=None):
        self.gen, self.on_close = gen, on_close


class Raw:
    def __init__(self, body: bytes, content_type: str, status=200, headers=None):
        self.body, self.content_type, self.status, self.headers = body, content_type, status, headers or {}


class Request:
    def __init__(self, method, path, query, headers, raw, ip):
        self.method, self.path, self.query, self.headers, self.raw, self.ip = method, path, query, headers, raw, ip
        self.id = uuid.uuid4().hex[:12]
        self.principal: Principal | None = None
        self.token: str | None = None
        self.tenant = None
        self.params: dict = {}
        self._json = None

    @property
    def json(self) -> dict:
        if self._json is None:
            if not self.raw:
                self._json = {}
            else:
                if "application/json" not in self.headers.get("content-type", ""):
                    raise PlatformError("Content-Type must be application/json", "unsupported_media_type")
                try:
                    self._json = json.loads(self.raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    raise PlatformError("request body is not valid JSON", "invalid_json")
                if not isinstance(self._json, dict):
                    raise PlatformError("request body must be a JSON object", "invalid_json")
        return self._json

    # ---- validation helpers (all raise 400 PlatformError)
    def text(self, key, *, max=4000, required=True, default=None) -> str | None:
        v = self.json.get(key, default)
        if isinstance(v, str):
            v = v.strip()
        if v is None or v == "":
            if required:
                raise PlatformError(f"'{key}' is required", "validation_error")
            return default
        if not isinstance(v, str) or len(v) > max:
            raise PlatformError(f"'{key}' must be a string of at most {max} characters", "validation_error")
        return v

    def integer(self, key, *, lo=None, hi=None, required=True, default=None):
        v = self.json.get(key, default)
        if v is None:
            if required:
                raise PlatformError(f"'{key}' is required", "validation_error")
            return default
        if isinstance(v, bool) or not isinstance(v, int) or (lo is not None and v < lo) or (hi is not None and v > hi):
            raise PlatformError(f"'{key}' must be an integer" + (f" between {lo} and {hi}" if lo is not None else ""), "validation_error")
        return v

    def choice(self, key, options, *, required=True, default=None):
        v = self.json.get(key, default)
        if v is None:
            if required:
                raise PlatformError(f"'{key}' is required", "validation_error")
            return default
        if v not in options:
            raise PlatformError(f"'{key}' must be one of {sorted(options)}", "validation_error")
        return v

    def q(self, key, default=None):
        v = self.query.get(key, [default])[0]
        return v if v != "" else default

    def qint(self, key, default, lo=1, hi=100000):
        try:
            return max(lo, min(hi, int(self.q(key, default))))
        except (TypeError, ValueError):
            raise PlatformError(f"'{key}' must be an integer", "validation_error")


class RateLimiter:
    """Token buckets keyed by (bucket, identity). In-process; use a shared store when running several workers."""
    LIMITS = {"auth": (10, 60.0), "chat": (20, 60.0), "upload": (10, 60.0), "api": (240, 60.0), "export": (10, 60.0)}

    def __init__(self, now=time.monotonic, limits=None):
        self.now, self.limits = now, {**self.LIMITS, **(limits or {})}
        self._b: dict = {}
        self._lock = threading.Lock()

    def check(self, bucket: str, ident: str) -> float:
        """Returns 0 if allowed, else seconds to wait."""
        cap, per = self.limits[bucket]
        t = self.now()
        with self._lock:
            if len(self._b) > 50000:
                self._b = {k: v for k, v in self._b.items() if t - v[1] < per}
            tokens, last = self._b.get((bucket, ident), (float(cap), t))
            tokens = min(cap, tokens + (t - last) * cap / per)
            if tokens < 1:
                self._b[(bucket, ident)] = (tokens, t)
                return (1 - tokens) * per / cap
            self._b[(bucket, ident)] = (tokens - 1, t)
            return 0.0


class Router:
    def __init__(self):
        self.routes: list = []

    def add(self, method, pattern, handler, *, auth=None, perm=None, rate="api", body_limit=MAX_JSON):
        rx = re.compile("^" + re.sub(r"\{(\w+)\}", r"(?P<\1>[A-Za-z0-9_.@-]+)", pattern) + "$")
        self.routes.append((method, rx, handler, auth, perm, rate, body_limit))

    def match(self, method, path):
        allowed = []
        for m, rx, h, auth, perm, rate, lim in self.routes:
            mt = rx.match(path)
            if mt:
                if m == method:
                    return (h, auth, perm, rate, lim, mt.groupdict()), None
                allowed.append(m)
        return None, allowed


class App:
    def __init__(self, platform, router: Router, web_dir: Path | None = None, limiter: RateLimiter | None = None):
        self.plat, self.router, self.web = platform, router, web_dir
        self.limiter = limiter or RateLimiter()
        self.stopping = threading.Event()

    # ---- request lifecycle -------------------------------------------------------------------
    def handle(self, req: Request):
        t0 = time.monotonic()
        try:
            res = self._dispatch(req)
        except PlatformError as e:
            res = self._error(req, e.status, e.code, str(e))
        except Exception:  # noqa: BLE001  never leak internals to the client
            log.error("unhandled error rid=%s %s %s\n%s", req.id, req.method, req.path, traceback.format_exc())
            res = self._error(req, 500, "internal_error", "something went wrong; quote the request id when contacting support")
        pr = req.principal
        log.info(json.dumps({"rid": req.id, "m": req.method, "p": req.path, "s": getattr(res, "status", 200), "ms": int((time.monotonic() - t0) * 1000),
                             "org": pr.org_id if pr else None, "who": (pr.user_id or pr.customer_id) if pr else None, "ip": req.ip}))
        return res

    def _error(self, req, status, code, msg, headers=None):
        body = {"error": {"code": code, "message": msg, "request_id": req.id}}
        return Raw(json.dumps(body).encode(), "application/json", status, headers)

    def _dispatch(self, req: Request):
        if not req.path.startswith("/api/"):
            return self._static(req)
        found, allowed = self.router.match(req.method, req.path)
        if not found:
            if allowed:
                return self._error(req, 405, "method_not_allowed", "method not allowed", {"Allow": ", ".join(sorted(set(allowed)))})
            return self._error(req, 404, "not_found", "no such endpoint")
        handler, auth, perm, rate, limit, params = found
        if len(req.raw) > limit:
            raise TooLarge("request body too large", "payload_too_large")
        wait = self.limiter.check(rate if rate != "chat" else "api", req.ip)
        if wait:
            return self._error(req, 429, "rate_limited", "too many requests", {"Retry-After": str(int(wait) + 1)})
        if auth:
            h = req.headers.get("authorization", "")
            if not h.lower().startswith("bearer "):
                raise Unauthorized("authentication required")
            req.token = h[7:].strip()
            req.principal = self.plat.authenticate(req.token)
            if auth != "any" and req.principal.kind != auth:
                raise Forbidden("this endpoint is not available for your account type")
            if perm and not req.principal.can(perm):
                self.plat.audit(req.principal.org_id, req.principal.user_id, req.principal.role, "access.denied", req.path, "denied", {"perm": perm}, req.ip)
                raise Forbidden("you do not have permission to do this")
            ident = req.principal.user_id or req.principal.customer_id
            if rate in ("chat", "upload", "export"):
                wait = self.limiter.check(rate, ident)
                if wait:
                    return self._error(req, 429, "rate_limited", "you are sending messages too quickly", {"Retry-After": str(int(wait) + 1)})
            req.tenant = self.plat.tenant(req.principal.org_id)
        elif rate == "auth":
            pass
        req.params = params
        out = handler(req, **params)
        if isinstance(out, (Stream, Raw)):
            return out
        status, payload = out if isinstance(out, tuple) else (200, out)
        return Raw(json.dumps(payload, default=str).encode(), "application/json", status)

    # ---- static files ------------------------------------------------------------------------
    def _static(self, req: Request):
        if req.method not in ("GET", "HEAD") or not self.web:
            return self._error(req, 404, "not_found", "not found")
        p = req.path
        if p == "/" or p == "/index.html":
            f = self.web / "landing.html"
        elif p == "/chat" or p.startswith("/chat/"):
            f = self.web / "customer" / "index.html"
        elif p == "/console" or p.startswith("/console/"):
            f = self.web / "console" / "index.html"
        elif p.startswith("/static/"):
            f = (self.web / p[len("/static/"):]).resolve()
            if not str(f).startswith(str(self.web.resolve()) + "/") or f.suffix not in (".js", ".css", ".svg", ".png", ".ico", ".woff2", ".json"):
                return self._error(req, 404, "not_found", "not found")
        else:
            return self._error(req, 404, "not_found", "not found")
        if not f.is_file():
            return self._error(req, 404, "not_found", "not found")
        ctype = mimetypes.guess_type(str(f))[0] or "application/octet-stream"
        return Raw(f.read_bytes(), ctype + ("; charset=utf-8" if ctype.startswith(("text/", "application/javascript")) else ""), 200,
                   {"Cache-Control": "no-cache", "Content-Security-Policy": CSP})


def make_handler(app: App):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "kbpipe"
        sys_version = ""

        def log_message(self, *a):
            pass

        def _serve(self):
            u = urlsplit(self.path)
            n = int(self.headers.get("content-length") or 0)
            if n > MAX_UPLOAD + 1024:
                self.send_response(413)
                self.send_header("Connection", "close")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            raw = self.rfile.read(n) if n else b""
            hdrs = {k.lower(): v for k, v in self.headers.items()}
            req = Request(self.command, u.path, parse_qs(u.query), hdrs, raw, self.client_address[0])
            res = app.handle(req)
            if isinstance(res, Stream):
                return self._stream(res)
            self.send_response(res.status)
            self.send_header("Content-Type", res.content_type)
            self.send_header("Content-Length", str(len(res.body)))
            self.send_header("X-Request-Id", req.id)
            if u.path.startswith("/api/"):
                self.send_header("Cache-Control", "no-store")
            for k, v in {**SEC_HEADERS, **res.headers}.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(res.body)

        def _stream(self, s: Stream):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            for k, v in SEC_HEADERS.items():
                self.send_header(k, v)
            self.end_headers()
            self.close_connection = True
            try:
                for item in s.gen:
                    if item is None:
                        self.wfile.write(b": keep-alive\n\n")
                    else:
                        ev, data = item
                        self.wfile.write(f"event: {ev}\ndata: {json.dumps(data, default=str)}\n\n".encode())
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                if s.on_close:
                    s.on_close()

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = _serve

    return H


class ApiServer:
    def __init__(self, app: App, host="127.0.0.1", port=8080):
        self.app = app
        self.httpd = ThreadingHTTPServer((host, port), make_handler(app))
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_port
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def serve_forever(self):
        self.httpd.serve_forever()

    def stop(self):
        self.app.stopping.set()
        self.httpd.shutdown()
        self.httpd.server_close()
