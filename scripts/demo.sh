#!/usr/bin/env bash
# A narrated, offline walk-through of every piece of the harness (no API key needed).
# Good for recording: it starts the daemon, then drives it from "outside" the way
# a person, a timer and a webhook would.
#
#   ./scripts/demo.sh            # mock brain (free, deterministic)
#   ENGINE=claude ./scripts/demo.sh   # the real thing (needs Claude login)
set -euo pipefail
cd "$(dirname "$0")/.."
HEARTH=${HEARTH:-.venv/bin/hearth}
export HEARTH_HOME=$(mktemp -d) HEARTH_WORKSPACE=$(mktemp -d) HEARTH_WEB_PORT=${PORT:-8765} HEARTH_APPROVAL_TIMEOUT=60
step() { printf '\n\033[1;33m== %s\033[0m\n' "$*"; sleep "${PAUSE:-1.5}"; }
wait_idle() { for _ in $(seq 1 120); do $HEARTH status | grep -q "processing\|inbox:     .*pending" || return 0; sleep 0.5; done; }

step "1. Start the always-on daemon (scheduler + worker lanes + web dashboard on :$HEARTH_WEB_PORT)"
$HEARTH run --engine "${ENGINE:-mock}" & DAEMON=$!
trap 'kill $DAEMON 2>/dev/null; wait $DAEMON 2>/dev/null' EXIT
sleep 2; $HEARTH status

step "2. INBOX: a message goes in as a row in the events table"
$HEARTH say "remember that I prefer short answers"
wait_idle; $HEARTH inbox -n 3

step "3. OUTBOX: the reply waits there until a channel delivers it"
$HEARTH outbox

step "4. MEMORY: the agent wrote it to memory/MEMORY.md, loaded into every future run"
$HEARTH memory

step "5. TIMERS: ask for a reminder; the agent calls its set_timer tool"
$HEARTH say "remind me in 5 seconds to stretch"
wait_idle; $HEARTH timers
step "   ...nobody types anything. The scheduler fires the timer into the inbox and a fresh session runs it"
sleep 6; wait_idle; $HEARTH outbox | head -4

step "6. PERMISSIONS: an allowed command runs, a denied one never does"
$HEARTH check Bash "ls -la"; $HEARTH check Bash "sudo rm -rf /"; $HEARTH check Bash "git push origin main"
$HEARTH say 'run `ls -a`'; wait_idle
$HEARTH say 'run `sudo whoami`'; wait_idle; $HEARTH outbox | head -4

step "7. APPROVALS: 'git push' is an ask rule, so the run pauses until a person answers"
$HEARTH say 'run `git push origin main`'
sleep 2; $HEARTH approvals
step "   ...we say no (could also be /deny 1 in chat, or the Deny button on the dashboard)"
$HEARTH deny 1; wait_idle; $HEARTH outbox | head -3

step "8. WEBHOOK: anything can wake the agent: CI, a script, cron, another service"
$HEARTH webhook --source ci "build #42 failed on main"; wait_idle; $HEARTH outbox | head -3

step "9. AUDIT: every tool call and permission decision is on record"
$HEARTH audit -n 15

step "10. Crash safety: kill -9 the daemon mid-flight, start it again, nothing is lost"
$HEARTH remind 0.05 "this timer was due while the daemon was dead"
kill -9 $DAEMON; wait $DAEMON 2>/dev/null || true; sleep 11
$HEARTH status | head -2
$HEARTH run --engine "${ENGINE:-mock}" & DAEMON=$!
sleep 4; wait_idle; $HEARTH outbox | head -3

step "Done. Dashboard: http://127.0.0.1:$HEARTH_WEB_PORT  (Ctrl-C to stop)"
wait $DAEMON
