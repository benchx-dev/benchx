## UC-02: Fixed branch and environment invariants

| | |
|---|---|
| **Status** | executable |
| **Owner** | MarcoGorelli |
| **Last updated** | 2026-11-30 |
| **Related** | |

### 1. Summary

A project would like to compare two functions, within the same branch, in exactly the same environment, and check that one is never (much) slower than the other one.

For example, check that `func_1` is always faster than `func_2`, or at least no less than 5% slower.

### 2. Motivation

Several projects want to ensure that certain invariants remain true over time. For example:

- [Narwhals](https://github.com/narwhals-dev/narwhals) wants to compare the following and check that the former is never much slower than the latter:
  - Run a function in pandas natively.
  - Run a function in Narwhals (backed by pandas).
- [Polars](https://github.com/pola-rs/polars/issues/13157) wants to check that some Polars operations aren't slower than equivalent operations in other libraries.

Motivation:

- For Narwhals, they want to ensure that, if a project switches from being pandas-specific to being dataframe-agnostic via Narwhals, then the overhead should be either negative or very small. Example of where this was brought up and measured: [Plotly: chart smarter, not harder](https://plotly.com/blog/chart-smarter-not-harder-universal-dataframe-support/).
- For Polars, they want to ensure that anyone switching over from pandas has a positive experience performance-wise. Example issue: [dt.truncate is 3-4x slower in polars compared to pandas](https://github.com/pola-rs/polars/issues/16531).

### 3. Actors and trigger

- **Actor:** contributor or maintainer.
- **Trigger:** manual command or per-PR CI (depending on how slow these tests are to run).
- **Frequency:** per commit if the tests aren't too slow, else per release (or when triggered manually).

### 4. Executable workflow

```python hidden
import json
import sys
from pathlib import Path

from benchx import core

sys.path.insert(0, str(REPO_ROOT / "tools"))
import uc_fixtures as fx
```

#### Measure mode runs the loop in one command and matches read mode

```python hidden
fx.new_repo(SCRATCH, "uc02-measure", {"mod.py": fx.ONE_PARAMETER})
```

```sh
$ bx compare . --profile variants --suite mod.py --adapter pyperf \
    --rounds 3 --min-rounds 3 --run-key uc02 --json \
    --processes 2 --values 2 --loops 20 --no-project
```

```python hidden
measure_doc = json.loads(LAST_STDOUT)
assert core.check(measure_doc, "comparison-document") == []
assert measure_doc["failed_invariants"] == []
assert "varying: role (the only parameter)" in LAST_STDERR and "round 3/3 role='variant'" in LAST_STDERR
assert measure_doc["sides"]["varying"] == "coordinates.workload.parameters.role"
assert (measure_doc["sides"]["baseline"], measure_doc["sides"]["contender"]) == ("'baseline'", "'variant'")
assert measure_doc["local_only"] is False
[unit] = measure_doc["units"]
assert unit["workload"] == {"name": "bench_truncate"} and unit["details"]["rounds"] == 3 and unit["effect"]["value"] > 0
```

Reading the same run back produces an identical document:

```sh
$ bx compare --run uc02 --profile variants --baseline "'baseline'" --min-rounds 3 --json
```

```python hidden
assert json.loads(LAST_STDOUT) == measure_doc
```

#### Explicit interleaved loop and read mode

```python hidden
fx.new_repo(SCRATCH, "uc02-loop", {"mod.py": fx.ONE_PARAMETER})
```

```sh
$ slot=0
$ for round in 0 1 2; do
    for case in "bench_truncate('baseline')" "bench_truncate('variant')"; do
      bx bench mod.py "$case" --run-key uc02 --round "$round" --slot "$slot" \
        --processes 2 --values 2 --loops 20 --no-project
      slot=$((slot + 1))
    done
  done
```

```sh
$ bx compare --run uc02 --profile variants --baseline "'baseline'" --min-rounds 3 --json
```

```python hidden
doc = json.loads(LAST_STDOUT)
assert core.check(doc, "comparison-document") == [] and doc["failed_invariants"] == []
assert "varying: role (the only parameter)" in LAST_STDERR
assert doc["sides"]["varying"] == "coordinates.workload.parameters.role"
assert (doc["sides"]["baseline"], doc["sides"]["contender"]) == ("'baseline'", "'variant'")
assert doc["local_only"] is False
[unit] = doc["units"]
assert unit["workload"] == {"name": "bench_truncate"} and unit["details"]["rounds"] == 3 and unit["effect"]["value"] > 0
```

#### Selecting the contender as baseline flips the effect sign

```python hidden
fx.new_repo(SCRATCH, "uc02-rev-read", {"mod.py": fx.ONE_PARAMETER})
fx.run_variant_loop()
```

```sh
$ bx compare --run uc02 --profile variants --baseline "'variant'" --min-rounds 3 --json
```

```python hidden
doc = json.loads(LAST_STDOUT)
assert doc["failed_invariants"] == []
assert (doc["sides"]["baseline"], doc["sides"]["contender"]) == ("'variant'", "'baseline'")
assert doc["units"][0]["effect"]["value"] < 0
fx.new_repo(SCRATCH, "uc02-rev-measure", {"mod.py": fx.ONE_PARAMETER})
```

```sh
$ bx compare . --profile variants --suite mod.py --adapter pyperf \
    --rounds 3 --min-rounds 3 --baseline "'variant'" --run-key uc02 --json \
    --processes 2 --values 2 --loops 20 --no-project
```

```python hidden
from benchx.store import Store

doc = json.loads(LAST_STDOUT)
assert doc["failed_invariants"] == []
assert (doc["sides"]["baseline"], doc["sides"]["contender"]) == ("'variant'", "'baseline'")
assert doc["units"][0]["effect"]["value"] < 0
slot0 = [
    d
    for d in Store(Path("store.parquet")).documents("uc02")
    if d["measurement"].get("kind", "measurand") == "measurand" and d["procedure"]["slot"] == 0
]
assert slot0 and slot0[0]["coordinates"]["workload"]["parameters"] == {"role": "'variant'"}
```

```python hidden
fx.new_repo(SCRATCH, "uc02-unquoted", {"mod.py": fx.ONE_PARAMETER})
fx.run_variant_loop(rounds=2)
```

```sh exit=2
$ bx compare --run uc02 --profile variants --baseline baseline --min-rounds 2 --json
```

```python hidden
assert not LAST_STDOUT.strip()
assert "'baseline'" in LAST_STDERR and "'variant'" in LAST_STDERR
tree = fx.new_repo(SCRATCH, "uc02-bad-base", {"mod.py": fx.ONE_PARAMETER})
```

```sh exit=2
$ bx compare . --profile variants --suite mod.py --adapter pyperf \
    --rounds 3 --min-rounds 3 --baseline variant --run-key uc02 --json \
    --processes 2 --values 2 --loops 20 --no-project
```

```python hidden
assert not LAST_STDOUT.strip()
assert "baseline 'variant' is not a value of role; use one of: 'baseline', 'variant'" in LAST_STDERR
assert [p.name for p in (tree / "results").glob("*/*")] == ["bx.log"]
```

#### Multiple workload parameters require `--vary`

```python hidden
fx.new_repo(SCRATCH, "uc02-2param", {"mod.py": fx.TWO_PARAMETERS})
fx.run_variant_loop(mode="filter", rounds=2)
```

```sh exit=2
$ bx compare --run uc02 --profile variants --baseline "'baseline'" --min-rounds 2 --json
```

```python hidden
assert "several workload parameters (role, size): give --vary NAME" in LAST_STDERR
```

```sh
$ bx compare --run uc02 --profile variants --baseline "'baseline'" --vary role --min-rounds 2 --json
```

```python hidden
doc = json.loads(LAST_STDOUT)
assert doc["failed_invariants"] == [] and "varying:" not in LAST_STDERR
assert [u["workload"] for u in doc["units"]] == [
    {"name": "bench_truncate", "parameters": {"size": "10"}},
    {"name": "bench_truncate", "parameters": {"size": "100"}},
]
assert all(u["effect"]["value"] > 0 for u in doc["units"])
```

```sh
$ bx compare --run uc02 --profile variants --baseline "'baseline'" --vary role --min-rounds 2
```

```python hidden
assert "bench_truncate [size=10]" in LAST_STDOUT and "bench_truncate [size=100]" in LAST_STDOUT
```

#### Side-by-side `--tables --all` output

```python hidden
fx.new_repo(SCRATCH, "uc02-tables", {"mod.py": fx.ONE_PARAMETER})
fx.run_variant_loop()
```

```sh
$ bx compare --run uc02 --profile variants --baseline "'baseline'" --tables --all
```

```python hidden
assert "role='baseline' (3 rounds):" in LAST_STDOUT and "role='variant' (3 rounds):" in LAST_STDOUT
assert "Before ['baseline']" in LAST_STDOUT and "After ['variant']" in LAST_STDOUT
assert "bench_truncate" in LAST_STDOUT.split("Before", 1)[1]
```

#### ASV suites qualify module names

```python hidden
fx.new_repo(SCRATCH, "uc02-asv1", {"asv.conf.json": fx.ASV_CONF, "benchmarks/__init__.py": "", "benchmarks/trunc.py": fx.ONE_PARAMETER.replace("bench_", "time_")})
fx.run_variant_loop("asv")
```

```sh
$ bx compare --run uc02 --profile variants --baseline "'baseline'" --min-rounds 3 --json
```

```python hidden
doc = json.loads(LAST_STDOUT)
assert doc["failed_invariants"] == [] and "varying: role (the only parameter)" in LAST_STDERR
[unit] = doc["units"]
assert unit["workload"] == {"name": "trunc.time_truncate"} and unit["effect"]["value"] > 0
fx.new_repo(SCRATCH, "uc02-asv2", {"asv.conf.json": fx.ASV_CONF, "benchmarks/__init__.py": "", "benchmarks/trunc.py": fx.TWO_PARAMETERS.replace("bench_", "time_")})
fx.run_variant_loop("asv", mode="filter", rounds=2)
```

```sh
$ bx compare --run uc02 --profile variants --baseline "'baseline'" --vary role --min-rounds 2 --json
```

```python hidden
doc = json.loads(LAST_STDOUT)
assert doc["failed_invariants"] == []
assert [u["workload"] for u in doc["units"]] == [
    {"name": "trunc.time_truncate", "parameters": {"size": "10"}},
    {"name": "trunc.time_truncate", "parameters": {"size": "100"}},
]
```

#### Invariant checks, `--out` directories, and dirty trees

```python hidden
fx.new_repo(SCRATCH, "uc02-bad-vary", {"mod.py": fx.ONE_PARAMETER})
fx.run_variant_loop(rounds=2)
```

```sh
$ bx compare --run uc02 --profile variants --baseline "'baseline'" --vary size --min-rounds 2 --json
```

```python hidden
doc = json.loads(LAST_STDOUT)
assert doc["units"] == [] and [f["invariant"] for f in doc["failed_invariants"]] == ["sides"]
assert "no workload parameter size" in doc["failed_invariants"][0]["detail"]
fx.new_repo(SCRATCH, "uc02-single", {"mod.py": fx.ONE_PARAMETER})
```

```sh
$ bx bench mod.py --run-key uc02 --processes 2 --values 2 --loops 20 --no-project
```

```sh
$ bx compare --run uc02 --profile variants --baseline "'baseline'" --min-rounds 3 --json
```

```python hidden
doc = json.loads(LAST_STDOUT)
assert doc["units"] == [] and [f["invariant"] for f in doc["failed_invariants"]] == ["alternating-slots"]
detail = doc["failed_invariants"][0]["detail"]
assert "--round and --slot" in detail and "bx compare TARGET --profile variants" in detail
tree = fx.new_repo(SCRATCH, "uc02-out", {"mod.py": fx.ONE_PARAMETER})
fx.run_variant_loop(out=True)
```

```sh
$ bx compare --run uc02 --profile variants --baseline "'baseline'" --min-rounds 3 --json
```

```python hidden
doc = json.loads(LAST_STDOUT)
assert (tree / "out" / "call-0").is_dir() and (tree / "out" / "call-5").is_dir()
assert doc["failed_invariants"] == [] and doc["local_only"] is False and len(doc["units"]) == 1
tree = fx.new_repo(SCRATCH, "uc02-dirty", {"mod.py": fx.ONE_PARAMETER})
(tree / "mod.py").write_text(fx.ONE_PARAMETER + "# edited\n", encoding="utf-8")
fx.run_variant_loop(rounds=2)
```

```sh
$ bx compare --run uc02 --profile variants --baseline "'baseline'" --min-rounds 2 --json
```

```python hidden
doc = json.loads(LAST_STDOUT)
assert doc["failed_invariants"] == [] and doc["local_only"] is True
assert set(doc["units"][0]["caveats"]) == {
    f"{side}: dirty-{what}-tree" for side in ("baseline", "contender") for what in ("subject", "benchmark")
}
```

### 5. Study design

The core of the use case. Every record is a measurement plus coordinates:

- **Code identity** - benchmark ID, parameters
- **Code version** - commit, patch/variant label, build configuration
- **Environment** - machine, OS, CPU, BLAS vendor and threading, tuning state
- **Execution context** - session, round, interleave position, instrument

State for each:

| Coordinate | Role | Notes |
|---|---|---|
| Code identity | varying | same benchmark ID, but the params differ |
| Code version | controlled | |
| Environment | controlled | |
| Execution context | controlled | Interleave position alternates between roles |

Code identity varies within each run (we are comparing two functions). Everything else stays constant. Variant and baseline should be interleaved across multiple rounds per session so that per-session drift affects both roles equally.

### 6. Measurements

| Measure | Instrument | Unit | Direction |
|---|---|---|---|
| wall time | pyperf | ns | lower is better |
| peak memory (optional) | memray | bytes | lower is better |

- **Raw samples retained?** yes.
- **Is the instrument available in every environment this use case spans?**
  It should be, yes.

### 7. Comparison semantics

- **What comparison is valid?** within each session, the minimum timing per role is compared.
- **Estimator:** minimum is usually recommended
- **What counts as a real difference?** If `variant_timing > baseline_timing * (1+threshold)`
- **Expected noise floor** this depends on the code being benchmarked, but `threshold` should be set to account for that.

### 8. Schema implications

- **Profile:** new. fixed-branch-and-environment-invariants
- **Fields required beyond the core:**
  - "role": {"variant", "baseline"}.
  - `interleave_position`: obligatory (can't be null)
- **Fields required to be *absent* or explicitly null:** none
- **New fields not currently in the schema:**
  - "role": Enum('variant', 'baseline'). Defined by the caller (`--baseline` / `--variant`).
- **Comparability key:** same `session_id`, same `benchmark_name`.
- **Validation invariants:**:
  - For any `session_id` and `benchmark_name`, `role="baseline"` and `role="variant"` should have equal round counts.
  - Both records share the same commit and environment.
  - `interleave_position` must alternate between the roles.
- **Conflicts with existing use cases:** other comparisons don't have "role".

### 9. Storage and lifecycle

Store roles, session_ids, and timings. Don't store the threshold, as that's a user-policy which may be varied as the user wishes.

Volume storage scales as `2 x n_benchmarks x n_rounds`.

Even though this use case is focused on within-session comparisons, users may still be interested in plotting numbers over time across revisions. Nonetheless, we defer details pertaining to that to a different use case.

### 10. Degenerate and failure modes

We are comparing "variant" vs "baseline", and checking that "variant" is never much slower than "baseline".

If either one fails to run, the benchmark should be deemed to have failed, as they should both pass.

- What happens when a *controlled* coordinate silently isn't constant? (Machine
  thermal state drifts; BLAS changes under an unpinned environment; the working tree
  is dirty.) Is that detectable from the record alone, or does bad data enter the
  store looking valid? This shouldn't affect the data, as that should be constant
  across "variant" and "baseline". Thermal state drifts may be an issue.
- What happens with missing or partial data - one variant failed, a machine dropped
  out, an instrument is unavailable? It should be re-run.
- What is the worst wrong conclusion someone could draw, and does the schema make it
  harder or easier to draw? One may incorrectly draw the conclusion that "variant" is
  actually significantly slower than "baseline".

### 11. Non-goals

Cross-branch or cross-environment comparisons.

### 12. Open questions

- Do we need to monitor / capture something like thermal state? Or do we just accept it as noise?
  Does interleaving address it?
- How should these benchmarks be triggered? Per-commit, per-release, per-merge? This feels out-of-scope, the answer is best left to the user to determine.
