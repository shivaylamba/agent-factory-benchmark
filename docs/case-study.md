# Case study: what a coding-agent factory costs on a large repository

**In short: putting the unchanging part of the prompt first made a multi-agent coding factory about 10 times cheaper. Removing the planning model and the shared repository text cut the cost by almost two thirds more. What was left, four agents working in parallel, cost the same per fix as one agent and finished in a little over half the time.**

## The test

Four setups fixed the same 30 real bugs in SQLAlchemy (about 227,000 lines of Python), three times each. A fix counted only if it merged, passed the project's full existing test suite, and passed tests the agents never saw. The models ran on Nebius Token Factory: DeepSeek V4.1 Flash wrote the code, and GLM-5.4 planned the work in the three factory setups.

## Results

| | Single agent | Factory, naive prompts | Factory, cache-ordered prompts | Same, with shared lessons |
| --- | --- | --- | --- | --- |
| Coding agents at once | 1 | 4 | 4 | 4 |
| **Cost per verified fix** | **$0.053** | **$1.59** | **$0.15** | **$0.12** |
| Verified fixes, three runs together | 82 of 87 | 82 of 87 | 80 of 87 | 82 of 87 |
| Input tokens served from cache | 96% | 0% | 98% | 99% |
| Time to finish the backlog | 195 min | 108 min | 97 min | 95 min |
| Merged fixes that turned out broken | 0 | 0 | 0 | 0 |

Mean of three runs, at list prices, with failed tickets included in the cost. One of the 30 tickets was faulty and is left out, which gives 29 tickets per run. With it, costs per fix are $0.058, $1.75, $0.17 and $0.14, and the order is the same.

After seeing these results, we ran three more setups, also three times each:

| | Four agents, no planner | Factory, small shared text | Factory, planner with 880K tokens that also reviews |
| --- | --- | --- | --- |
| **Cost per verified fix** | **$0.054** | **$0.079** | **$0.71** |
| Verified fixes, three runs together | 82 of 87 | 80 of 87 | 81 of 87 |
| Time to finish the backlog | 109 min | 83 min | 181 min |

## What we learned

- **Prompt order decides the bill.** The naive and cache-ordered factories send the same repository text. The naive one starts each call with a line that changes, so nothing after it can be reused. The cache-ordered one puts that text first and everything that varies last. Without the cache discount it would have cost $1.73 per fix.
- **Stable matters more than large.** We expected agents to need a big shared view of the code. We cut it from 100,000 tokens to 10,000. Cost per fix fell from $0.152 to $0.079, the number of verified fixes stayed the same, and runs took 83 minutes instead of 97. One run with 300,000 tokens cost about twice as much per fix as the 100,000-token run on the same tickets, for the same number of fixes.
- **Parallel work is not what costs extra.** Four agents without a planner cost the same per fix as one, and were faster in all three rounds. Agents that read only the files they need send about a quarter of the tokens, and their growing conversations are cached too.
- **A planner that had read most of the codebase did not pay off.** Its agents solved no more tickets at the first attempt. Its reviews made up 83% to 92% of the cost, and 29 of 110 gave no usable verdict.
- **Quality was about the same.** Every setup verified 92% to 94% of the tickets. The differences are too small to rank them.
- **Shared lessons may help a little.** In the two rounds with an even start, they came with a 16% to 23% lower cost per fix. That is a hint, not proof.

## Limits

One codebase, separate and mostly small or medium fixes, one coding model and three runs per setup. A planner may be worth more on work that has to be split up. The added setups ran on other days, when the coding model was sometimes faster and sometimes much slower, so compare their times with care. The naive factory is a worst case: its changing line is new on every call, so it gets no reuse even within a ticket. Tests run one at a time on a 4-core machine, which limits how fast a factory can go. Caching on Token Factory is best effort, not guaranteed.

## If you build one

1. Start with a single agent and a strict test gate. When you want results sooner, run more agents in parallel before you add a planner.
2. Put whatever is the same on every call first, and keep that part small.
3. Use about as many coding agents as your tests can keep up with. For us that was four: going from four to eight saved about 10 minutes, because fixes were waiting to be tested.
4. Choose the coding model by its cached input price. One with lower prices for new input and output cost twice as much per fix, because its cached input cost five times as much.

Points 3 and 4 rest on one run for each alternative.
