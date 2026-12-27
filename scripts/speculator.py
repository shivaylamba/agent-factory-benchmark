#!/usr/bin/env python
"""Side experiment: train a draft model for speculative decoding on a coding agent's own conversations.

  collect   run Qwen3-30B as the Builder on every ticket and keep the conversations (no gate, no Boss)
  dataset   turn them into token files; eight tickets are held out for validation
  train     upload the files and create one training job
  evaluate  measure the drafter on the held-out tickets
  status    print the job, its events and its checkpoints

Everything is written to work/speculator/, which is not tracked. `dataset` needs the tokenizer:
uv run --with transformers --with jinja2 python scripts/speculator.py dataset
"""

import argparse
import asyncio
import json
import os
import random
import time

import httpx

from cnf.agents.builder import Builder, Conversation, make_box
from cnf.cache.layouts import Layout
from cnf.cache.manager import CacheManager
from cnf.config import ROOT, load_config
from cnf.ledger.jsonl import Ledger
from cnf.llm.budget import BudgetExceeded, BudgetTracker, SpendFile
from cnf.llm.client import FatalLLMError, TokenFactoryClient
from cnf.llm.pricing import load_catalog
from cnf.repo.prepare import ensure_base
from cnf.sandbox.docker_runner import DockerRunner
from cnf.tools.schemas import TOOLS
from cnf.workspace.worktrees import Workspace

MODEL = "Qwen/Qwen3-30B-A3B-Instruct-2507"
OUT = ROOT / "work" / "speculator"
HELD_OUT = 8
CONTEXT = 16384


def tickets(cfg) -> list[dict]:
    return [json.loads(line) for line in (ROOT / cfg.benchmark.tickets_manifest).read_text().splitlines() if line.strip()]


def held_out(rows: list[dict]) -> set[str]:
    return set(random.Random(0).sample(sorted(t["ticket_id"] for t in rows), HELD_OUT))


async def collect(cfg, passes: int, limit_usd: float, only: str | None) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    cfg = cfg.model_copy(update={"budget": cfg.budget.model_copy(update={"max_usd_per_run": limit_usd})})
    rows, held, path = tickets(cfg), held_out(tickets(cfg)), OUT / "conversations.jsonl"
    done = {(r["ticket_id"], r["pass"]) for r in map(json.loads, path.read_text().splitlines())} if path.exists() else set()
    jobs = [(t, n) for n in range(1, passes + 1) for t in rows if (t["ticket_id"], n) not in done]
    jobs = [(t, n) for t, n in jobs if (n == 1 or t["ticket_id"] not in held) and (not only or t["ticket_id"] in only.split(","))]
    run_id = f"speculator-{time.strftime('%Y%m%dT%H%M%S')}"
    ledger = Ledger(OUT / run_id, {"run_id": run_id, "architecture": "speculator"}, sqlite=False)
    budget = BudgetTracker(cfg.budget, run_id, SpendFile(ROOT / cfg.budget.spend_file), on_event=ledger.emit)
    client = TokenFactoryClient(cfg, load_catalog(cfg), ledger, budget, CacheManager(cfg.cache))
    space = Workspace(ROOT / "work" / "runs" / run_id, ensure_base(cfg, log=print))
    runner, layout = DockerRunner(cfg.gate, 2), Layout("plain", run_id, max_turns=cfg.factory.max_turns_per_attempt)
    queue, stop = asyncio.Queue(), []
    for job in jobs:
        queue.put_nowait(job)

    async def work(worker: str) -> None:
        while not queue.empty() and not stop:
            ticket, n = queue.get_nowait()
            name = f"{ticket['ticket_id']}-{n}"
            tree = await asyncio.to_thread(space.create, name)
            conv = Conversation(ticket, layout.builder_tail(ticket, None, backlog=rows))
            try:
                result = await Builder(cfg, client, ledger, layout, worker, MODEL).attempt(conv, make_box(tree, cfg, runner), n)
            except (BudgetExceeded, FatalLLMError) as exc:
                stop.append(str(exc))
                return
            finally:
                await asyncio.to_thread(space.remove, name)
            messages = [layout.system("builder", ticket, n).message, *conv.tail, *conv.history]
            row = {
                "ticket_id": ticket["ticket_id"],
                "pass": n,
                "ended": result.ended,
                "turns": result.turns,
                "messages": messages,
            }
            with path.open("a") as f:
                f.write(json.dumps(row) + "\n")
            print(f"{name}: {result.ended} after {result.turns} turns, ${budget.run_usd:.2f}, {queue.qsize()} left", flush=True)

    try:
        await asyncio.gather(*(work(f"q{i}") for i in range(1, 9)))
    finally:
        await client.aclose()
        budget.close()
        ledger.close()
        space.destroy()
    print("stopped:" if stop else "collected", *stop)


