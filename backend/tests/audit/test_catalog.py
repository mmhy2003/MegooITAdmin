import importlib
import re
from pathlib import Path

import pytest
from audit_helpers import put_event
from sqlalchemy import select

from app.audit import AuditEvent
from app.audit.catalog import CATEGORIES, OTHER, SYSTEM_COMPONENTS, category_condition, category_of
from app.audit.events import ACTION_PATTERN
from app.core.db import SessionLocal

APP = Path(__file__).resolve().parents[2] / "app"
ACTION_MODULES = sorted(
    {f"app.{path.parent.name}.actions" for path in APP.glob("*/actions.py")}
    | {"app.gateway.audit", "app.executor.audit", "app.agents.actions", "app.relay.audit"}
)


@pytest.mark.parametrize(
    ("action", "key"),
    [
        ("auth.signed_in", "accounts"),
        ("access.denied", "blocked"),
        ("tool_call.blocked", "blocked"),
        ("tool_call.run", "agents"),
        ("execution.refused", "blocked"),
        ("execution.finished", "executions"),
        ("kb_entry.created", "knowledge"),
        ("kb_entry.worked", "knowledge"),
        ("kb_entry.facts_changed", "knowledge"),
        ("audit.searched", "audit"),
        ("search.reindexed", "search"),
        ("foo.bar", "other"),
    ],
)
def test_an_action_belongs_to_its_category(action, key):
    assert category_of(action).key == key


def action_constants() -> list[tuple[str, str]]:
    found = []
    for name in ACTION_MODULES:
        module = importlib.import_module(name)
        for attribute, value in vars(module).items():
            if not attribute.startswith("__") and isinstance(value, str) and re.match(ACTION_PATTERN, value):
                found.append((name, value))
    return found


def test_every_action_the_app_records_has_a_category():
    found = action_constants()
    assert len(found) > 100
    assert [(module, action) for module, action in found if category_of(action) is OTHER] == []


def test_category_keys_are_unique_and_other_stands_apart():
    keys = [category.key for category in CATEGORIES]
    assert len(keys) == len(set(keys))
    assert OTHER.key not in keys


def test_the_relay_is_a_system_component():
    assert "relay" in SYSTEM_COMPONENTS


def test_the_indexer_is_a_system_component():
    assert "indexer" in SYSTEM_COMPONENTS


def test_an_unknown_category_is_refused():
    with pytest.raises(ValueError):
        category_condition("nope")


ROWS = {
    "auth.signed_in": "accounts",
    "user.created": "accounts",
    "access.denied": "blocked",
    "gateway.access_denied": "blocked",
    "relay.access_denied": "blocked",
    "tool_call.blocked": "blocked",
    "execution.refused": "blocked",
    "tool_call.run": "agents",
    "gateway.started": "agents",
    "execution.finished": "executions",
    "audit.searched": "audit",
    "server_group.created": "inventory",
    "vault.unsealed": "secrets",
    "search.reindexed": "search",
    "foo.bar": "other",
}


@pytest.mark.usefixtures("empty_audit_log")
async def test_a_category_condition_selects_its_events():
    for action in ROWS:
        await put_event(action=action)
    async with SessionLocal() as session:
        for key in [category.key for category in CATEGORIES] + [OTHER.key]:
            selected = (
                await session.execute(select(AuditEvent.action).where(category_condition(key)))
            ).scalars().all()
            assert sorted(selected) == sorted(action for action, want in ROWS.items() if want == key), key
