import json

import pytest

from hearth import config
from hearth.engines.mock import MockEngine
from hearth.memory import Memory
from hearth.permissions import DEFAULT_POLICY, Policy
from hearth.store import Store
from hearth.worker import Worker


@pytest.fixture
def settings(tmp_path):
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({**DEFAULT_POLICY, "ask": DEFAULT_POLICY["ask"] + ["Bash(echo secret*)"]}))
    (tmp_path / "workspace").mkdir()
    return config.load(home=tmp_path / "data", workspace=tmp_path / "workspace", policy_file=policy,
                       engine="mock", approval_timeout=3)


@pytest.fixture
def store(settings):
    return Store(settings.db_path)


@pytest.fixture
def memory(settings):
    m = Memory(settings.memory_dir, settings.history_dir)
    m.ensure()
    return m


@pytest.fixture
def worker(settings, store, memory):
    MockEngine.sessions.clear()
    return Worker(settings, store, MockEngine(), Policy.load(settings.policy_file, settings.workspace), memory)