def dataset(cfg, max_tokens: int) -> None:
    from transformers import AutoTokenizer

    tok, held = AutoTokenizer.from_pretrained(MODEL), held_out(tickets(cfg))
    mark = tok.encode("<|im_start|>assistant\n", add_special_tokens=False)
    end = tok.convert_tokens_to_ids("<|im_end|>")
    parts = {"train": [], "validation": []}
    for row in map(json.loads, (OUT / "conversations.jsonl").read_text().splitlines()):
        for m in row["messages"]:
            for call in m.get("tool_calls") or []:
                try:
                    call["function"]["arguments"] = json.loads(call["function"]["arguments"])
                except json.JSONDecodeError:
                    pass
        text = tok.apply_chat_template(row["messages"], tools=TOOLS, tokenize=False)
        ids = tok.encode(text, add_special_tokens=False)
        labels, i = [-100] * len(ids), 0
        while i < len(ids):  # train on what the model wrote, not on the ticket or on tool results
            if ids[i : i + len(mark)] == mark:
                i += len(mark)
                while i < len(ids):
                    labels[i] = ids[i]
                    i += 1
                    if ids[i - 1] == end:
                        break
            else:
                i += 1
        kind = "validation" if row["ticket_id"] in held else "train"
        for at in range(0, len(ids), CONTEXT):
            if any(x != -100 for x in labels[at : at + CONTEXT]):
                parts[kind].append((ids[at : at + CONTEXT], labels[at : at + CONTEXT]))
    random.Random(0).shuffle(parts["train"])
    for kind, rows in parts.items():
        total = written = learned = 0
        with (OUT / f"{kind}.jsonl").open("w") as f:
            for ids, labels in rows:
                if total + len(ids) > max_tokens:
                    break
                f.write(json.dumps({"input_ids": ids, "attention_mask": [1] * len(ids), "labels": labels}) + "\n")
                total, written, learned = total + len(ids), written + 1, learned + sum(x != -100 for x in labels)
        print(f"{kind}: {written} of {len(rows)} sequences, {total:,} tokens, {learned:,} of them written by the model")


def api(cfg) -> httpx.Client:
    headers = {"Authorization": f"Bearer {os.environ[cfg.api.api_key_env]}"}
    return httpx.Client(base_url=cfg.api.base_url.rstrip("/") + "/", headers=headers, timeout=600)


