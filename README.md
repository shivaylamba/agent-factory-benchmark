# Cache-Native Factory

A benchmark of ways to point coding agents at a large repository, and what each one costs per change that is really merged and really works. All models run on [Nebius Token Factory](https://docs.tokenfactory.nebius.com).

| ID | Architecture | Agents | Prompt layout |
| --- | --- | --- | --- |
| A1 | Single agent | One Builder, one ticket after another | Instructions and ticket first, files read with tools |
| A2 | Naive factory | A Boss that plans, N parallel Builders | Same content as A3, but a per-call header comes first and files are ordered per ticket |
| A3 | Cache-native factory | A Boss and N Builders | Static instructions and repository snapshot first, everything that varies last |
| A4 | Cache-native factory with lessons | As A3 | As A3, with shared lessons added at the end of the prompt |
| A5* | Factory with a large-context Boss | A Boss that plans and reviews every change, N Builders | The Boss gets about 880K tokens of repository. Builders get a short map it writes |
| A6* | Parallel agents, no Boss | N Builders | As A1 |

\* Added after the main results were known.

The headline metric is **cost per merged verified change (CPMC)**: all model spend of a run, failures included, divided by the tickets that were merged and still pass their held-out tests on the final `main`.

<!-- results:start -->
## Results

**Prompt caching makes a factory affordable, but the Boss was not worth its cost here.** Four parallel agents without one cost the same per fix as a single agent and finished in a little over half the time.

30 real SQLAlchemy bugs per run, three runs per setup, list prices. One ticket turned out to be faulty and is left out, so 29 count per run.

| | CPMC | Without the cache discount | Verified, of 87 | Input from cache | Minutes per run |
| --- | --- | --- | --- | --- | --- |
| A1 single agent | $0.053 | $0.421 | 82 | 95.8% | 195 |
| **A6 four agents, no Boss\*** | **$0.054** | **$0.445** | **82** | **94.7%** | **109** |
| A3 factory, 10K prefix\* | $0.079 | $0.634 | 80 | 97.6% | 83 |
| A4 factory with lessons, 100K prefix | $0.122 | $1.662 | 82 | 98.6% | 95 |
| A3 factory, 100K prefix | $0.152 | $1.735 | 80 | 97.8% | 97 |
| A5 factory, large-context Boss\* | $0.710 | $2.171 | 81 | 88.6% | 181 |
| A2 naive factory, 100K prefix | $1.594 | $1.594 | 82 | 0% | 108 |

\* Added after seeing the main results, so not part of the planned comparison. No merged change in any run turned out to be broken.

- **Prompt order decides what a factory costs.** A2 and A3 send the same content. Putting the unchanging part first made A3 about 10 times cheaper. A2 is a worst case: its header changes on every call.
- **Parallel work costs nothing extra. The Boss and the shared text do.** A6 was 80 to 99 minutes faster than A1 in every round, at the same cost per fix on average.
- **The factory did not need a large prefix.** A 10K prefix cost 48% less per fix than a 100K one, verified as many tickets, and was cheaper in all three rounds. One run with 300K cost $0.404 per fix, against $0.187 and $0.076 for 100K and 10K on the same ticket order, and verified the same 27 of 29.
- **A Boss with 880K tokens did not improve the results.** Its Builders solved as many tickets at the first attempt as those in A6. Its reviews were 83% to 92% of each run's cost, and 29 of 110 gave no usable verdict.
- **Lessons (A4) are a hint, not a result.** A4 was 16% and 23% cheaper than A3 in the two rounds with an even start.
- **About four Builders is the limit here.** One, two, four and eight Builders in A3 took 207, 120, 97 and 88 minutes. After that, tickets mostly wait for the gate, which runs one check at a time.
- **Pick a Builder by its cached price.** GLM-5.3 Flash is cheaper than DeepSeek V4.1 Flash for uncached input and for output, but its cached input costs five times as much. It came to $0.325 per fix. Kimi K3.1 Pro as the Boss showed no advantage over GLM-5.4. Each of these ran once.

![Cost and time with and without a Boss](reports/replay/charts/8_followup_architectures.png)

![Cost per merged verified change for the four planned architectures](reports/replay/charts/1_cpmc_by_architecture.png)

The [full report](reports/replay/report.md) has the intervals, the prefix sizes, the cache study, the results with every ticket included, and a list of all 27 runs. The [article](docs/architecture-article.md) explains what we learned. The [video](docs/video.mp4) shows the main results in under three minutes, without sound.
<!-- results:end -->

See also the [recipe](docs/recipe.md), a [one-page case study](docs/case-study.md) and the [article](docs/architecture-article.md).

## Look at the results without a key

```bash
make replay
```

This rebuilds every table and chart from the recorded event logs in `replay/`. It makes no network call. Output goes to `reports/replay/`, starting with `report.md`. The raw cost data is there too: `calls.csv` has one row per model call, with its tokens, cached tokens, price, cost and latency, and `tickets.csv` has one row per ticket and run.

## Run it yourself

You need Linux, Docker, [uv](https://docs.astral.sh/uv/), ripgrep, 4 CPU cores, 16 GB of memory, and a Token Factory API key.

```bash
cp .env.example .env
```

Put your key in `.env`, then clone the target, build its test image and prove that its test suite passes:

```bash
make setup
```

Fix two tickets with A3 to check that everything works. Ours cost $0.28 and took 12 minutes:

```bash
make smoke
```

See what the full matrix would cost without calling any model:

```bash
uv run cnf matrix --dry-run
```

Run it. It can be interrupted: the same command skips the runs that have finished.

```bash
uv run cnf matrix --record
```

`cnf --help` lists the other commands. `uv run pytest -q -n 4` runs the offline tests; the Docker tests are skipped if Docker is missing.

## How it works

- **Target.** SQLAlchemy at a pinned commit, 226,688 lines of source (181,135 without blank lines). `bench/repos.lock` has the commit, counts and the reason it was chosen.
- **Tickets.** 34 real upstream fixes made after that commit. Each was rewritten as a neutral bug report. Its upstream tests are held out in `bench/hidden/`. For every ticket, the held-out tests fail without the reference fix and pass with it, three times in a row. The set is frozen by hash, and every run checks the hash. Four of them (SA-001, SA-007, SA-018 and SA-032) were used in the pilot that led to the prompt changes, so the benchmark runs on the other 30.
- **Builders** work in their own git worktree with six tools: list, read, search, patch, run visible tests, submit. They have no shell. The clone they see has no commits after the base.
- **The gate** is plain code. In order: application code only, merges with the latest `main`, the full existing test suite passes, the held-out tests of this ticket and of every ticket already merged pass. A rejection sends back symptoms only, never test code. Three rejections hand the ticket back. A conflict restarts the ticket without a strike.
- **Tests run in Docker** with no network, a read-only repository, resource limits and no environment variables from the host.
- **Every model call** is logged to `events.jsonl` with its tokens, cached tokens, price, latency and prefix hash. Budgets per ticket, per run and in total reserve the worst case before each call.

### The prompt prefix

Builders and Boss each get about 100,000 tokens of repository snapshot: the most frequently changed files in full, outlines of the rest, then the file tree. "Frequently changed" is measured on history before the base commit only. A3 sends these bytes unchanged at the start of every call. A2 sends the same text blocks, but starts with a header (run, ticket, attempt, time) and puts files related to the ticket first. A test asserts that both contain the same blocks.

## Decisions that affect the numbers

These differ from the original plan, or are choices it left open.

- **Prefix size.** 100K tokens for Boss and Builders, not 300K to 500K. At 300K, A2 alone would cost about $90 per run. The cache study covers 50K, 150K and 300K.
- **Budgets.** $6 per ticket and $90 per run for every architecture. The planned $2 and $15 would have stopped A2 early and distorted its CPMC. The runs added last had lower limits ($35 for A5, $5 for A6, $15 for the 300K run), and none reached them. Reaching the ticket budget hands back that ticket only. No ticket in the 27 recorded runs reached it.
- **One shared base.** Tickets start from one base commit instead of each fix's own parent, so the reference fix was validated there. Fixes that break an existing test there were left out, because the gate could never accept them.
- **Dropped tickets.** 9 of 43 valid candidates were removed by hand, mostly because their tests check private names that a fair ticket cannot mention.
- **Wording.** Where held-out tests check an exact message or rendering, the ticket states it.
- **A1** starts a fresh conversation for each ticket and sees the titles of the whole backlog. It has no per-call timestamp, so its prompts can be cached too.
- **A2 gets no warm-up call,** because its prefix never repeats.
- **Tests at the Builder.** `run_tests` needs a selector. The full suite runs at the gate.
- **Prompts were adjusted once, after the pilot and before any benchmark run.** The Boss is told to plan and not to solve the ticket. Every architecture is told its limit of 40 turns, gets a reminder at 15 and 5 turns left, and is told that new scripts and tests cannot be run.
- **The run order changed after repeat 1.** Repeat 1 ran A1, A2, A3, A4. A3 and A4 share a prefix, so A4 started on a cache A3 had just warmed: its Boss calls had no cold misses, while A3's had seven, costing about $0.96. From repeat 2 the order is A1, A3, A2, A4, so neither directly follows a run with the same prefix. This evens out the start rather than making it cold. When a later run began with the same 100K prefix, 5 minutes to 3 hours after its last use, the Boss model (GLM-5.4) still had it cached 8 times out of 9, and the Builder model (DeepSeek) once out of 9. Repeat 1 is kept as recorded; its A3 to A4 cost gap should not be read as an effect of the lessons. The warm-up calls in each ledger show how every run started.
- **One experiment was added after seeing results.** With 11 of 12 main runs done, the single agent was cheaper per fix than the factory without having a repository prefix. A3 is therefore also run with a 10K prefix instead of 100K, for Boss and Builders (`bench/config.small-prefix.yaml`, tag `smallprefix`). It is reported apart from the main comparison and was not planned in advance. These runs followed each other directly, so the second started with both caches warm. With so small a prefix that is worth a few cents at most.
- **Two architectures and a larger prefix were added after the main results too** (`scripts/run_followup.sh`). A5 gives the Boss as much of the repository as fits: 143 of 217 library files in full, without docstrings and comments, and outlines of the rest. It plans the whole backlog in one call, writes a map that replaces the snapshot in the Builders' prompts, and reviews every non-empty change before the gate, with at most one request for changes per attempt. A6 is A1's prompt with four Builders. A3 also ran once with a 300K prefix (`bench/config.300k-prefix.yaml`).
- **A review without a verdict counts as approved,** because the gate decides anyway. The report counts these separately.
- **Runs can be continued** with `cnf run --resume`. It keeps merged tickets, restarts the current attempt of open ones, still counts what was spent, and leaves the pause out of all times. Three runs were continued. The second A5 run and the 300K run stopped for about a minute each when the model service was overloaded. The first A5 run stopped for 27 minutes when its machine restarted. After its 15th review the output limit for reviews went from 32,000 to 48,000 tokens, and the parser began to accept a verdict anywhere in the reply. That run also started with the Boss prefix already cached by earlier tests, which saved about $1.
- **`prompt_cache_key` is off.** It [showed no benefit](docs/cache-key-check.md) in a small test.
- **SA-025 is a faulty ticket and does not count in the headline results.** The ticket gives the exact error message with one space after "in the same query."; its held-out tests expect two. All 27 runs failed it. After the main matrix we reran those tests on its 12 rejected fixes with only that space added, and they passed every time, so the agents were right and the ticket was wrong. It stays in the backlog, because changing it midway would make later runs differ from earlier ones, and results are given both with it (30 tickets) and without it (29). No other ticket has this mismatch.
- **Gate time is shared.** Checks run one at a time and take about two minutes each on 4 cores, so wall-clock results depend on the test machine. Time spent waiting for the gate and time spent checking are recorded separately.
- **Token estimates** use a measured characters-per-token ratio. Costs always use the token counts the API returned.

## Limitations

- One repository, one language, and one Builder model in the main comparison. The results compare architectures under these conditions, not models.
- With three runs per architecture the intervals are rough. They are not significance tests. The Builder counts 1, 2 and 8, the 300K prefix, the alternate Boss and the alternate Builder ran once each.
- The upstream fixes are public. They are from late 2026, but it cannot be ruled out that a model saw some of them in training. This would affect all architectures alike.
- Tickets lean towards small and medium fixes: at most four files and 250 changed lines. They do not depend on each other. A Boss may be worth more where work has to be split up; this was not tested.
- The follow-up runs were made on other days than the main matrix. The Builder model then answered at 18 to 91 output tokens per second in the A5, A6 and 300K runs and at 113 to 235 in the 10K runs, against 57 to 163 in the main matrix, so compare their minutes with care. The report lists the speed of each run.
- A2 is a worst case. A naive factory whose header changes once per ticket, not once per call, would reuse its own conversation and cost less.
- Three benchmark tickets were used in test calls before the benchmark, while prompts could still change: SA-002 was worked on in a smoke test, and the Boss wrote plans for SA-024 and SA-031. The tickets themselves were not changed. SA-031 is hard: 3 of 27 runs solved it.
- Tests for databases other than SQLite check generated SQL, not behaviour on a server.
- Caching on Token Factory is best effort and has no guarantee. Hit rates depend on load at the time.
- Held-out tests can reject a correct fix that differs from upstream in a way the ticket did not make clear.

## Credits

The gate rules, worktree-per-ticket design and shared-lessons idea come from Studio1HQ's *Building a Software Factory* tutorial. The target is [SQLAlchemy](https://www.sqlalchemy.org), used under its MIT license; the patches in `bench/hidden/` are excerpts of its test suite.
