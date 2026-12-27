"""Versioned prompt templates. A changed prompt gets a new version, never an in-place edit."""

from functools import cache
from pathlib import Path

VERSIONS = {
    "builder_system": 1, "single_system": 1, "tool_policy": 1, "format_rules": 1,
    "boss_system": 1, "boss_plan": 1, "boss_review": 1, "lesson": 1, "boss_backlog": 1, "boss_submission": 2,
}  # fmt: skip


@cache
def template(name: str) -> str:
    return (Path(__file__).parent / f"{name}.v{VERSIONS[name]}.md").read_text(encoding="utf-8")


def fill(name: str, **values) -> str:
    text = template(name)
    for key, value in values.items():
        text = text.replace("{" + key + "}", str(value))
    return text
