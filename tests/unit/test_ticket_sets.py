from cnf import cli
from cnf.config import ROOT, load_config


def test_pilot_tickets_are_left_out_of_the_benchmark_only():
    cfg = load_config(ROOT / "config.yaml")
    pilot = set(cfg.benchmark.pilot_tickets)
    ids = lambda tickets: {t["ticket_id"] for t in tickets}  # noqa: E731
    everything, benchmark = ids(cli._tickets(cfg, pilot=True)), ids(cli._tickets(cfg))
    assert len(pilot) == 4 and pilot < everything
    assert benchmark == everything - pilot and len(benchmark) == 30
    assert ids(cli._tickets(cfg, only=",".join(pilot))) == pilot
