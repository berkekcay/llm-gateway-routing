| Route | Model | Calls | Mean latency | p90 latency | Mean cost / request | Total cost | Quality | Fallbacks |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| easy -> EASY_MODEL | gemini/gemini-3.5-flash-lite | 10 | 0.55 s | 0.60 s | $0.000009 | $0.000091 | 10/10 | 0 |
| hard -> HARD_MODEL | gemini/gemini-3.5-flash | 10 | 6.09 s | 6.55 s | $0.010224 | $0.102242 | 10/10 | 0 |
| baseline: easy -> HARD | gemini/gemini-3.5-flash, gemini/gemini-3.6-flash | 3 | 1.57 s | 1.77 s | $0.001088 | $0.003264 | 3/3 | 1 |
