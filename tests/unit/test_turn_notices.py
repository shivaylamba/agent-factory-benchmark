import asyncio
from types import SimpleNamespace

from cnf.agents import builder as b


def test_turn_notices_are_appended_and_never_carried_into_a_reset():
    sent = []

    class Client:
        def estimate_tokens(self, model, chars):
            return 0

        async def chat(self, model, messages, meta, tools=None):
            sent.append(list(messages))
            call = {"id": "c", "type": "function", "function": {"name": "list_dir", "arguments": "{}"}}
            return SimpleNamespace(message={"role": "assistant", "content": None, "tool_calls": [call]})

    cfg = SimpleNamespace(factory=SimpleNamespace(max_turns_per_attempt=20), prefix=SimpleNamespace(history_budget_tokens=10**9))
    system = SimpleNamespace(message={"role": "system", "content": "s"}, sha256="x", text="s")
    agent = b.Builder.__new__(b.Builder)
    agent.client, agent.cfg, agent.model, agent.worker_id = Client(), cfg, "m", "b1"
    agent.layout = SimpleNamespace(system=lambda *a: system)
    agent.ledger = SimpleNamespace(emit=lambda *a, **k: None)
    conv = b.Conversation({"ticket_id": "T"}, [{"role": "user", "content": "work"}])
    result = asyncio.run(agent.attempt(conv, SimpleNamespace(call=lambda *a: (True, "ok")), 1))
    assert result.ended == "turn_limit"
    notices = [m["content"][:2].strip() for m in conv.history if m["role"] == "user"]
    assert notices == ["15", "5"]
    for before, after in zip(sent, sent[1:], strict=False):
        assert after[: len(before)] == before  # append-only, so the cached prefix survives
    agent._reset_history(conv, 1, 20, "")
    assert "turns left" not in conv.history[0]["content"]
