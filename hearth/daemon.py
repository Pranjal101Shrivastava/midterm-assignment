"""The always-on process: `hearth run`.

Threads, all sharing the SQLite store:
  scheduler   every second: due timers -> inbox, and a heartbeat in kv
  chat lane   one run at a time: a person's conversation must stay in order
  background  timer and webhook runs, up to N at once, each in a fresh session;
              they never wait for the chat, nor it for them
  web         the dashboard + JSON API (channels/web.py), unless --no-web

Stop it with Ctrl-C or SIGTERM: it stops taking new work and lets running
runs finish (up to a grace period). If it is killed instead, the next start
puts any half-done events back in the inbox (inbox.recover).
"""
from __future__ import annotations

import logging
import signal
import threading
import time

from hearth import inbox, timers
from hearth.config import Settings
from hearth.engines.base import get_engine
from hearth.store import Store, to_db, utcnow
from hearth.worker import Worker

log = logging.getLogger("hearth")


class Daemon:
    def __init__(self, settings: Settings, engine=None, web: bool = True):
        self.settings = settings
        self.store = Store(settings.db_path)
        self.engine = engine or get_engine(settings.engine)
        self.worker = Worker(settings, self.store, self.engine)
        self.web = web
        self.stop = threading.Event()
        self.threads: list[threading.Thread] = []
        self.background: list[threading.Thread] = []

    def _spawn(self, name: str, target, *args) -> threading.Thread:
        thread = threading.Thread(target=self._guard, args=(name, target, *args), name=name, daemon=True)
        thread.start()
        return thread

    def _guard(self, name, target, *args):
        try:
            target(*args)
        except Exception:  # one bad loop must never take the agent down silently
            log.exception("%s crashed", name)

    def scheduler_loop(self) -> None:
        while not self.stop.is_set():
            try:
                for event_id in timers.fire_due(self.store):
                    log.info("scheduler: timer fired -> inbox #%s", event_id)
                self.store.kv_set("heartbeat", to_db(utcnow()))
            except Exception:
                log.exception("scheduler tick failed")
            self.stop.wait(1)

    def chat_loop(self) -> None:
        while not self.stop.is_set():
            if not self.worker.step(inbox.CHAT):
                self.stop.wait(0.3)

    def background_loop(self) -> None:
        while not self.stop.is_set():
            self.background = [t for t in self.background if t.is_alive()]
            if len(self.background) < self.settings.max_background:
                events = inbox.claim(self.store, inbox.BACKGROUND)
                if events:
                    self.background.append(self._spawn(f"bg-{events[0]['id']}", self.worker.handle, events))
                    continue
            self.stop.wait(0.3)

    def start(self) -> None:
        recovered = inbox.recover(self.store)
        if recovered:
            log.info("recovered %s event(s) a previous run left half-done", recovered)
        self.store.kv_set("engine", self.engine.name)
        self.store.kv_set("started", to_db(utcnow()))
        self.threads = [self._spawn("scheduler", self.scheduler_loop),
                        self._spawn("chat-lane", self.chat_loop),
                        self._spawn("background-lane", self.background_loop)]
        if self.web:
            from hearth.channels.web import serve
            self.httpd = serve(self.settings, self.store)
            self.threads.append(self._spawn("web", self.httpd.serve_forever))
            log.info("web dashboard on http://%s:%s", self.settings.web_host, self.settings.web_port)
        log.info("hearth is up: engine=%s workspace=%s", self.engine.name, self.settings.workspace)

    def shutdown(self, grace: float = 30) -> None:
        self.stop.set()
        if self.web and hasattr(self, "httpd"):
            self.httpd.shutdown()
        deadline = time.monotonic() + grace
        for thread in self.threads + self.background:
            thread.join(max(0, deadline - time.monotonic()))
        self.store.kv_set("heartbeat", "stopped")
        log.info("hearth stopped")

    def run_forever(self) -> None:
        self.start()
        signal.signal(signal.SIGTERM, lambda *_: self.stop.set())
        try:
            while not self.stop.is_set():
                self.stop.wait(1)
        except KeyboardInterrupt:
            pass
        self.shutdown()
