"""Local HTTP daemon (see docs/API.md): owns the line, enforces policy."""

import hmac
import json
import logging
import os
import secrets
import select
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import __version__, paths
from .config import Config
from .policy import Policy
from .status import Status, TurnResult

log = logging.getLogger("callmaibe.daemon")

_UP = {Status.IN_CALL, Status.NO_REPLY}
MAX_BODY = 8 * 1024 * 1024       # hook payloads carry tool output
_KEEP_PERMIT = {Status.NO_ANSWER, Status.BUSY, Status.LINE_BUSY, Status.ERROR, Status.UNAVAILABLE}


def _result(status: Status, reason: str = "", call_id: str = "") -> dict:
    return TurnResult(status, call_id=call_id, reason=reason).to_dict()


def make_server(cfg: Config, manager: Any, policy: Policy,
                host: str | None = None, port: int | None = None, *,
                registry: Any = None, lobby: Any = None) -> ThreadingHTTPServer:
    owners: dict[str, str] = {}
    lock = threading.Lock()

    def set_owner(call_id: str, session: str) -> None:
        with lock:
            owners[call_id] = session

    def owner_ok(call_id: str, session: str) -> bool:
        with lock:
            return owners.get(call_id) == session

    def drop_owner(call_id: str) -> None:
        with lock:
            owners.pop(call_id, None)

    def do_start(body: dict) -> dict:
        session, message = body["session"], body["message"]
        allowed, reason = policy.check(session)
        if not allowed:
            return _result(Status.UNAVAILABLE, reason)
        if lobby is not None and (waited := lobby.call_waiting(
                session, message, body.get("cwd") or "")) is not None:
            if waited["status"] not in _KEEP_PERMIT:    # the user is on the phone already
                policy.consume_once(session)
            return waited
        res = manager.start(message, body.get("topic"))
        status = Status(res.status)
        if status == Status.DECLINED:
            policy.on_declined()
        if status not in _KEEP_PERMIT:
            policy.consume_once(session)
        if res.call_id and status in _UP:
            set_owner(res.call_id, session)
        return res.to_dict()

    def do_turn(body: dict, ending: bool) -> dict:
        call_id, session = body["call_id"], body["session"]
        if lobby is not None and (res := lobby.turn(call_id, session, body.get("message"),
                                                    bool(body.get("expect_reply", True)),
                                                    ending)) is not None:
            return res                           # a call the user made, picked up by this agent
        if not owner_ok(call_id, session):
            return _result(Status.NOT_FOUND, "no such call for this session", call_id)
        if ending:
            res = manager.end(call_id, body.get("message"))
        else:
            res = manager.say(call_id, body["message"], bool(body.get("expect_reply", True)))
        if Status(res.status) not in _UP:     # an interrupted goodbye keeps the call up
            drop_owner(call_id)
        return res.to_dict()

    def do_hook(harness: str, payload: dict) -> dict | None:
        """A harness's hook payload -> the harness's own JSON reply, or None for no reply."""
        from . import harnesses

        if registry is None:
            return None
        mapping = harnesses.load(harness)
        ev = mapping.event(payload)
        if ev is None:
            return None
        text = registry.on_event(ev, mapping.label)
        return mapping.render(ev.kind, text) if text else None

    def do_listen(harness: str, payload: dict, alive) -> str | None:
        """A listener hook (Claude Code, async + asyncRewake) waits here for phone messages."""
        from . import harnesses

        ev = harnesses.load(harness).event(payload)
        if registry is None or ev is None:
            return None
        return registry.listen(f"{harness}:{ev.session_id}", alive=alive)

    def sessions() -> dict:
        now = time.time()
        out = []
        for a in registry.snapshot() if registry is not None else []:
            out.append({"number": a.number, "name": a.name, "harness": a.harness,
                        "label": a.label, "state": a.state, "since_s": round(now - a.since),
                        "cwd": a.cwd, "need": a.need, "prompt": a.prompt,
                        "messages_waiting": len(a.inbox)})
        ready, why = lobby.ready() if lobby is not None else (False, "not supported here")
        return {"sessions": out, "inbound": {"ready": ready, "reason": why}}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            log.debug("%s " + fmt, self.address_string(), *args)

        def _send(self, code: int, obj: dict) -> None:
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _authed(self) -> bool:
            try:
                token = paths.token_file().read_text().strip()
            except OSError:
                return False
            given = self.headers.get("Authorization", "")
            return bool(token) and hmac.compare_digest(given, f"Bearer {token}")

        def _local_json(self) -> bool:
            """A same-machine JSON POST, not a browser: harness HTTP hooks carry no token.

            Browsers can't send application/json cross-site without a preflight, always
            send Origin on such requests, and a DNS-rebinding page has a foreign Host.
            """
            port = self.server.server_address[1]
            hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
            ctype = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
            return (ctype == "application/json" and "Origin" not in self.headers
                    and self.headers.get("Host", "") in hosts)

        def _alive(self) -> bool:
            """The client still waits for our reply: a closed socket reads as EOF."""
            try:
                if not select.select([self.connection], [], [], 0)[0]:
                    return True
                return self.connection.recv(1, socket.MSG_PEEK) != b""
            except OSError:
                return False

        def _send_empty(self) -> None:
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                raise ValueError(f"body over {MAX_BODY} bytes")
            raw = self.rfile.read(n) if n else b"{}"
            data = json.loads(raw or b"{}")
            if not isinstance(data, dict):
                raise TypeError("body must be an object")
            return data

        def do_GET(self) -> None:
            url = urlparse(self.path)
            if url.path == "/health":
                return self._send(200, {
                    "ok": True, "version": __version__,
                    "registered": getattr(self.server, "registered", None),
                    "backend": cfg.media.backend,
                    "inbound": lobby.ready()[0] if lobby is not None else False,
                })
            if not self._authed():
                return self._send(401, {"error": "unauthorized"})
            if url.path == "/v1/sessions":
                return self._send(200, sessions())
            if url.path == "/status":
                session = parse_qs(url.query).get("session", [""])[0]
                st = policy.status(session)
                st["active_call"] = manager.active()
                return self._send(200, st)
            self._send(404, {"error": "not found"})

        def do_POST(self) -> None:
            url = urlparse(self.path)
            if url.path.startswith(("/v1/hooks/", "/v1/listen/")):
                if not (self._authed() or self._local_json()):
                    return self._send(401, {"error": "unauthorized"})
                try:
                    body = self._body()
                except (ValueError, TypeError) as e:
                    return self._send(400, {"error": f"bad request: {e!r}"})
                kind, _, harness = url.path.removeprefix("/v1/").partition("/")
                try:
                    if kind == "listen":
                        text = do_listen(harness, body, self._alive)
                        return self._send(200, {"text": text} if text else {})
                    out = do_hook(harness, body)
                except ValueError as e:
                    return self._send(404, {"error": str(e)})
                except Exception:
                    log.exception("hook failed")
                    return self._send_empty()    # never break the agent over our bookkeeping
                return self._send(200, out) if out else self._send_empty()
            if not self._authed():
                return self._send(401, {"error": "unauthorized"})
            try:
                body = self._body()
                if url.path == "/shutdown":
                    self._send(200, {"ok": True})
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                if url.path == "/call/start":
                    return self._send(200, do_start(body))
                if url.path == "/call/say":
                    return self._send(200, do_turn(body, False))
                if url.path == "/call/end":
                    return self._send(200, do_turn(body, True))
                if url.path == "/call/pickup":
                    if lobby is None:
                        return self._send(200, _result(Status.NOT_FOUND, "calling in is not "
                                                       "supported here"))
                    return self._send(200, lobby.pickup(body["code"], body["session"],
                                                        body["message"]))
            except (KeyError, ValueError, TypeError) as e:
                return self._send(400, {"error": f"bad request: {e!r}"})
            except Exception as e:
                log.exception("handler failed")
                return self._send(200, _result(Status.ERROR, f"{type(e).__name__}: {e}"))
            self._send(404, {"error": "not found"})

    server = _Server((host or cfg.daemon.host, cfg.daemon.port if port is None else port), Handler)
    server.daemon_threads = True
    return server


