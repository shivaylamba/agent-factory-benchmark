# Does `prompt_cache_key` help?

Nebius describes `prompt_cache_key` as a hint that helps route a request to the server that holds the cache. We compared repeat calls with the same prompt of about 700,000 to 880,000 tokens to GLM-5.4, with gaps from no wait to 20 minutes.

| | Served from cache |
| --- | --- |
| Without the key | 8 of 11 |
| With the key | 6 of 8 |

There is no sign of a benefit in this small sample, so the benchmark runs without it. A miss at this size costs about $1.23, a hit $0.23.
