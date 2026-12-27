import asyncio
import json
import random
from types import SimpleNamespace

import httpx
import pytest
from helpers import make_catalog

from cnf.cache.manager import CacheManager
from cnf.config import Budget
from cnf.ledger.jsonl import Ledger, read_events, redact
from cnf.llm.budget import BudgetExceeded, BudgetTracker, SpendFile
from cnf.llm.client import CallMeta, FatalLLMError, LLMError, TokenFactoryClient, extract_usage

OK = {"id": "x", "choices": [{"message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
      "usage": {"prompt_tokens": 1000, "completion_tokens": 10, "prompt_tokens_details": {"cached_tokens": 640}}}  # fmt: skip


def limits(**kw):
    base = dict(max_usd_per_run=1, max_usd_total=2, max_usd_per_ticket=0.5, max_prompt_tokens_per_run=10**9)
    return Budget(**{**base, **kw})


def build(cfg, tmp_path, handler, budget=None):
    ledger = Ledger(tmp_path / "run", {"run_id": "r", "architecture": "A3"})
    tracker = BudgetTracker(budget or limits(), "r", SpendFile(tmp_path / "spend.jsonl"), on_event=ledger.emit)
    waits = []

    async def sleep(s):
        waits.append(s)

    client = TokenFactoryClient(
        cfg,
        make_catalog(cfg),
        ledger,
        tracker,
        CacheManager(cfg.cache),
        transport=httpx.MockTransport(handler),
        sleep=sleep,
        rng=random.Random(1),
    )
    return client, tracker, waits


def ask(client, model, **meta):
    return asyncio.run(
        client.chat(model, [{"role": "user", "content": "x"}], CallMeta("builder", ticket_id="T1", **meta), max_tokens=100)
    )


def test_usage_extraction():
    assert extract_usage(OK).cached == 640
    missing = extract_usage({"usage": {"prompt_tokens": 5, "completion_tokens": 1}})
    assert missing.cached == 0 and missing.details_missing
    assert extract_usage({"usage": {"prompt_tokens": 5, "prompt_tokens_details": {"cached_tokens": 9}}}).cached == 5


def test_successful_call_is_priced_and_logged(cfg, tmp_path):
    client, tracker, _ = build(cfg, tmp_path, lambda r: httpx.Response(200, json=OK))
    reply = ask(client, cfg.models.builder)
    expected = (360 * 0.30 + 640 * 0.006 + 10 * 1.20) / 1e6
    assert reply.cost_usd == pytest.approx(expected) == pytest.approx(tracker.run_usd)
    event = read_events(tmp_path / "run/events.jsonl")[-1]
    assert (
        event["event"] == "llm_call"
        and event["uncached_prompt_tokens"] == 360
        and event["cost_usd_no_cache_discount"] > event["cost_usd"]
    )


@pytest.mark.parametrize("status", [429, 500, 529])
def test_retries_with_growing_backoff(cfg, tmp_path, status):
    replies = [httpx.Response(status, text="busy"), httpx.Response(status, text="busy"), httpx.Response(200, json=OK)]
    client, _, waits = build(cfg, tmp_path, lambda r: replies.pop(0))
    assert ask(client, cfg.models.builder).event["retries"] == 2
    assert len(waits) == 2 and 0.5 <= waits[0] <= 1.5 and 1 <= waits[1] <= 3


def test_retry_honours_reset_header(cfg, tmp_path):
    replies = [httpx.Response(429, headers={"x-ratelimit-reset-tokens": "17s"}), httpx.Response(200, json=OK)]
    client, _, waits = build(cfg, tmp_path, lambda r: replies.pop(0))
    ask(client, cfg.models.builder)
    assert waits == [17]


def test_gives_up_and_releases_the_reservation(cfg, tmp_path):
    client, tracker, waits = build(cfg, tmp_path, lambda r: httpx.Response(529))
    with pytest.raises(FatalLLMError):
        ask(client, cfg.models.builder)
    assert len(waits) == cfg.api.max_retries and tracker.run_usd == 0 and tracker._held_usd == pytest.approx(0)


def test_bad_request_is_not_retried_and_auth_is_fatal(cfg, tmp_path):
    client, _, waits = build(cfg, tmp_path, lambda r: httpx.Response(400, text="too long"))
    with pytest.raises(LLMError) as err:
        ask(client, cfg.models.builder)
    assert type(err.value) is LLMError and not waits
    client, _, _ = build(cfg, tmp_path, lambda r: httpx.Response(401))
    with pytest.raises(FatalLLMError):
        ask(client, cfg.models.builder)


def test_breaker_stops_before_the_call(cfg, tmp_path):
    sent = []
    client, _, _ = build(cfg, tmp_path, lambda r: sent.append(1) or httpx.Response(200, json=OK), limits(max_usd_per_ticket=1e-6))
    with pytest.raises(BudgetExceeded) as err:
        ask(client, cfg.models.builder)
    assert err.value.scope == "ticket" and not sent
    assert read_events(tmp_path / "run/events.jsonl")[-1]["event"] == "budget_stop"


def test_parallel_calls_cannot_overspend_together(tmp_path):
    tracker = BudgetTracker(limits(max_usd_per_run=1, max_usd_per_ticket=1), "r", SpendFile(None))
    held = [tracker.reserve(f"T{i}", 0.3, 1) for i in range(3)]
    with pytest.raises(BudgetExceeded):
        tracker.reserve("T9", 0.3, 1)
    tracker.settle(held[0], 0.01, 1)
    tracker.reserve("T9", 0.3, 1)


def test_total_limit_survives_across_runs(tmp_path):
    spend = SpendFile(tmp_path / "s.jsonl")
    first = BudgetTracker(limits(), "a", spend)
    first.settle(first.reserve(None, 0.9, 1), 0.9, 1)
    first.close()
    second = BudgetTracker(limits(max_usd_total=1), "b", spend)
    assert second.before == pytest.approx(0.9)
    with pytest.raises(BudgetExceeded) as err:
        second.reserve(None, 0.2, 1)
    assert err.value.scope == "total"


def test_warning_fires_once(tmp_path):
    events = []
    t = BudgetTracker(limits(), "r", SpendFile(None), on_event=lambda e, **kw: events.append(kw["scope"]))
    for _ in range(2):
        t.settle(t.reserve(None, 0.42, 1), 0.42, 1)
    assert events == ["run"]


def test_cache_classes_and_unexplained_misses(cfg):
    clock = SimpleNamespace(t=0.0)
    m = CacheManager(cfg.cache, clock=lambda: clock.t)

    def see(cached, sha="a", missing=False):
        clock.t += 5
        return m.observe("m", CallMeta("builder", sha), SimpleNamespace(cached=cached, details_missing=missing), 1000)

    first = see(0)
    assert first["cache_class"] == "miss" and not first["miss_unexplained"] and first["gap_since_same_prefix_s"] is None
    assert see(800)["cache_class"] == "hit" and see(799)["cache_class"] == "partial"
    assert see(0)["miss_unexplained"] and not see(0, missing=True)["miss_unexplained"]
    assert see(0, sha="b")["prefix_changed"]


def test_secrets_are_redacted(tmp_path):
    fake = "v1." + "A" * 60 + "." + "B" * 12
    assert "AAAA" not in redact(f"key {fake} end") and "BBBB" not in redact(fake)
    ledger = Ledger(tmp_path / "l", {"run_id": "r"})
    ledger.emit("error", message=f"Bearer {'z' * 40}")
    assert "zzzz" not in (tmp_path / "l/events.jsonl").read_text()


def test_request_body_is_byte_stable(cfg, tmp_path):
    bodies = []
    client, _, _ = build(cfg, tmp_path, lambda r: bodies.append(r.content) or httpx.Response(200, json=OK))
    ask(client, cfg.models.builder)
    ask(client, cfg.models.builder)
    assert bodies[0] == bodies[1] and json.loads(bodies[0])["max_tokens"] == 100
