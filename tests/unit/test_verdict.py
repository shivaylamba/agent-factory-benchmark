import pytest

from cnf.agents.boss import parse_verdict


@pytest.mark.parametrize(
    "reply, word, advice",
    [
        ("APPROVE", "APPROVE", ""),
        ("**CHANGES**\nadd() must add.", "CHANGES", "add() must add."),
        ("CHANGES: handle None", "CHANGES", "handle None"),
        ("The cause is fixed.\n\nVerdict: APPROVED", "APPROVE", "The cause is fixed."),
        ("Let me see.\nCHANGES\nThe upper bound is ignored.", "CHANGES", "The upper bound is ignored."),
        ("The bound is ignored, so I ask for CHANGES", "CHANGES", "The bound is ignored, so I ask for"),
        ("I cannot APPROVE this", None, ""),
        ("The change approves of nothing", None, ""),
        ("", None, ""),
    ],
)
def test_the_verdict_is_found_wherever_it_stands(reply, word, advice):
    assert parse_verdict(reply) == (word, advice)
