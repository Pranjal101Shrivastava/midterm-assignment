# The agent's workspace

This folder is the agent's working directory (its `cwd`). At runtime the harness creates:

- `memory/MEMORY.md` – facts and standing orders, loaded into every run's system prompt
- `memory/notes/*.md` – longer notes the agent keeps, listed in MEMORY.md
- `history/YYYY-MM-DD.md` – a log of every exchange, written by the harness
- `notes/` – scratch files the agent may write without asking (see `policy.json`)

`memory/` and `history/` are git-ignored: they are personal. Back them up separately.
