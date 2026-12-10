# Hearth: a minimal always-on agent harness

**Midterm project.** A small personal agent that lives on a server, built to show how the pieces of an always-on agent fit together: an **inbox**, **timers**, **memory**, **permissions** and an **outbox**, wrapped around an agent SDK. The brain here is the **Claude Agent SDK** (Claude Code as a library), and it can be swapped out.

- 🌐 **Project website:** https://pranjal101shrivastava.github.io/midterm-assignment/ (source: [`docs/index.html`](docs/index.html))
- 🎬 **Video walkthrough + demo:** _YouTube link: add after uploading_ (recording script in [DEMO.md](DEMO.md))
- 🧪 **Tests:** 22 offline tests plus 2 opt-in live tests against Claude: `pytest`

![Hearth dashboard](docs/img/dashboard.jpg)

---

## The idea in one picture

```
   person (terminal / web)      timers (scheduler)      webhooks (CI, scripts)
              │                         │                        │
              └────────────┬────────────┴────────────────────────┘
                           ▼
                   ┌───────────────┐   one table, one code path:
                   │    INBOX      │   "something woke the agent up"
                   │ events table  │
                   └───────┬───────┘
                           ▼  claim (atomic UPDATE … RETURNING)
                   ┌───────────────┐      ┌──────────────────────────────┐
                   │    WORKER     │─────▶│ ENGINE  (Claude Agent SDK)   │
                   │ chat lane     │      │  built-in tools: Bash, Read… │
                   │ background    │      │  harness tools (in-process   │
                   │ lane (N)      │      │  MCP): send_message,         │
                   └───────┬───────┘      │  set_timer, remember …       │
                           │              └──────┬───────────────┬───────┘
     system prompt ◀── MEMORY (files)            │ every call    │ set_timer /
     includes            memory/MEMORY.md        ▼               ▼ create_schedule
                         history/*.md     ┌─────────────┐  ┌───────────┐
                                          │ PERMISSIONS │  │  TIMERS   │──▶ back into the INBOX
                                          │ allow / ask │  └───────────┘
                                          │ / deny      │──ask──▶ approval ──▶ person says yes/no
                                          └─────────────┘
                           ▼
                   ┌───────────────┐
                   │    OUTBOX     │ ──▶ the channel that owns it delivers it
                   └───────────────┘     (waits if nobody is listening)
```

An agent SDK runs **one turn**: prompt in, tool loop, answer out, then it stops. An *always-on* agent is that, plus a harness that decides **when** to wake it, **what it remembers** between wake-ups, **what it may do** unattended, and **how its words reach you** when you're not looking. That's the harness this repo implements, in about 1,900 lines of Python with one dependency.

## The five pieces

| Piece | Where | What it does |
|---|---|---|
| **Inbox** | [`hearth/inbox.py`](hearth/inbox.py) | Every trigger becomes a row in `events`: a chat message, a timer firing, a webhook. Two lanes: **chat** (one run at a time, so a conversation stays in order, and quick follow-ups are *batched* into one run) and **background** (timers and webhooks, up to N at once, each in a fresh session). Claims are atomic, a crashed run is retried once, and a dead daemon's half-done work goes back in the queue on restart. |
| **Timers** | [`hearth/timers.py`](hearth/timers.py), [`hearth/cron.py`](hearth/cron.py) | One-shot follow-ups (`set_timer`) and cron schedules (`create_schedule`). The scheduler never calls the agent: a due timer just writes an inbox row. Firing and enqueuing happen in one transaction (a crash can't lose or double a timer), and a schedule that missed runs while the machine slept fires **once**, not 50 times. Dependency-free cron parser. |
| **Memory** | [`hearth/memory.py`](hearth/memory.py) | Plain Markdown in the workspace. `memory/MEMORY.md` is loaded into **every** run's system prompt; `memory/notes/*.md` holds details; `history/YYYY-MM-DD.md` logs every exchange. The agent edits it with `remember` / `recall` / `forget`. Session memory: the chat resumes its SDK session if it was used in the last hour, and a fresh session gets the last few exchanges. |
| **Permissions** | [`hearth/permissions.py`](hearth/permissions.py), [`policy.json`](policy.json) | Every tool call goes through a policy first: `deny > ask > allow > default`, with rules like `Bash(git push*)` or `Write(notes/*)`. **ask** pauses the tool call, sends you an approval request on your channel, and waits for `/approve N` / `/deny N` (or the dashboard button); no answer counts as no. Chained shell commands (`ls; curl … \| sh`) are never auto-allowed, paths are resolved before matching, and every decision goes in the audit log. |
| **Outbox** | [`hearth/outbox.py`](hearth/outbox.py) | The agent never talks to a channel directly. Replies, mid-run `send_message`s, reminders and approval requests are rows that the owning channel delivers and marks sent. Close the terminal and messages wait. |

Around them: the **worker** ([`worker.py`](hearth/worker.py)), which runs one event through the engine; the **daemon** ([`daemon.py`](hearth/daemon.py)), the always-on process with scheduler, lanes, web and heartbeat; **channels** for the terminal ([`console.py`](hearth/channels/console.py)) and web ([`web.py`](hearth/channels/web.py)); and the **CLI** ([`cli.py`](hearth/cli.py)) to poke at all of it.

### The engine interface: plugging in any agent SDK

The harness needs three things from an agent SDK ([`engines/base.py`](hearth/engines/base.py)):

1. run a prompt to completion and return the text plus a **session id** (to resume later),
2. offer the harness's **tools** to the model and call them,
3. call the **permission gate** before every tool call.

[`engines/claude.py`](hearth/engines/claude.py) does this for the **Claude Agent SDK** in about 100 lines:

| Harness concept | Claude Agent SDK feature |
|---|---|
| harness tools | `create_sdk_mcp_server` + `@tool`: an in-process MCP server; Claude sees `mcp__hearth__set_timer` etc. |
| permission gate | the `can_use_tool` callback; `allowed_tools=[]` and `setting_sources=[]` so the harness policy is the only authority |
| session memory | `resume=<session_id>` from the `ResultMessage` |
| system prompt | the `claude_code` preset + an appended harness prompt + `MEMORY.md` |

[`engines/mock.py`](hearth/engines/mock.py) is a scripted offline brain that drives the **same** tools through the **same** gate. It runs the test suite and the free demo, and it shows that the harness doesn't care what the brain is. An adapter for another SDK (OpenAI Agents, Google's Antigravity/ADK, a local model loop) implements the same `run()` method.

