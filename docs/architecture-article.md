# Do coding agents need a Boss?

A popular design for AI coding is the software factory. One strong model, the Boss, plans the work. Several cheaper models, the Builders, write code in parallel. A gate tests every change and decides what merges.

We built one to answer a narrow question: does prompt caching make such a factory affordable on a large codebase? It does. But the most useful result came later, when we removed the Boss. Four agents working in parallel without one cost the same per fix as a single agent, fixed as many bugs, and finished in a little over half the time.

![Cost and time with and without a Boss](../reports/replay/charts/8_followup_architectures.png)

## The idea we tested

Every agent in a factory needs to know the repository, so every call carries much of the same text. Token Factory caches prompt prefixes: if a request starts like a recent one, the repeated part is billed at a lower price. For DeepSeek V4.1 Flash, our Builder, that is $0.006 instead of $0.30 per million tokens.

That suggested a design. Put a large, unchanging copy of the repository at the start of every prompt. Pay for it once, then reuse it. With a context window of a million tokens, the Boss could read most of the codebase, plan every ticket, hand the Builders a short map, and review their changes.

We tested each part of that idea separately.

## The test

- **Work:** 30 real SQLAlchemy bugs, fixed upstream after our base commit and rewritten as plain bug reports. One report turned out to be wrong, so 29 count.
- **Models:** DeepSeek V4.1 Flash writes the code. GLM-5.4 is the Boss.
- **Gate:** plain code, not a model. A change must pass SQLAlchemy's full test suite and hidden tests that no agent ever sees. After three rejections, a ticket is given up.
- **Measure:** all model spending in a run, failures included, divided by the fixes that merged and still passed at the end.

Every setup below ran three times.

| Setup | Cost per verified fix | Fixed, of 87 | Minutes per run |
| --- | --- | --- | --- |
| One agent | $0.053 | 82 | 195 |
| **Four agents, no Boss** | **$0.054** | **82** | **109** |
| Factory, 10K tokens of repository | $0.079 | 80 | 83 |
| Factory, 100K tokens, with shared lessons | $0.122 | 82 | 95 |
| Factory, 100K tokens | $0.152 | 80 | 97 |
| Factory, Boss with 880K tokens and reviews | $0.710 | 81 | 181 |
| Factory, 100K tokens, naive prompt order | $1.594 | 82 | 108 |

Quality barely moved. Every setup fixed between 92% and 94% of the bugs, and no merged fix turned out to be broken. The choice of architecture changed the bill and the waiting time.

## Finding 1: prompt order decides what a factory costs

The naive and the cache-ordered factory send the same blocks of text. The naive one starts each prompt with a line that changes on every call: run, ticket, attempt and time. Nothing after that line can be reused. The cache-ordered one puts the repository first and everything that varies last.

That one difference took the cost per fix from $1.59 to $0.15. In the cache-ordered runs, 98% of input tokens came from the cache.

This is the easiest mistake to make and the easiest to fix. It also fails silently: the agents behave the same, and only the bill shows it. Log the cached token count of every call.

The naive factory is a worst case. If its header changed once per ticket instead of once per call, each conversation could at least reuse itself.

## Finding 2: stable matters, large does not

We expected agents to need a big shared view of the code. They didn't. Cutting the repository part from 100,000 tokens to 10,000 roughly halved the cost and left the number of fixes unchanged, at 80 of 87.

We also went the other way, once, with 300,000 tokens. It fixed 27 of 29 bugs, exactly as many as the 10K and 100K factories did on the same ticket order. More of them passed at the first attempt, 26 against 24 and 23, but one run is too little to call that an effect. Each fix cost $0.40, against $0.19 with 100K and $0.08 with 10K. The cache still supplied 97% of the input. But 11 of the 31 Boss calls missed it completely, and each miss meant paying full price for about 260,000 tokens. The run also took 235 minutes instead of 104. We can't say how much of that came from the larger prefix, because the model service was overloaded at the time.

A cached token is cheap, but it isn't free, and you pay for it again on every call. A Builder makes dozens of calls per ticket. Given search and read tools, it finds the few files it needs by itself.

## Finding 3: a Boss that has read almost everything didn't help

Next we built the full version of the idea. The Boss got 878,000 tokens: 143 of the library's 217 files in full, without docstrings and comments, and outlines of the rest. Even a million-token window can't hold all of SQLAlchemy. In one call it planned the whole backlog and wrote a repository map of about 10,000 characters. The map replaced the repository text in the Builders' prompts. Then the Boss reviewed every change before the gate.

The planning worked and was cheap, between $0.31 and $1.39 per run. But it didn't make the Builders better. They solved 85% of tickets on the first attempt, exactly as many as Builders with no Boss at all.

