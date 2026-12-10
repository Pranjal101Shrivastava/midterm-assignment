"""The pieces together: inbox -> worker -> engine (mock) -> tools / gate -> outbox."""
import json
import threading
import time
import urllib.request
from datetime import timedelta

from hearth import inbox, outbox, permissions, timers
from hearth.channels.common import submit
from hearth.daemon import Daemon
from hearth.engines.mock import MockEngine
from hearth.store import utcnow


def replies(store, channel="cli"):
    return [m["text"] for m in outbox.take(store, channel)]


def test_message_in_reply_out(worker, store):
    submit(store, "hello there", "cli")
    assert worker.step(inbox.CHAT)
    out = replies(store)
    assert len(out) == 1 and "hello there" in out[0]
    assert store.one("SELECT status FROM events")["status"] == "done"
    assert worker.memory.history.glob("*.md")  # the exchange was logged


def test_chat_resumes_its_session_and_timer_runs_get_a_fresh_one(worker, store):
    submit(store, "hi", "cli"); worker.step(inbox.CHAT)
    first = store.one("SELECT session_id FROM sessions")["session_id"]
    submit(store, "again", "cli"); worker.step(inbox.CHAT)
    assert store.one("SELECT session_id FROM sessions")["session_id"] == first
    submit(store, "/new", "cli"); worker.step(inbox.CHAT)
    assert store.one("SELECT session_id FROM sessions") is None
    assert replies(store)[-1] == "Started a new conversation."


def test_reminder_round_trip(worker, store):
    """'remind me' -> set_timer tool -> timer row -> scheduler -> inbox -> fresh run -> send_message -> outbox."""
    submit(store, "remind me in 2 minutes to drink water", "cli")
    worker.step(inbox.CHAT)
    assert "reminder #1 set" in replies(store)[0]
    assert timers.fire_due(store, utcnow() + timedelta(minutes=3))
    assert worker.step(inbox.BACKGROUND)
    out = replies(store)
    assert out == ["Reminder: drink water"]  # sent mid-run; the final 'NOTHING' stays quiet


def test_memory_survives_a_new_session(worker, store):
    submit(store, "remember that my favourite tea is sencha", "cli"); worker.step(inbox.CHAT)
    submit(store, "/new", "cli"); worker.step(inbox.CHAT)
    replies(store)
    submit(store, "what do you remember about me?", "cli"); worker.step(inbox.CHAT)
    assert "sencha" in replies(store)[0]


def test_allowed_tool_runs_denied_tool_does_not(worker, store):
    submit(store, "run `echo hello from bash`", "cli"); worker.step(inbox.CHAT)
    assert "hello from bash" in replies(store)[0]
    submit(store, "run `sudo whoami`", "cli"); worker.step(inbox.CHAT)
    out = replies(store)[0]
    assert "DENIED" in out and "Blocked by the harness policy" in out
    kinds = [r["detail"][:5] for r in store.all("SELECT detail FROM audit WHERE kind = 'permission'")]
    assert kinds == ["ALLOW", "DENY "]


def test_ask_rule_pauses_the_run_until_approved(worker, store):
    submit(store, "run `echo secret plans`", "cli")
    run = threading.Thread(target=worker.step, args=(inbox.CHAT,))
    run.start()
    for _ in range(100):  # the run blocks; the approval request reaches the channel
        pending = store.one("SELECT id FROM approvals WHERE status = 'pending'")
        if pending:
            break
        time.sleep(0.05)
    assert pending and run.is_alive()
    assert "Approval #" in replies(store)[0]
    assert submit(store, f"/approve {pending['id']}", "cli") == f"approval #{pending['id']} approved"
    run.join(5)
    assert "secret plans" in replies(store)[0]


def test_failed_run_retries_then_tells_the_person(worker, store):
    class Broken(MockEngine):
        def run(self, request):
            raise RuntimeError("engine exploded")
    worker.engine = Broken()
    submit(store, "hi", "cli")
    worker.step(inbox.CHAT)  # first failure: back in the queue
    assert replies(store) == []
    worker.step(inbox.CHAT)  # second failure: failed, and the person hears about it
    assert "engine exploded" in replies(store)[0]
    assert store.one("SELECT status FROM events")["status"] == "failed"


def test_daemon_end_to_end_over_http(settings):
    settings.web_port = 0  # any free port
    daemon = Daemon(settings, engine=MockEngine())
    daemon.start()
    port = daemon.httpd.server_address[1]
    base = f"http://127.0.0.1:{port}"

    def post(path, body):
        req = urllib.request.Request(base + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
        return json.load(urllib.request.urlopen(req))

    try:
        assert "queued" in post("/api/say", {"text": "remind me in 1 second to look up"})["result"]
        deadline = time.time() + 10
        texts = []
        while time.time() < deadline:
            state = json.load(urllib.request.urlopen(base + "/api/state"))
            texts = [m["text"] for m in state["transcript"] if m["who"] == "agent"]
            if any("Reminder: look up" in t for t in texts):
                break
            time.sleep(0.3)
        assert any("reminder #1 set" in t for t in texts)
        assert any("Reminder: look up" in t for t in texts)  # the scheduler fired it, unprompted
        assert "queued" in post("/api/webhook", {"text": "deploy finished", "source": "ci"})["result"]
        req = urllib.request.Request(base + "/api/say", b"text=hi")  # not JSON: refused
        try:
            urllib.request.urlopen(req)
            assert False
        except urllib.error.HTTPError as error:
            assert error.code == 415
    finally:
        daemon.shutdown(grace=5)


def test_batched_messages_are_one_run(worker, store):
    submit(store, "remember that I work nights", "cli")
    submit(store, "remind me in 5 minutes to eat", "cli")
    assert worker.step(inbox.CHAT)
    assert not worker.step(inbox.CHAT)  # both were taken by the first run
    reply = replies(store)[0]
    assert "remember" in reply and "reminder #1" in reply
    assert "work nights" in worker.memory.core()


def test_webhook_wakes_the_agent_in_the_background(worker, store):
    inbox.put(store, "[Webhook from ci] build #42 failed", source="webhook", channel="cli")
    assert not worker.step(inbox.CHAT)
    assert worker.step(inbox.BACKGROUND)
    assert replies(store) == ["Heads-up from ci: build #42 failed"]
