"""The web channel: a dashboard to chat with the agent and watch the harness work.

    GET  /                     the dashboard (web_ui.html)
    GET  /api/state            inbox, outbox, timers, approvals, memory, audit, chat transcript
    POST /api/say              {"text": "..."}            -> inbox (channel 'web')
    POST /api/webhook          {"text": "...", "source"}  -> inbox, background lane
    POST /api/approvals/<id>   {"approve": true|false}
    POST /api/timers/<id>/cancel

Bound to 127.0.0.1 by default. To reach it from elsewhere, set HEARTH_WEB_HOST
and HEARTH_WEB_TOKEN (then every request needs ?token=... or a Bearer header),
or keep it local and tunnel in (ssh -L, Tailscale). POSTs must be JSON, so a
random web page can't submit a form to your agent.
"""
from __future__ import annotations

import hmac
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from hearth import inbox, outbox, permissions, timers
from hearth.channels.common import submit
from hearth.config import Settings
from hearth.memory import Memory
from hearth.store import Store

UI = Path(__file__).with_name("web_ui.html")
CHANNEL = "web"


def rows(result) -> list[dict]:
    return [dict(r) for r in result]


def state(store: Store, memory: Memory) -> dict:
    outbox.take(store, CHANNEL)  # the dashboard is the web channel: showing it is delivering it
    said = store.all("SELECT id, text, created_at FROM events WHERE channel = 'web' AND lane = 'chat' "
                     "AND text NOT LIKE '/approve%' ORDER BY id DESC LIMIT 60")
    heard = store.all("SELECT id, kind, text, created_at FROM outbox WHERE channel = 'web' ORDER BY id DESC LIMIT 60")
    transcript = sorted([{"who": "you", "text": r["text"], "at": r["created_at"], "order": (r["created_at"], 0, r["id"])}
                         for r in said] +
                        [{"who": "agent", "kind": r["kind"], "text": r["text"], "at": r["created_at"],
                          "order": (r["created_at"], 1, r["id"])} for r in heard], key=lambda m: m["order"])
    for m in transcript:
        m.pop("order")
    return {
        "heartbeat": store.kv_get("heartbeat"),
        "engine": store.kv_get("engine"),
        "transcript": transcript[-80:],
        "inbox": rows(store.all("SELECT id, source, channel, lane, status, substr(text, 1, 140) AS text, "
                                "substr(reply, 1, 140) AS reply, created_at FROM events ORDER BY id DESC LIMIT 25")),
        "outbox": rows(store.all("SELECT id, channel, kind, status, substr(text, 1, 140) AS text, created_at "
                                 "FROM outbox ORDER BY id DESC LIMIT 25")),
        "timers": rows(store.all("SELECT id, prompt, due_at, cron, channel, status, fired FROM timers "
                                 "ORDER BY status = 'pending' DESC, due_at LIMIT 25")),
        "approvals": rows(store.all("SELECT id, channel, tool, summary, status, decided_by, created_at "
                                    "FROM approvals ORDER BY status = 'pending' DESC, id DESC LIMIT 15")),
        "audit": rows(store.all("SELECT id, at, event_id, kind, substr(detail, 1, 220) AS detail "
                                "FROM audit ORDER BY id DESC LIMIT 40")),
        "memory": memory.core(),
    }


def serve(settings: Settings, store: Store) -> ThreadingHTTPServer:
    memory = Memory(settings.memory_dir, settings.history_dir)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep the daemon's log about the agent, not HTTP
            pass

        def _authorized(self) -> bool:
            if not settings.web_token:
                return True
            token = parse_qs(urlparse(self.path).query).get("token", [""])[0]
            header = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
            return any(hmac.compare_digest(t, settings.web_token) for t in (token, header) if t)

        def _send(self, code: int, body, content_type="application/json"):
            data = body.encode() if isinstance(body, str) else json.dumps(body, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if not self._authorized():
                return self._send(401, {"error": "unauthorized"})
            path = urlparse(self.path).path
            if path == "/":
                return self._send(200, UI.read_text(), "text/html; charset=utf-8")
            if path == "/api/state":
                return self._send(200, state(store, memory))
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if not self._authorized():
                return self._send(401, {"error": "unauthorized"})
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                return self._send(415, {"error": "send JSON"})
            try:
                length = min(int(self.headers.get("Content-Length", 0)), 100_000)
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return self._send(400, {"error": "bad JSON"})
            path = urlparse(self.path).path
            text = str(body.get("text", "")).strip()
            if path == "/api/say" and text:
                return self._send(200, {"result": submit(store, text, CHANNEL)})
            if path == "/api/webhook" and text:
                source = re.sub(r"[^a-z0-9_-]", "", str(body.get("source", "webhook")).lower())[:20] or "webhook"
                channel = body.get("channel") or outbox.last_channel(store, CHANNEL)
                event_id = inbox.put(store, f"[Webhook from {source}] {text}", source="webhook",
                                     channel=str(channel), lane=inbox.BACKGROUND)
                return self._send(200, {"result": f"queued as inbox #{event_id}"})
            if m := re.fullmatch(r"/api/approvals/(\d+)", path):
                return self._send(200, {"result": permissions.decide(store, int(m.group(1)),
                                                                     bool(body.get("approve")), by=CHANNEL)})
            if m := re.fullmatch(r"/api/timers/(\d+)/cancel", path):
                return self._send(200, {"result": timers.cancel(store, int(m.group(1)))})
            self._send(404, {"error": "not found"})

    return ThreadingHTTPServer((settings.web_host, settings.web_port), Handler)
