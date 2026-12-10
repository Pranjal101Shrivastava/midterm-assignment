"""Settings, read once from the environment (or a .env file next to the repo).

Everything has a default, so `hearth run` works with no configuration at all.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text().splitlines():
        line = line.strip().removeprefix("export ").strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip("'\"")
    return values


@dataclass
class Settings:
    home: Path                      # harness state: the SQLite database lives here
    workspace: Path                 # the agent's working folder (its cwd), with memory/ and history/
    policy_file: Path               # permission rules (see permissions.py)
    engine: str = "claude"          # which agent SDK is the brain: 'claude' or 'mock'
    model: str | None = None        # passed to the engine; None = the engine's default
    approval_timeout: float = 300   # seconds to wait for a human before an 'ask' becomes a 'deny'
    web_host: str = "127.0.0.1"
    web_port: int = 8765
    web_token: str | None = None    # required on every web request when set
    idle_minutes: int = 60          # resume the chat session if it was used this recently
    max_background: int = 2         # timer/webhook runs allowed at once
    run_timeout: float = 900        # hard ceiling for one agent run, in seconds
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def db_path(self) -> Path:
        return self.home / "hearth.db"

    @property
    def memory_dir(self) -> Path:
        return self.workspace / "memory"

    @property
    def history_dir(self) -> Path:
        return self.workspace / "history"


def load(**overrides) -> Settings:
    env = {**_read_dotenv(ROOT / ".env"), **{k: v for k, v in os.environ.items() if v}}

    def get(name: str, default=None):
        return env.get(f"HEARTH_{name}", default)

    settings = Settings(
        home=Path(get("HOME", ROOT / "data")).expanduser().resolve(),
        workspace=Path(get("WORKSPACE", ROOT / "workspace")).expanduser().resolve(),
        policy_file=Path(get("POLICY", ROOT / "policy.json")).expanduser().resolve(),
        engine=get("ENGINE", "claude"),
        model=get("MODEL"),
        approval_timeout=float(get("APPROVAL_TIMEOUT", 300)),
        web_host=get("WEB_HOST", "127.0.0.1"),
        web_port=int(get("WEB_PORT", 8765)),
        web_token=get("WEB_TOKEN"),
        idle_minutes=int(get("IDLE_MINUTES", 60)),
        max_background=int(get("MAX_BACKGROUND", 2)),
        run_timeout=float(get("RUN_TIMEOUT", 900)),
    )
    for key, value in overrides.items():
        if value is not None:
            setattr(settings, key, value)
    return settings
