"""Memory: plain Markdown files the agent reads and edits.

Each run of the agent starts with no recollection of the last one (a timer run
is a brand-new session, and even the chat starts fresh after a long pause).
What survives is on disk, in the workspace:

    memory/MEMORY.md         facts and standing orders: loaded into every run's system prompt
    memory/notes/<topic>.md  longer notes, listed in MEMORY.md, read when relevant
    history/YYYY-MM-DD.md    a log of every exchange, written by the harness (read-only for the agent)

Files, not a vector database: you can open them, fix them, and back them up with git.
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

INDEX_HEADER = "# Memory\n\nFacts about the person and standing orders. Keep this short: it is loaded into every run.\n\n"
MAX_INDEX_CHARS = 6000


def _slug(topic: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-")[:40] or "misc"


class Memory:
    def __init__(self, folder: Path, history: Path):
        self.folder, self.history = folder, history
        self.index = folder / "MEMORY.md"
        self.notes = folder / "notes"

    def ensure(self) -> None:
        self.notes.mkdir(parents=True, exist_ok=True)
        self.history.mkdir(parents=True, exist_ok=True)
        if not self.index.exists():
            self.index.write_text(INDEX_HEADER)

    def core(self) -> str:
        """What goes into the system prompt of every run."""
        self.ensure()
        text = self.index.read_text()
        if len(text) > MAX_INDEX_CHARS:
            text = text[:MAX_INDEX_CHARS] + "\n[... MEMORY.md is long: tidy it up]"
        return text

    def remember(self, fact: str, topic: str | None = None) -> str:
        self.ensure()
        fact = " ".join(fact.split())
        if not fact:
            return "error: nothing to remember"
        if topic:
            note = self.notes / f"{_slug(topic)}.md"
            if not note.exists():
                note.write_text(f"# {topic}\n\n")
                self._append(self.index, f"- {topic}: see notes/{note.name}")
            self._append(note, f"- {fact}")
            return f"saved to memory/notes/{note.name}"
        if fact.lower() in self.index.read_text().lower():
            return "already remembered"
        self._append(self.index, f"- {fact}")
        return "saved to memory/MEMORY.md"

    def recall(self, query: str = "") -> str:
        """Lines from any memory file that mention every word of the query (all of MEMORY.md if empty)."""
        self.ensure()
        if not query.strip():
            return self.core()
        words = [w.lower() for w in re.findall(r"\w+", query) if len(w) > 2] or [query.lower()]
        hits = []
        for path in [self.index, *sorted(self.notes.glob("*.md")), *sorted(self.history.glob("*.md"))[-7:]]:
            for line in path.read_text().splitlines():
                low = line.lower()
                if any(w in low for w in words) and line.strip() and not line.startswith("#"):
                    hits.append(f"{path.relative_to(self.folder.parent)}: {line.strip()}")
        return "\n".join(hits[:40]) or f"nothing in memory about {query!r}"

    def forget(self, text: str) -> str:
        self.ensure()
        removed = 0
        for path in [self.index, *self.notes.glob("*.md")]:
            lines = path.read_text().splitlines(keepends=True)
            kept = [l for l in lines if not (l.startswith("- ") and text.lower() in l.lower())]
            removed += len(lines) - len(kept)
            path.write_text("".join(kept))
        return f"forgot {removed} line(s)" if removed else f"nothing matched {text!r}"

    def log(self, who: str, text: str, reply: str) -> None:
        """Append one exchange to today's history file."""
        self.ensure()
        now = datetime.now()
        path = self.history / f"{now:%Y-%m-%d}.md"
        if not path.exists():
            path.write_text(f"# {now:%A %d %B %Y}\n")
        with path.open("a") as f:
            f.write(f"\n## {now:%H:%M:%S} · {who}\n\n**In:** {text.strip()}\n\n**Out:** {reply.strip()}\n")

    @staticmethod
    def _append(path: Path, line: str) -> None:
        text = path.read_text()
        if text and not text.endswith("\n"):
            text += "\n"
        path.write_text(text + line + "\n")
