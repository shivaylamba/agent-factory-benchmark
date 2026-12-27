import httpx
import pytest
import yaml
from pydantic import ValidationError

from cnf.config import ROOT, Config, Price, interpolate, load_config
from cnf.llm.pricing import check_models, cost_usd, load_catalog, parse_api_catalog, parse_public_catalog


def raw():
    return yaml.safe_load(interpolate((ROOT / "config.yaml").read_text(), {}))


def test_shipped_config_is_valid():
    assert load_config(env={}).benchmark.architectures == ["A1", "A3", "A2", "A4"]  # A2 separates the runs that share a prefix


@pytest.mark.parametrize("section,key,value", [
    ("benchmark", "architectures", ["A9"]), ("budget", "max_usd_per_run", -1), ("budget", "max_usd_total", 0),
    ("gate", "network", "bridge"), ("benchmark", "seeds", [1]), ("api", "typo", 1),
])  # fmt: skip
def test_bad_config_is_rejected(section, key, value):
    data = raw()
    data[section][key] = value
    with pytest.raises(ValidationError):
        Config.model_validate(data)


def test_env_interpolation():
    assert interpolate("${X:-a}", {}) == "a"
    assert interpolate("${X:-a}", {"X": "b"}) == "b"
    with pytest.raises(ValueError):
        interpolate("${X}", {})


def test_missing_cached_price_is_flagged_and_charged_in_full():
    prices, _ = parse_public_catalog(
        [{"model_id": "m", "input_price_per_million_tokens": 1.0, "output_price_per_million_tokens": 2.0}]
    )
    assert prices["m"].cached_price_missing and prices["m"].cached == 1.0
    api, _ = parse_api_catalog(
        {"data": [{"id": "m", "pricing": {"prompt": "0.000001", "completion": "0.000002", "input_cache_read": None}}]}
    )
    assert api["m"].cached_price_missing and api["m"].cached == 1.0


def test_cost_matches_the_prd_worked_example():
    flash = Price(input=0.30, cached_input=0.006, output=1.20)
    assert cost_usd(flash, 300_000, 0, 0)[0] == pytest.approx(0.09)
    assert cost_usd(flash, 300_000, 300_000, 0)[0] == pytest.approx(0.0018)
    with_cache, without = cost_usd(flash, 312_004, 298_368, 1410)
    assert with_cache == pytest.approx(0.00757, abs=1e-4) and without == pytest.approx(0.09529, abs=1e-4)


def catalog(cfg, handler, env=None):
    return load_catalog(cfg, env=env or {}, transport=httpx.MockTransport(handler))


def test_price_source_order():
    cfg = load_config(env={})
    api = {
        "data": [{"id": cfg.models.builder, "pricing": {"prompt": "0.000009", "completion": "0.000001", "input_cache_read": "0"}}]
    }

    def only_api(request):
        return httpx.Response(200, json=api) if "verbose" in str(request.url) else httpx.Response(403)

    live = catalog(cfg, only_api)
    assert live.source == "api catalog" and live.price(cfg.models.builder).input == 9
    assert any("not in the catalog" in p for p in check_models(cfg, live))
    down = catalog(cfg, lambda r: httpx.Response(500))
    assert down.source.startswith("config snapshot") and not check_models(cfg, down)
    env = catalog(cfg, only_api, {"NEBIUS_INPUT_PRICE": "7"})
    assert env.source.startswith("env override") and env.price(cfg.models.builder).input == 7