The reviews were the expensive part: 83% to 92% of each run's cost. Three things went wrong.

1. **Many reviews were unusable.** In 29 of 110, the Boss never gave a verdict. It repeated one phrase until it hit the output limit, or wrote more work orders instead of a review. We raised the limit and made the parser more forgiving during the first run. That wasn't enough, because the replies themselves had fallen apart. We suspect the size of the prompt, but didn't test the same reviews with a smaller one.
2. **Readable reviews rarely changed anything.** Leaving out the faulty ticket, the Boss approved 70 changes, and the gate then rejected 8 of them. It asked for changes 7 times, and 6 of those tickets then passed. Some catches were good, such as debugging code left in by a Builder. But the gate runs anyway, costs no tokens, and its feedback already sends Builders back to fix things.
3. **The cache is not a guarantee.** With about 880,000 tokens, a Boss call that misses the cache costs about $1 more. Two runs missed on 10 or 11 of their Boss calls and cost $0.77 and $0.88 per fix. The third missed on none and cost $0.48. Even that lucky run was about nine times as expensive as a single agent.

## Finding 4: without a Boss, parallel work costs nothing extra

The last setup is the simplest. Four copies of the single agent work in parallel, each on its own ticket in its own Git worktree, behind the same gate. There is no Boss and no shared repository text.

It cost $0.054 per fix against $0.053 for one agent working alone, and it took 109 minutes instead of 195. It was faster in all three rounds, by 80 to 99 minutes. In one of those rounds the model answered at less than a third of the speed the single agent had.

So the price of our factories was never the price of parallel work. It was the price of the Boss and of the shared text. The factory with a 10K prefix was still the fastest, at 83 minutes, but cost about 45% more per fix. Don't read much into that gap in time: the two were measured on different days, and the Builder model answered faster during the 10K runs.

## Why the simple setups are so cheap

An agent's conversation is already an ideal cache prefix. It only grows, so each call repeats everything before it. The single agent got 96% of its input from the cache without any special layout. The four parallel agents got 95%.

They also send much less text. An agent without a repository prefix used about 1.2 to 1.3 million input tokens per ticket. The factory with 100K tokens used 4.8 million.

Caching made the big shared prompt 90% cheaper. Not sending it was cheaper still.

## A side experiment: training a draft model

Token Factory can train a custom draft model for speculative decoding, which guesses the next tokens so the main model can answer faster. We trained one for Qwen3-30B on 52 of our Builder conversations. It took 9.4 minutes and cost $28.92, plus $4.30 to collect the conversations.

On the training text, the rate at which its first guessed token was accepted rose from 25% after the first pass to 60% after the second. That isn't evidence of a speedup: we couldn't measure it on held-out text, and we didn't deploy it or time it.

## What we would build

1. **Start with one agent, a good gate and hidden tests.** In our runs the gate kept every broken change out. A second model reviewing changes added little.
2. **When you want it faster, add more agents, not a Boss.** Give each its own worktree. Stop when changes start queueing for the gate. For us that was at about four.
3. **Keep whatever is at the top of the prompt short and unchanging.** Put tickets, times and IDs last, and only ever add to a conversation.
4. **Add a planner or reviewer only if you can measure what it adds.** Give it a small prompt. If a test can make the decision, let the test make it.
5. **Compare models by their cached input price.** Agents read far more than they write, and most of it is cached.

## How far this goes

- **These tickets suit parallel work.** They are separate, mostly small fixes. A Boss may earn its cost when work has to be split up, when tickets depend on each other, or when there are no tests to decide. We didn't test that.
- **The later experiments came after we had seen the first results.** That covers the 10K and 300K prefixes, the large-context Boss and the runs without a Boss. They weren't part of the original plan.
- **Three runs per setup is few.** Differences in the number of fixes are too small to rank the setups. The large cost gaps held in every round.
- **Speed varied from day to day.** The Builder model produced 57 to 163 tokens per second in the main runs, 113 to 235 in the 10K runs, and 18 to 91 in the last seven: the large-context Boss, no Boss, and 300K. That affects minutes far more than costs. The report lists the speed of the runs we compare here.
- **Three runs were interrupted and continued.** Two stopped for about a minute because the model service was overloaded. The first run with the large-context Boss stopped for 27 minutes when its machine restarted. That time isn't counted. Its first 15 reviews used an earlier output limit and parser, and it started with the repository already cached, which saved it about $1.
- **One codebase and one coding model.** The original fixes are also public, so a model may have seen some of them in training. That would affect all setups alike.

Everything is recorded. `make replay` rebuilds every table and chart from the logs without an API key, and the [full report](../reports/replay/report.md) lists all the runs. The [recipe](recipe.md) shows how to build the prompt.