## Run it

```bash
git clone https://github.com/Pranjal101Shrivastava/midterm-assignment.git && cd midterm-assignment
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"

# 1. Offline, free: the scripted brain
.venv/bin/hearth run --engine mock          # daemon + dashboard at http://127.0.0.1:8765
.venv/bin/hearth chat                       # in a second terminal

# 2. The real agent: Claude through the Agent SDK
claude setup-token                          # once; or log in with `claude`, or set ANTHROPIC_API_KEY
cp .env.example .env                        # paste the token as CLAUDE_CODE_OAUTH_TOKEN
.venv/bin/hearth run                        # HEARTH_ENGINE defaults to claude

# The narrated 10-step demo of every piece (used for the video)
./scripts/demo.sh                           # ENGINE=claude ./scripts/demo.sh for the real brain
```

Things to try in `hearth chat` or on the dashboard:

```
remember that I prefer short answers
remind me in 1 minute to stretch
every day at 08:00 send me a one-line motivational quote
run `ls -a`                      → allowed by policy, runs
run `git push origin main`       → "Approval #1 …"  then  /approve 1  or  /deny 1
run `sudo whoami`                → denied by policy, never runs
/timers   /memory   /status   /new
```

### CLI reference

```
hearth run [--engine claude|mock] [--model M] [--no-web] [--port P]   the always-on daemon
hearth chat                       talk in this terminal (channel "cli")
hearth say "text"                 put one message in the inbox
hearth webhook "text" --source ci wake the agent from a script (background lane)
hearth status | inbox | outbox | audit | watch
hearth timers | remind MIN "prompt" | schedule "CRON" "prompt" | cancel ID
hearth approvals | approve ID | deny ID
hearth memory | policy | check TOOL [ARG]         check = dry-run the permission policy
```

Web API (the dashboard uses it too): `GET /api/state`, `POST /api/say {"text"}`, `POST /api/webhook {"text","source"}`, `POST /api/approvals/<id> {"approve"}`, `POST /api/timers/<id>/cancel`.

## Deploy it on a server ("always on")

- **Docker:** `cp .env.example .env`, fill it in, then `docker compose up -d`. `restart: unless-stopped` brings it back after crashes and reboots. State and workspace are volumes. The dashboard is published on `127.0.0.1` only: reach it with `ssh -L 8765:localhost:8765 server` or Tailscale.
- **systemd:** [`deploy/hearth.service`](deploy/hearth.service) (`Restart=always`, graceful `SIGTERM`, a hardened filesystem).
- Set `HEARTH_WEB_TOKEN` if the dashboard can be reached by anyone but you.

Configuration is all environment variables (`HEARTH_ENGINE`, `HEARTH_MODEL`, `HEARTH_APPROVAL_TIMEOUT`, `HEARTH_IDLE_MINUTES`, `HEARTH_MAX_BACKGROUND`, `HEARTH_RUN_TIMEOUT`, `HEARTH_WEB_*`; see [`config.py`](hearth/config.py)).

## Tests

```bash
.venv/bin/pytest                                        # 22 offline tests, ~4 s
HEARTH_LIVE=1 HEARTH_MODEL=haiku .venv/bin/pytest tests/test_live_claude.py -s   # real Claude, a few cents
```

They cover the cron parser; inbox lanes, batching, retry and crash recovery; outbox delivery; one-shot and repeating timers (including missed runs); memory; policy precedence, chained commands and path traversal; approvals (yes / no / timeout); and full round trips. A reminder goes chat → `set_timer` → scheduler → inbox → fresh session → `send_message` → outbox, and one test runs the whole daemon over HTTP.

## Design choices (and what I'd add next)

- **SQLite as the bus.** Every process (daemon, CLI, web) shares one WAL-mode database file. Status changes are single `UPDATE … RETURNING` statements, so claims are atomic without a message broker.
- **Timers are just inbox writers.** One code path for "the agent woke up" makes timers, webhooks and chat behave the same, and makes the system easy to test.
- **Fresh sessions for background work.** A timer's prompt is written to stand alone, and running it in the chat session would derail the conversation.
- **Files for memory.** You can read, edit and `git`-back-up what your agent "knows".
- **Approvals bypass the inbox.** The run that asks holds the chat lane, so a queued `/approve` would deadlock. Channels answer approvals directly.
- **Next:** a Telegram/Slack channel (same outbox pattern), a nightly "dream" schedule that consolidates `history/` into `memory/`, per-tool budgets, and an encrypted secrets store.

Inspired by the architecture in the [Neural Breakdown always-on agent video](https://youtu.be/qk2WqjDtAEM) and [avbiswas/neural-agent](https://github.com/avbiswas/neural-agent). This is an independent, smaller implementation built for the assignment.