def train(cfg, epochs: int) -> None:
    job_file = OUT / "job.json"
    if job_file.exists():
        raise SystemExit("a job was already created; see `status`")
    with api(cfg) as http:
        known = OUT / "files.json"  # so that a rejected job request does not upload the files again
        ids = json.loads(known.read_text()) if known.exists() else {}
        for kind in {"train", "validation"} - set(ids):
            with (OUT / f"{kind}.jsonl").open("rb") as f:
                r = http.post("files", data={"purpose": "fine-tune"}, files={"file": (f"cnf-speculator-{kind}.jsonl", f)})
            r.raise_for_status()
            ids[kind] = r.json()["id"]
            known.write_text(json.dumps(ids))
        hyper = {
            "batch_size": 4, "learning_rate": 0.0075, "n_epochs": epochs, "warmup_ratio": 0.1, "max_grad_norm": 1.0, "context_length": CONTEXT,
            "loss": {"type": "kl"}, "num_decoding_heads": 3, "architecture": "eagle3_original",
        }  # fmt: skip
        body = {"model": MODEL, "training_file": ids["train"], "seed": 101, "suffix": "cnf",
                "method": {"type": "spec-draft", "spec_draft": {"hyperparameters": hyper}}}  # fmt: skip
        r = http.post("fine_tuning/jobs", json=body)
        print(r.status_code, r.text[:3000])
        r.raise_for_status()
        job_file.write_text(json.dumps({"job": r.json(), "files": ids, "request": body}, indent=2))


def evaluate(cfg) -> None:
    """A second job that starts from the trained drafter and reads the held-out tickets at a learning rate of almost zero.

    Validation files are not supported for draft models, so its training metrics would stand in for a validation score.
    On 26 December 2026 the API refused this: it drops the job and checkpoint IDs that its own backend asks for.
    """
    done, last = (
        json.loads((OUT / "job.json").read_text()),
        json.loads((OUT / "status.json").read_text())["checkpoints"]["data"][-1],
    )
    if (OUT / "evaluation.json").exists():
        raise SystemExit("the evaluation job was already created; see `status --job evaluation`")
    body = json.loads(json.dumps(done["request"]))
    body["training_file"] = done["files"]["validation"]
    body["method"]["spec_draft"]["hyperparameters"] |= {"learning_rate": 1e-9, "n_epochs": 1, "warmup_ratio": 0.0}
    body |= {
        "suffix": "cnf-heldout",
        "from_checkpoint": {"type": "ft-v1", "job_id": done["job"]["id"], "checkpoint_id": last["id"]},
    }
    with api(cfg) as http:
        r = http.post("fine_tuning/jobs", json=body)
        print(r.status_code, r.text[:3000])
        r.raise_for_status()
        (OUT / "evaluation.json").write_text(json.dumps({"job": r.json(), "request": body}, indent=2))


def status(cfg, name: str) -> None:
    job = json.loads((OUT / f"{name}.json").read_text())["job"]["id"]
    with api(cfg) as http:
        out = {
            "job": http.get(f"fine_tuning/jobs/{job}").json(),
            "events": http.get(f"fine_tuning/jobs/{job}/events", params={"limit": 100}).json(),
            "checkpoints": http.get(f"fine_tuning/jobs/{job}/checkpoints").json(),
        }
    (OUT / ("status.json" if name == "job" else f"{name}_status.json")).write_text(json.dumps(out, indent=2))
    j = out["job"]
    print(j["status"], "trained tokens:", j.get("trained_tokens"), "error:", j.get("error"))
    for e in reversed(out["events"].get("data", [])):
        print(e.get("type"), e["message"][:300], json.dumps(e.get("data"))[:600])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("action", choices=["collect", "dataset", "train", "evaluate", "status"])
    p.add_argument("--passes", type=int, default=2, help="attempts per training ticket")
    p.add_argument("--max-usd", type=float, default=12, help="limit for collect")
    p.add_argument("--max-tokens", type=int, default=6_000_000, help="limit per token file")
    p.add_argument("--epochs", type=int, default=1)
    p.add_argument("--tickets")
    p.add_argument("--job", choices=["job", "evaluation"], default="job")
    a, cfg = p.parse_args(), load_config()
    if a.action == "collect":
        asyncio.run(collect(cfg, a.passes, a.max_usd, a.tickets))
    elif a.action == "dataset":
        dataset(cfg, a.max_tokens)
    elif a.action == "train":
        train(cfg, a.epochs)
    elif a.action == "evaluate":
        evaluate(cfg)
    else:
        status(cfg, a.job)
