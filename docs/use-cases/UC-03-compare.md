## UC-03: Run a benchmark comparison across two revisions

| | |
|---|---|
| **Status** | executable |
| **Owner** | Maanas Arora |
| **Last updated** | 2026-11-30 |
| **Related** | |

### 1. Summary

A contributor wants to benchmark two revisions in a fixed environment and
compare the results to check if performance improved or there is a regression.
This can be run locally or in CI. The project's target provider (for NumPy,
`spin`) builds both revisions and hands benchx two prepared targets; benchx
does not check out or build revisions, so the setup has the same shape as
UC-04.

### 2. Motivation

Those working on performance-sensitive code very frequently run benchmarks
comparing two revisions, usually between a PR and the `main` branch.
For example, on NumPy, this can happen (generally) 1-5 times a week, depending
on the number of performance relevant PRs in flight.

Currently, this process is manual using `asv` and the benchmarks can be quite
slow and statistically unreliable. Regressions can therefore be easily missed,
and ad-hoc improvements are not usually added to the `asv` suite due to bloat.
For example, see https://github.com/numpy/numpy/pull/31345 and
https://github.com/numpy/numpy/pull/31431 where a benchmark had to be
repeatedly run manually, and the lack of reliability created confusion, lost
time, and the chance of shipping a regression.

### 3. Actors and trigger

- **Actor:** contributor or maintainer on a laptop or the GitHub interface
- **Trigger:** a command they type on a laptop, or approving a CI run
- **Frequency:** on demand or per specific commits as requested

### 4. Executable workflow

```python hidden
import json
import sys

from benchx import compare, core

sys.path.insert(0, str(REPO_ROOT / "tools"))
import uc_fixtures as fx
```

#### Clean revision builds detect a regression

Compare prepared baseline and contender build directories with a 2x slowdown on `BM_Quiet/1024`:

```python hidden
fx.setup_gbench_builds(SCRATCH, REPO_ROOT, "uc03-clean")
```

```sh
$ bx compare build-base build-head \
    --profile revisions --adapter google-benchmark --suite demo-bench \
    --rounds 4 --min-rounds 4 --no-project --json
```

```python hidden
doc = json.loads(LAST_STDOUT)
assert core.check(doc, "comparison-document") == []
assert doc["failed_invariants"] == [] and doc["local_only"] is False
assert "local-only" not in LAST_STDERR
matching = [u for u in doc["units"] if u["workload"]["name"] == "BM_Quiet/1024"]
assert len(matching) == 1 and matching[0]["verdict"] == "regressed"
```

#### Dirty contender checkouts are compared as `local_only` (§10)

```python hidden
_, wt_head = fx.setup_gbench_builds(SCRATCH, REPO_ROOT, "uc03-dirty")
(wt_head / "bench.cpp").write_text((wt_head / "bench.cpp").read_text(encoding="utf-8") + "// uncommitted edit\n")
```

```sh
$ bx compare build-base build-head \
    --profile revisions --adapter google-benchmark --suite demo-bench \
    --rounds 4 --min-rounds 4 --no-project --json
```

```python hidden
doc = json.loads(LAST_STDOUT)
assert core.check(doc, "comparison-document") == []
assert doc["failed_invariants"] == [] and doc["local_only"] is True
dirty_lines = [line for line in LAST_STDERR.splitlines() if "local-only" in line]
assert len(dirty_lines) == 1 and "contender tree" in dirty_lines[0] and "is dirty" in dirty_lines[0]
assert LAST_STDERR.index(dirty_lines[0]) < LAST_STDERR.index("round 1/4")
caveats = {c for u in doc["units"] for c in u.get("caveats", [])}
assert {"contender: dirty-subject-tree", "contender: dirty-benchmark-tree"} <= caveats
assert not any(c.startswith("baseline:") for c in caveats)
shown = compare.render(doc)
assert "[local-only]" in shown and "contender: dirty-subject-tree" in shown
```

### 5. Study design

| Coordinate | Role | Notes |
|---|---|---|
| Code identity | controlled | same benchmark ID and parameters |
| Code version | varying | the independent variable |
| Environment | controlled | same machine and configuration |
| Execution context | controlled | sessions are interleaved |

Only the code version varies for this benchmark: we are running across the same benchmark
and parametrization, and keeping the environment and execution context as controlled as
possible ensures reliability.

### 6. Measurements

| Measure | Instrument | Unit | Direction |
|---|---|---|---|
| wall time | pyperf | s | lower is better |

- **Raw samples retained?** yes - we can use the raw samples from pyperf with
`dump --raw`, see https://pyperf.readthedocs.io/en/latest/cli.html#pyperf-dump
- **Is the instrument available in every environment this use case spans?**
  The runner core is cross-platform. However system tuning is not fully supported
  outside of Linux: https://pyperf.readthedocs.io/en/latest/system.html# (only
  a note - we are likely to separate environment control from the runner)

### 7. Comparison semantics

- **What comparison is valid?** paired
- **Estimator:** runner-dependent and stored - median, mean, or minimum, etc.
- **What counts as a real difference?**: statistical tests, TBD, ensure the test is
  reproducible from the recorded statistics
- **Expected noise floor**: runner-dependent, but A/A testing may be useful

### 8. Schema implications

**The section this document exists for.**

- **Profile:** new, `comparison`
- **New fields not currently in the schema:**
  - **interleave position**: must be stored for each measurement.
    However, see open question 1.
  - **ratio, ci_low, ci_high, classification**
- **Comparability key:** records must *differ* in the code version (the
  revision, or the working-tree id when the code is uncommitted) and *agree*
  on everything under code identity.
- **Validation invariants:** all records in a comparison share all of
  `project_id`, `name`, `parameters`, `environment`.
  The `environment` is compared by its hash.

### 9. Storage and lifecycle

- **Volume:** 1 parametrized record per invocation
- **Retention:** session-scoped, but see open question 2
- **Location:** local working dir
- **Does this data ever need to join against data from another use case?** No

### 10. Degenerate and failure modes

- Missing data: if the process is stopped before all interleaved runs are complete,
  the series cannot claim the profile.
- Dirty trees are allowed in a comparison, which then becomes local-only. A
  side may be a checkout with uncommitted changes, such as a contributor's
  current branch against `main`. The comparison is labeled local-only, names
  the sides that are not clean, says so before measuring, and is never
  promoted into tracked history (`benchmark-result-schema.md` §5.5). A
  single-revision run (UC-01) may be dirty too, and is recorded as dirty. What
  still fails the comparison, with no verdict for the units it affects:
  - a side whose dirty state is `unknown`. It has no working-tree id, so the
    sides cannot be told apart and a change during the run cannot be seen;
    the `revisions` profile requires exactly one tree id per side;
  - a tree that changes during the run (a side with more than one tree id);
  - a benchmark suite recorded apart from the subject (outside its checkout)
    that is not the same file on both sides and in every round. A suite
    inside the subject's checkout differs between the sides exactly as the
    subject does, and is not checked. This is the run-level form of §8: the
    sides agree on everything under code identity.
- Build failure of either revision happens in the target provider, before any
  work order exists, and is reported to the caller; there is no result to
  compare.

### 11. Non-goals

- Comparisons across machines.
- CI orchestration (beyond provision of CLI commands).

### 12. Open questions

1. For storing interleaving positions / other data, do we create pair
   identities under the protocol?
2. For the future CI path, do we need a shared store for validation?
3. *Resolved:* `--compare` allows a dirty tree as a local-only comparison
   keyed on working-tree ids, so a contributor can compare uncommitted work on
   the current branch without committing (§10;
   `benchmark-result-schema.md` §5.5).
