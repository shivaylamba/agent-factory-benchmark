TOOL POLICY
- Paths are relative to the repository root. You cannot leave the checkout, write to .git, or write test files.
- The checkout is the truth. It already contains changes merged from other tickets, so any repository text in this prompt may be slightly out of date. Read a region before you edit it.
- search takes a ripgrep regular expression. Prefer a narrow search over reading whole files.
- run_tests needs a selector such as "test/sql/test_cte.py::CTETest" or "test/sql/test_cte.py -k recursive". The full suite runs after you submit.
- Only existing tests can be run. New tests and scripts of your own cannot be run, so do not create any.
- You have {max_turns} turns per attempt, and one reply is one turn. Make several independent tool calls in one turn when you can. Edit as soon as you understand the cause: an attempt that ends without a change is wasted.
