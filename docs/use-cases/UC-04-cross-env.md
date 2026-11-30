## UC-04: Fixed branch, comparing environments

| | |
|---|---|
| **Status** | executable |
| **Owner** | MarcoGorelli |
| **Last updated** | 2026-11-30 |
| **Related** | [UC-01](UC-01-short-slug.md) (each single-environment run reuses the UC-01 workflow) |

### 1. Summary

A project would like to explore the impact of two different environments on performance.

The environment may differ in terms of dependency versions or build systems. The code, hardware, and revisions, however, stay the same.

For example, check the impact of `numpy==2.0` vs `numpy==1.26.4` on pandas operations.

### 2. Motivation

For several projects, a large part of their performance is due to the performance of their dependencies. For example:

- [pandas](https://github.com/pandas-dev/pandas) builds on NumPy and on PyArrow. How do different versions of these libraries affect pandas' performance?
  Is NumPy 2.0 comparable to NumPy 1.26.4, or does it need special treatment to maintain performance?

- [Polars](https://github.com/pola-rs/polars/issues/20471) is exploring replacing its datetime library from Chrono to Jiff. What will the impact be on performance?

### 3. Actors and trigger

- **Actor:** contributor or maintainer.
- **Trigger:** manual command.
- **Frequency:** manual. This is likely not a routine benchmark, but rather one to run when evaluating different build systems or dependencies.

### 4. Executable workflow

```python hidden
import sys

sys.path.insert(0, str(REPO_ROOT / "tools"))
import uc_fixtures as fx
```

#### A context collector distinguishes the two environments

```python hidden
fx.setup_env_project(SCRATCH, "uc04-collector", {})
```

```sh
$ slot=0
$ for round in 0 1 2; do
    FAKE_DEP=1.0 bx bench mod.py bench_a --run-key S --label env=a \
      --round "$round" --slot "$slot" --processes 2 --values 2 --loops 20 --no-project
    slot=$((slot + 1))
    FAKE_DEP=2.0 bx bench mod.py bench_a --run-key S --label env=b \
      --round "$round" --slot "$slot" --processes 2 --values 2 --loops 20 --no-project
    slot=$((slot + 1))
  done
$ bx compare --run S --profile environments --label env --baseline a
```

```python hidden
assert "failed invariants" not in LAST_STDOUT
assert "differs:" in LAST_STDOUT and "coordinates.environment.system.deps" in LAST_STDOUT and "bench_a" in LAST_STDOUT
```

#### A setup file per environment works without a collector

```python hidden
fx.setup_env_project(SCRATCH, "uc04-setup", setup_files=True)
```

```sh
$ slot=0
$ for round in 0 1 2; do
    BENCHX_SETUP_FILE=setup-a.json bx bench mod.py bench_a --run-key S --label env=a \
      --round "$round" --slot "$slot" --processes 2 --values 2 --loops 20 --no-project
    slot=$((slot + 1))
    BENCHX_SETUP_FILE=setup-b.json bx bench mod.py bench_a --run-key S --label env=b \
      --round "$round" --slot "$slot" --processes 2 --values 2 --loops 20 --no-project
    slot=$((slot + 1))
  done
$ bx compare --run S --profile environments --label env --baseline a
```

```python hidden
assert "failed invariants" not in LAST_STDOUT and "coordinates.environment.system.setup" in LAST_STDOUT
```

#### Tables mode and `on_fail: warn` expectations

```python hidden
fx.setup_env_project(SCRATCH, "uc04-tables", {})
fx.run_env_rounds()
```

```sh
$ bx compare --run S --profile environments --label env --baseline a --tables
```

```python hidden
assert "env=a" in LAST_STDOUT and "env=b" in LAST_STDOUT and LAST_STDOUT.count("(3 rounds):") == 2
assert "Before [a]" in LAST_STDOUT or "No benchmark changed" in LAST_STDOUT
fx.setup_env_project(SCRATCH, "uc04-warn", {"expect": {"summary": {"dep": "1.0"}}, "on_fail": "warn"})
fx.run_env_rounds()
```

```sh
$ bx compare --run S --profile environments --label env --baseline a
```

```python hidden
caveats = next(line for line in LAST_STDOUT.splitlines() if line.strip().startswith("caveats:"))
assert "contender: collector-mismatch" in caveats and "baseline: collector-mismatch" not in LAST_STDOUT
assert "failed invariants" not in LAST_STDOUT and "bench_a" in LAST_STDOUT
```

#### Invariant refusals explain how to fix the session

```python hidden
fx.setup_env_project(SCRATCH, "uc04-same", {})
fx.run_env_rounds(rounds=1, a="1.0", b="1.0")
```

```sh
$ bx compare --run S --profile environments --label env --baseline a
```

```python hidden
assert "sides-differ" in LAST_STDOUT and "collector" in LAST_STDOUT and "setup file" in LAST_STDOUT
fx.setup_env_project(SCRATCH, "uc04-non-alt", {})
```

```sh
$ FAKE_DEP=1.0 bx bench mod.py bench_a --run-key S --label env=a --round 0 --slot 0 --processes 2 --values 2 --loops 20 --no-project
$ FAKE_DEP=1.0 bx bench mod.py bench_a --run-key S --label env=a --round 1 --slot 1 --processes 2 --values 2 --loops 20 --no-project
$ FAKE_DEP=2.0 bx bench mod.py bench_a --run-key S --label env=b --round 0 --slot 2 --processes 2 --values 2 --loops 20 --no-project
$ FAKE_DEP=2.0 bx bench mod.py bench_a --run-key S --label env=b --round 1 --slot 3 --processes 2 --values 2 --loops 20 --no-project
$ bx compare --run S --profile environments --label env --baseline a
```

```python hidden
assert "alternating-slots" in LAST_STDOUT and "run both sides once in every round" in LAST_STDOUT
fx.setup_env_project(SCRATCH, "uc04-missing-label", {})
```

```sh
$ FAKE_DEP=1.0 bx bench mod.py bench_a --run-key S --label env=a --round 0 --slot 0 --processes 2 --values 2 --loops 20 --no-project
$ bx compare --run S --profile environments --label env_name --baseline a
```

```python hidden
assert "provenance.labels.env_name" in LAST_OUTPUT and "--label NAME=VALUE" in LAST_OUTPUT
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
| Code identity | controlled | same benchmark ID, same params, in both runs |
| Code version | controlled | same commit in both runs |
| Environment | varying | this is the axis under test - dependency versions or build system differ |
| Execution context | controlled | interleave position alternates between environments |

### 6. Measurements

| Measure | Instrument | Unit | Direction |
|---|---|---|---|
| wall time | pyperf | ns | lower is better |
| peak memory (optional) | memray | bytes | lower is better |

- **Raw samples retained?** yes.
- **Is the instrument available in every environment this use case spans?**
  It should be, yes.

### 7. Comparison semantics

- **What comparison is valid?** within a session (the interleaved sequence of
  baseline and variant invocations, joined by shared `session-id`), the [minimum
  timing per environment is compared](https://docs.python.org/3/library/timeit.html#timeit.Timer.repeat).
- **Estimator:** minimum is usually recommended
- **What counts as a real difference?** Up to the user to determine.
- **Expected noise floor** this depends on the code being benchmarked, user should adjust interpretation accordingly.

### 8. Schema implications

- **Profile:** new. cross-environment-comparison
- **Fields required beyond the core:**
  - `env_label`: obligatory, human-readable tag for the environment a run was executed in.
  - `interleave_position`: obligatory (can't be null)
- **Fields required to be *absent* or explicitly null:** none
- **New fields not currently in the schema:**
  - `env_label`: string. Set by the caller at `run` time (`--env-label`).
  - `interleave_position`: integer. Set by the caller at `run` time (`--round`).
- **Comparability key:** same `session_id`, same `benchmark_name`, same commit, `env_label` differing between the two groups being compared.
- **Validation invariants:**:
  - For any `session_id` and `benchmark_name`, the two `env_label` groups pointed to by `--baseline`/`--variant` should have equal round counts.
  - Both groups share the same commit; `env_label` is expected to differ (that's the axis under test).
  - `interleave_position` must alternate between the two `env_label` groups.
- **Conflicts with existing use cases:** none.

### 9. Storage and lifecycle

Store session_ids, env_labels, interleave_positions, and timings.

### 10. Degenerate and failure modes

An environment may be missing or unusable, or a test may fail to run. Building each environment is the caller's job and its failure is outside benchx; the runner refuses a target it cannot identify and reports the reason (`runner-schema.md` §6).

### 11. Non-goals

- Cross-branch comparisons (code identity/version varying at the same time as environment).
- Comparing more than two environments in a single `compare-environments` call.
- Tracking environment comparisons over time/history across many revisions.
- Cross-arch comparisons.

### 12. Open questions
