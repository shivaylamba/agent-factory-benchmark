import pytest

from cnf.config import ROOT, load_config


@pytest.mark.parametrize(
    "name, changes",
    [
        ("small-prefix", {"builder_budget_tokens": 10_000, "boss_budget_tokens": 10_000}),
        ("300k-prefix", {"builder_budget_tokens": 300_000, "boss_budget_tokens": 300_000}),
        ("big-boss", {"boss_budget_tokens": 880_000, "boss_strip_docs": True, "chars_per_token": 4.6}),
    ],
)
def test_experiment_configs_change_only_what_they_test(name, changes):
    main = load_config(env={}).model_dump()
    other = load_config(ROOT / "bench" / f"config.{name}.yaml", env={}).model_dump()
    assert main["prefix"]["builder_budget_tokens"] == main["prefix"]["boss_budget_tokens"] == 100_000
    main["prefix"].update(changes)
    assert other == main
