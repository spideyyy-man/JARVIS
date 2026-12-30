# JARVIS performance report
2026-12-02
- Existing evaluation: median 37 ms, p95 18,472.2 ms across mixed deterministic and live cases; not a fresh benchmark.
- Hardware observed: 8 logical processors, about 15.7 GiB RAM, Intel Iris Xe graphics.
- Project drive had about 3.87 GB free at initial audit.
- Dependency checks perform small in-memory list operations; performance impact not independently measured.
- Prioritize local-model latency and disk headroom before larger models.

- Phase 3 adds one bounded SQLite trace update per completed model tool batch; runtime overhead has not been independently benchmarked.

- Phase 4 adds one pre-dispatch SQLite trace checkpoint per tool batch. No independent live latency benchmark performed.


## Phase 5 measured performance
- Actual local configuration: jarvis-model, Qwen3 embedding 0.6B, auto agent mode, reasoning effort none, 1024 response tokens.
- Fresh isolated live evaluation: 11/11 passed; arithmetic 16.313 s (first token 10.928 s), JSON 3.621 s, grounding 1.277 s. Mixed-case p50 28.44 ms and p95 16,312.81 ms. Previous report preserved; observed arithmetic variation is not causal proof of optimization.
- Three warmed synthetic embedding trials: two separate calls median 1522.21 ms; one call with per-turn reuse median 819.76 ms (46.1% reduction for the embedding operation, not end-to-end latency). Reports saved as phase5-live-20261202.json and phase5-embedding-reuse-20261202.json in the existing evaluations directory.
- No larger models or dependency installations. Full real-world task latency and resource benchmark remain outstanding.
