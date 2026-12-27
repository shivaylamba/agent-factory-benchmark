# Recipe: build a coding-agent factory that uses the prompt cache

A software factory has one model plan the work and several agents write code in parallel. Each agent needs to know the repository, so each call carries a lot of the same text. This recipe shows how to order that prompt so [Nebius Token Factory](https://docs.tokenfactory.nebius.com) can serve most of it from cache, and what that saved on 30 real bugs in SQLAlchemy.

**Before you build one:** try parallel agents without a Boss. In our test, four of them cost $0.054 per verified fix, the same as a single agent ($0.053), and took 109 minutes instead of 195. Our best factory with a Boss took 83 minutes and cost $0.079. The caching rules below apply to all of them.

## The idea in 30 lines

Token Factory caches prompt prefixes automatically. If a request starts with the same bytes as a recent one to the same model, those tokens are billed at the cached price. For DeepSeek V4.1 Flash that is $0.006 per million tokens instead of $0.30.

One changed character near the top makes everything after it new. This script shows the difference. Save it in the repository root as `demo.py`, and put your API key in `.env` (copy `.env.example`). It costs about one cent.

```python
import os, time
from pathlib import Path

import httpx

API = "https://api.tokenfactory.nebius.com/v1/chat/completions"
MODEL = "deepseek-ai/DeepSeek-V4.1-Flash-1017"
KEY = {"Authorization": f"Bearer {os.environ['NEBIUS_API_KEY']}"}

RULES = "You fix bugs in this repository. Answer in one sentence.\n\n"
SNAPSHOT = "".join(p.read_text() for p in sorted(Path("cnf/agents").glob("*.py")))  # stands in for your repository snapshot


def ask(system: str, task: str) -> None:
    body = {
        "model": MODEL,
        "max_tokens": 50,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": task}],
    }
    r = httpx.post(API, headers=KEY, json=body, timeout=120)
    r.raise_for_status()
    usage = r.json()["usage"]
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
    print(f"{cached:>6} of {usage['prompt_tokens']} prompt tokens cached")


for n in range(3):  # cache-native: the same bytes first, the ticket last
    ask(RULES + SNAPSHOT, f"Ticket {n}: summarise the gate.")
for n in range(3):  # naive: one changing line at the top
    ask(f"ticket={n} time={time.time()}\n" + RULES + SNAPSHOT, "Summarise the gate.")
```

```bash
uv run --env-file .env python demo.py
```

Our output:

```text
     0 of 7495 prompt tokens cached
  7424 of 7495 prompt tokens cached
  7424 of 7495 prompt tokens cached
     0 of 7506 prompt tokens cached
     0 of 7506 prompt tokens cached
     0 of 7505 prompt tokens cached
```

## The design

1. **A Boss** (GLM-5.4) reads the repository snapshot and writes a short work order for each ticket. It never writes code.
2. **Four Builders** (DeepSeek V4.1 Flash) each take a ticket in their own git worktree. They can list, read, search, patch, run visible tests and submit.
3. **A gate**, which is plain code and not a model, decides what merges. The change must touch application code only, merge with the latest `main`, pass the full existing test suite, and pass held-out tests the Builder never sees.

Every Builder prompt has this order:

```text
instructions and tool rules      same for every call
repository snapshot              same for every call
output format rules              same for every call
------------------------------------------------------
work order and ticket            changes per ticket
conversation so far              grows, never rewritten
```

What made it work:

- **Keep the snapshot small.** We started with 100,000 tokens. With 10,000 the factory verified as many fixes at about half the cost, because Builders read the files they need anyway. With 300,000 it cost twice as much as with 100,000, again for as many fixes.
- **Freeze the snapshot.** Build it once from a fixed commit, in a fixed file order. Don't refresh it after each merge. Builders read the current files with tools.
- **Keep run IDs, timestamps and ticket IDs out of the top.** This is the easiest way to lose the cache.
- **Only add to a conversation.** Editing or trimming earlier messages makes everything after the edit new.
- **Send one call first.** If four Builders start together on a cold cache, all four can pay full price. We make one warm-up call per model, then start them.
- **Log `usage.prompt_tokens_details.cached_tokens` for every call.** Nothing fails when the cache is missed. The bill just goes up.

The layouts are in `cnf/cache/layouts.py`, the snapshot in `cnf/repo/prefix.py` and the gate in `cnf/gate/gate.py`.

## Look at our results without a key

```bash
make replay
```

This rebuilds the tables and charts from the recorded runs in `replay/`, with no network calls. Start with `reports/replay/report.md`.

## Run it yourself

You need Linux, Docker, [uv](https://docs.astral.sh/uv/), ripgrep, 4 CPU cores, 16 GB of memory and a Token Factory API key.

```bash
cp .env.example .env
```

Put your key in `.env`. Then clone SQLAlchemy, build the test image and check the test suite:

```bash
make setup
```

Fix two tickets with the cache-ordered factory:

```bash
make smoke
```

Print the estimated cost of the full comparison without calling a model:

```bash
uv run cnf matrix --dry-run
```

Our 12 runs cost $172.71 in total, and $143.16 of that was the naive factory.

To run the version with the 10K snapshot, which we would start with:

```bash
uv run cnf matrix --config bench/config.small-prefix.yaml --arch A3 --tag smallprefix
```

Our three runs cost $7.15 in total.

To run parallel agents without a Boss, which was the best value in our test:

```bash
uv run cnf run --arch A6 --seed 101 --tag followup
```

Our three runs cost $5.29 in total.

The exact models, prices, limits and prefix sizes are in `config.yaml`. The SQLAlchemy commit is in `bench/repos.lock`.

## One real ticket

SA-003 is about a wrong warning when an unpickled object is pickled again. In run `A3-s303-r3-20261225T093536`:

| Step | Input tokens | From cache | Cost |
| --- | --- | --- | --- |
| Boss writes the work order | 95,513 | 95,232 | $0.072 |
| Builder's first call | 103,966 | 103,040 | $0.001 |
| Builder's last call, turn 38 | 145,371 | 145,280 | $0.002 |

The Builder submitted once and the gate accepted it. The ticket took 7 minutes, including the gate, and cost $0.13. More than half of that was the Boss, reading a 100K snapshot at $0.26 per million cached tokens. With a 10K snapshot the Boss's share of a run fell from $1.57 to $0.63 on average.

## Results

| | A1 single agent | A2 naive factory | A3 cache-ordered, 100K snapshot | A4 with shared lessons, 100K | A3 with a 10K snapshot |
| --- | --- | --- | --- | --- | --- |
| Cost per verified fix | $0.053 | $1.594 | $0.152 | $0.122 | $0.079 |
| The same without the cache discount | $0.421 | $1.594 | $1.735 | $1.662 | $0.634 |
| Verified fixes, three runs together | 82 of 87 | 82 of 87 | 80 of 87 | 82 of 87 | 80 of 87 |
| Input tokens served from cache | 95.8% | 0% | 97.8% | 98.6% | 97.6% |
| Time to finish the backlog | 195 min | 108 min | 97 min | 95 min | 83 min |

Mean of three runs at list prices, with failed tickets included in the cost. One faulty ticket is left out; `report.md` also has the numbers with it, and the order is the same.

After seeing these results we also ran two other architectures, three times each:

| | A6 four agents, no Boss | A5 Boss with 880K tokens that reviews every change |
| --- | --- | --- |
| Cost per verified fix | $0.054 | $0.710 |
| Verified fixes, three runs together | 82 of 87 | 81 of 87 |
| Time to finish the backlog | 109 min | 181 min |

The [article](architecture-article.md) explains why the Boss didn't pay off.

- The 10K column is a follow-up we added after seeing the others. It was cheaper than the 100K version in all three rounds, by 60%, 37% and 44%.
- A2 and A3 send the same text blocks. Order, and the changing header A2 puts first, account for the difference.
- A1 is cheap because it sends about a quarter of the tokens and its own conversation is cached.
- A4 looks a little cheaper than A3, but in repeat 1 it started on a cache A3 had just warmed. The other two repeats started evenly and still favour A4. That is too few to be sure.

## What to tune

We changed one thing at a time on A3 with the 100K snapshot. Each alternative ran once, so treat small differences as chance.

| Change | Cost per verified fix | Verified | Time |
| --- | --- | --- | --- |
| 1 Builder | $0.117 | 27 of 29 | 207 min |
| 2 Builders | $0.168 | 25 of 29 | 120 min |
| **4 Builders, GLM-5.4 as Boss, DeepSeek V4.1 Flash as Builder** (mean of 3) | $0.152 | 26.7 of 29 | 97 min |
| 8 Builders | $0.162 | 26 of 29 | 88 min |
| Kimi K3.1 Pro as Boss | $0.177 | 27 of 29 | 87 min |
| GLM-5.3 Flash as Builder | $0.325 | 27 of 29 | 108 min |

- **Builders:** add them until the gate is busy. With eight, tickets waited 151 minutes in total for a gate that runs one check at a time.
- **Boss:** Kimi's run started with a cold cache. The GLM run that also did cost $0.187, so there is no clear winner on cost.
- **Builder:** about 96% of its input is cached, so the cached price counts most. GLM-5.3 Flash charges $0.03 per million cached tokens and DeepSeek $0.006.

## How long does the cache last?

We sent the same prompt again after different waits, nine times for each model and wait. The table counts how often it was still cached.

| Wait | DeepSeek V4.1 Flash | GLM-5.4 | Kimi K3.1 Pro |
| --- | --- | --- | --- |
| None | 8 of 9 | 8 of 9 | 8 of 9 |
| 30 seconds | 8 of 9 | 4 of 9 | 9 of 9 |
| 2 minutes | 6 of 9 | 6 of 9 | 9 of 9 |
| 5 minutes | 2 of 9 | 4 of 9 | 8 of 9 |
| 10 minutes | 5 of 9 | 6 of 9 | 9 of 9 |
| 20 minutes | 0 of 9 | 7 of 9 | 9 of 9 |

With a timestamp at the top it was never reused, in 54 tries. Waiting longer doesn't always lower the odds, so treat a hit as likely rather than guaranteed. Keep the Builders busy, and expect some misses after a pause.

## Limitations

- One Python codebase, mostly small and medium fixes, one Builder model in the main comparison, and three runs per setup.
- A2 is a worst case. Its header changes on every call, so it gets no reuse even within a ticket. A naive factory whose header changes once per ticket would cost less.
- The gate runs one check at a time and each takes about two minutes on 4 cores. A faster test machine would shorten the factories' times most.
- The original fixes are public, so a model may have seen some of them in training. That would affect all four setups.
- Caching is best effort and has no guarantee.

## Credits

The gate rules, one worktree per ticket and shared lessons come from Studio1HQ's *Building a Software Factory* tutorial. The target is [SQLAlchemy](https://www.sqlalchemy.org), used under its MIT license.
