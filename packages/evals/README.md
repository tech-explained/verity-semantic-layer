# Eval harness (spec §11)

50-case golden set: 35 answer / 10 refuse / 5 clarify. `run_eval.py` checks planner classification, metric+dimension match, AND execution (scalar values vs direct SQL; grouped additive sums vs totals). It writes `last_run.json`, compares classification accuracy against `baseline.json`, and fails on a >2pt drop. CI runs it on every push (`.github/workflows/ci.yml`).