class _Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address) -> None:
        if isinstance(sys.exc_info()[1], ConnectionError):   # a client closed a kept-alive socket
            return
        super().handle_error(request, client_address)


def _setup_logging() -> None:
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    handlers: list[logging.Handler] = [
        logging.FileHandler(paths.logs_dir() / "daemon.log", encoding="utf-8"),
        logging.StreamHandler(sys.stderr),
    ]
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in handlers:
        h.setFormatter(fmt)
        root.addHandler(h)


def serve(cfg: Config) -> None:
    from . import stt, telephony, tts
    from .agents import Registry
    from .conversation import CallManager
    from .lobby import Lobby

    _setup_logging()
    lock, token = paths.lock_file(), paths.token_file()
    owned = False

    tel = tts_ = stt_ = mgr = server = lobby = None
    try:
        tel = telephony.create(cfg)
        tts_ = tts.create(cfg.tts)
        stt_ = stt.create(cfg.stt)
        tel.start()
        mgr = CallManager(tel, tts_, stt_, cfg)

        def warm() -> None:
            for comp in (tts_, stt_, mgr):          # mgr: spoken fillers, made with the TTS
                try:
                    comp.warmup()
                except Exception:
                    log.exception("warmup failed for %r", comp)

        threading.Thread(target=warm, daemon=True).start()
        policy = Policy(cfg.policy)
        registry = Registry()
        try:
            lobby = Lobby(tel, mgr, registry, policy, cfg)
            lobby.start()
            log.info("call-in: %s", lobby.ready()[1])
        except NotImplementedError:
            lobby = None
            log.info("call-in: not supported by the %s backend", cfg.media.backend)
        server = make_server(cfg, mgr, policy, registry=registry, lobby=lobby)
        owned = True
        token.write_text(secrets.token_urlsafe(32))
        try:
            os.chmod(token, 0o600)
        except OSError:
            pass
        lock.write_text(str(os.getpid()))
        server.registered = tel.registered  # type: ignore[attr-defined]
        log.info("daemon listening on %s:%s", *server.server_address[:2])
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        log.info("daemon shutting down")
        if server:
            server.server_close()
        for closer in (lobby and lobby.stop, mgr and mgr.close, tel and tel.stop):
            if closer:
                try:
                    closer()
                except Exception:
                    log.exception("close failed")
        if owned:
            for f in (lock, token):
                f.unlink(missing_ok=True)
