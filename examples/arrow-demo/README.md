# arrow-demo: both comparison profiles, on a small Google Benchmark suite

A walkthrough in the shape of the Arrow local-benchmarking story, on one small stand-in suite: a
two-benchmark Google Benchmark suite, `BM_Quiet` and `BM_Noisy`, built with CMake. The two
benchmarks are chosen so that the verdicts are easy to read: `BM_Quiet` repeats almost exactly, and
`BM_Noisy` draws its own load level in every repetition, so its repetitions disagree by around ten
percent. The two comparisons below each add a few percent of work:

- **revisions** (the second commit does 2% more work per call): the quiet benchmark can flag it, the
  noisy one has too much noise to;
- **environments** (the same commit built plain and with `-DDEMO_HARDENED=ON`, which adds about 3%).

You play the user, and in that role the target provider: you prepare the sources and the builds
with your own tools, a git repository with two commits and three CMake build directories. benchx
builds nothing. Then `bx compare` in measure mode does the workbench's part: it alternates the sides
over the rounds, assigns each work order its round and slot, delivers every result to the local
store, and compares.


## What you need

```sh noexec
python -m venv .venv && . .venv/bin/activate
pip install benchx[parquet]
```

You also need `cmake`, a C++ compiler and `git`, and network access the first time (CMake fetches
Google Benchmark v1.9.1 unless it is installed). The whole example takes a few minutes.

Everything it creates is in `_work/`, including the local store, the build directories and the logs
of the long commands (a command whose output goes to a log prints the log if it fails). Remove what
an earlier run left, so that the example can run again:

```sh
$ rm -rf _work
$ mkdir _work
```

The project file tells `bx` the harness and its suite, the precision, the comparison profile, and
where the store and the results go. It names no project, so a run is ad hoc unless you give
`--project`. Every `bx` command below runs from this directory, where the project file is:

```sh
$ cat benchx.conf.json
```

```json
{
  "schema_version": "benchx/config/0.1.0",
  "adapter": {
    "name": "google-benchmark",
    "suite": "demo-bench",
    "precision": { "repetitions": 5 }
  },
  "paths": { "store": "_work/store.parquet", "results": "_work/results" },
  "compare": { "profile": "revisions" }
}
```


## 1. A source with two commits, and a worktree at each

The suite (`../arrow-suite`, which `archery-local` uses too) goes into a git repository of its own,
in two commits: `head` raises the work per call by 2%.

```sh
export GIT_AUTHOR_NAME=demo GIT_AUTHOR_EMAIL=demo@example.org
export GIT_COMMITTER_NAME=demo GIT_COMMITTER_EMAIL=demo@example.org
cp -R ../arrow-suite _work/src
git -C _work/src init -q
git -C _work/src add -A
git -C _work/src commit -qm base
sed -i.bak 's/kWork = 100/kWork = 102/' _work/src/bench.cpp
rm _work/src/bench.cpp.bak
git -C _work/src commit -qam "head: 2% more work"
git -C _work/src worktree add -q --detach ../wt-base HEAD~1
git -C _work/src worktree add -q --detach ../wt-head HEAD
git -C _work/src log --oneline
ls _work
```

```text
b59afe9 head: 2% more work
16df608 base
src
wt-base
wt-head
```


## 2. Three build directories: base, head, and head hardened

Plain CMake, as a contributor would build. Each build's own output goes to a log:

```sh
build() {  # build NAME WORKTREE [CMAKE OPTIONS]
    name=$1; tree=$2; shift 2
    { cmake -S "_work/$tree" -B "_work/build-$name" -DCMAKE_BUILD_TYPE=Release \
          -DFETCHCONTENT_BASE_DIR="$PWD/_work/_deps" "$@" \
      && cmake --build "_work/build-$name" -j; } > "_work/build-$name.log" 2>&1 \
        || { cat "_work/build-$name.log"; return 1; }
}
build base wt-base
build head wt-head
build hardened wt-head -DDEMO_HARDENED=ON
ls _work/build-*/demo-bench
grep -H DEMO_HARDENED _work/build-*/CMakeCache.txt
```

```text
_work/build-base/demo-bench
_work/build-hardened/demo-bench
_work/build-head/demo-bench
_work/build-base/CMakeCache.txt:DEMO_HARDENED:BOOL=OFF
_work/build-hardened/CMakeCache.txt:DEMO_HARDENED:BOOL=ON
_work/build-head/CMakeCache.txt:DEMO_HARDENED:BOOL=OFF
```


## 3. Revisions, ad hoc: measured and compared in one command

`bx compare` takes each side as `BUILD_DIR:SOURCE_DIR`. The adapter, the suite and the profile come
from the project file. The sides alternate over 5 rounds, with one work order each. The progress
goes to a log:

```sh
$ bx compare _work/build-base:_work/wt-base _work/build-head:_work/wt-head \
      --rounds 5 --run-key rev-adhoc --out _work/results-rev 2> _work/rev.log \
      || { cat _work/rev.log; exit 1; }
```

```text
run-key rev-adhoc  profile revisions  baseline 5b6ac1aee10d  contender 3eeebf3710da
  differs: benchmark.revision.key

NO CHANGE DETECTED (2)
  BM_Noisy/1024                    wall-time  effect   +4.10%  noise   3.38%  rounds=5
  BM_Quiet/1024                    wall-time  effect   +2.05%  noise   0.59%  rounds=5
```

The first work order it wrote:

```sh
$ cat _work/results-rev/orders/order-0000.json
```

```json
{
 "schema_version": "benchx/work-order/0.1.0",
 "work_order_id": "urn:uuid:f77bb271-a463-440e-9343-c336d845427b",
 "state": "resolved",
 "suites": [
  {
   "adapter": "google-benchmark",
   "suite": "demo-bench"
  }
 ],
 "target": {
  "kind": "build",
  "path": "examples/arrow-demo/_work/build-base",
  "source_dir": "examples/arrow-demo/_work/wt-base",
  "source": {
   "uri": "file://examples/arrow-demo/_work/src",
   "type": "git"
  }
 },
 "quantities": [
  "wall-time"
 ],
 "precision": {
  "repetitions": 5,
  "calibration": {
   "mode": "adaptive",
   "minimum_sample_seconds": 0.5
  },
  "warmup": {
   "mode": "none"
  }
 },
 "timeouts": {
  "case_s": 60,
  "order_s": 600
 },
 "run_key": "rev-adhoc",
 "requester": {
  "kind": "workbench",
  "name": "bx"
 },
 "plan": [
  {
   "id": "p0",
   "case": "*",
   "quantity": "wall-time"
  }
 ],
 "round": 0,
 "slot": 0
}
```

Read mode compares results that were already measured: the same run key, a baseline named by its
revision, and the result files themselves, through a throwaway store:

```sh
$ BASE=$(git -C _work/src rev-parse --short=10 HEAD~1)
$ bx compare --run-key rev-adhoc --baseline "$BASE" --results _work/results-rev
```

```text
run-key rev-adhoc  profile revisions  baseline 5b6ac1aee10d  contender 3eeebf3710da
  differs: benchmark.revision.key

NO CHANGE DETECTED (2)
  BM_Noisy/1024                    wall-time  effect   +4.10%  noise   3.38%  rounds=5
  BM_Quiet/1024                    wall-time  effect   +2.05%  noise   0.59%  rounds=5
```

`bx compare` also delivered these results to the local store, as thin results of the project
`local/<hostname>`, since this run named no project.


## 4. Environments, tracked: project `demo`, into the local store

The same commit, built two ways. The sides are told apart by a label, `build=plain,hardened`, and the
results are filed under a project, so they join its series:

```sh
$ bx compare _work/build-head:_work/wt-head _work/build-hardened:_work/wt-head --profile environments \
      --label build=plain,hardened --rounds 5 --project demo \
      --run-key env-tracked --out _work/results-env 2> _work/env.log \
      || { cat _work/env.log; exit 1; }
```

```text
run-key env-tracked  profile environments  baseline plain  contender hardened
  differs: coordinates.subject.configuration.options.DEMO_HARDENED

REGRESSED (1)
  BM_Quiet/1024                    wall-time  effect   +3.06%  noise   0.13%  rounds=5

NO CHANGE DETECTED (1)
  BM_Noisy/1024                    wall-time  effect   +2.16%  noise   4.17%  rounds=5
```

Delivering the same files again is a visible no-op:

```sh
$ bx ingest _work/results-env
```

```text
ingested 0, duplicate 40
```


## 5. A conflicting unit is rejected

A copy of one result, with its unit changed from `s` to `ms`, is a different measurement of a
quantity the store already knows in seconds. The store refuses it, with a code from its taxonomy:

```python
import json
import pathlib

first = sorted(pathlib.Path("_work/results-env").glob("*_wall-time_*.json"))[0]
doc = json.loads(first.read_text())
doc["ingest_key"] += ":in-ms"
doc["measurement"]["quantity"]["unit"] = "ms"
pathlib.Path("_work/bad.json").write_text(json.dumps(doc))
```

```sh exit=1
$ bx ingest _work/bad.json
```

```text
  rejected bad.json: unit-conflict — quantity 'wall-time' is 's' in demo, got 'ms'
ingested 0, duplicate 0, rejected 1 (unit-conflict)
```


## 6. Compare from the local store

```sh
$ bx compare --run-key env-tracked --profile environments --label build --baseline plain
```

```text
run-key env-tracked  profile environments  baseline plain  contender hardened
  differs: coordinates.subject.configuration.options.DEMO_HARDENED

REGRESSED (1)
  BM_Quiet/1024                    wall-time  effect   +3.06%  noise   0.13%  rounds=5

NO CHANGE DETECTED (1)
  BM_Noisy/1024                    wall-time  effect   +2.16%  noise   4.17%  rounds=5
```

The same comparison through a throwaway store, from the result files, gives the same document:

```sh
$ bx compare --run-key env-tracked --profile environments --label build --baseline plain --json > _work/a.json
$ bx compare --run-key env-tracked --profile environments --label build --baseline plain --json \
      --results _work/results-env > _work/b.json
$ cmp _work/a.json _work/b.json && echo identical
```

```text
identical
```


## 7. Series and history

`bx series` lists the series the store holds, one per benchmark, quantity and estimator, and
`bx history` lists the points of one of them. History is a query: the order of the points is by
measurement start, since the implementation has no revision graph:

```sh
$ bx series --workload BM_Quiet --quantity wall-time > _work/series.txt
$ head -6 _work/series.txt
$ SERIES=$(awk '/demo .*est=benchx\/median/ {print $1; exit}' _work/series.txt)
$ bx history "$SERIES" > _work/history.txt
$ head -1 _work/history.txt
$ tail -n 4 _work/history.txt
```

```text
d48b3a015017  local/53552e5551da  BM_Quiet/1024  wall-time [s]  est=benchx/median/v1
8b2a6788cd98  local/53552e5551da  BM_Quiet/1024  wall-time [s]  est=google-benchmark/mean
63c1214f1510  local/53552e5551da  BM_Quiet/1024  wall-time [s]  est=google-benchmark/median
973a5eea174a  demo  BM_Quiet/1024  wall-time [s]  est=benchx/median/v1
391cb2a01152  demo  BM_Quiet/1024  wall-time [s]  est=google-benchmark/mean
ce2aaf3daf7d  demo  BM_Quiet/1024  wall-time [s]  est=google-benchmark/median
revision order unavailable without a revision graph; listed by measurement start
b59afe9b1c3c  2026-12-04T11:42:11.699091Z  0.00735635 (server)  env-tracked:BM_Quiet%2F1024:wall-time:slot-3
b59afe9b1c3c  2026-12-04T11:42:19.269299Z  0.0073488 (server)  env-tracked:BM_Quiet%2F1024:wall-time:slot-4
b59afe9b1c3c  2026-12-04T11:42:41.184410Z  0.00731151 (server)  env-tracked:BM_Quiet%2F1024:wall-time:slot-7
b59afe9b1c3c  2026-12-04T11:42:48.130166Z  0.00738083 (server)  env-tracked:BM_Quiet%2F1024:wall-time:slot-8
```


## 8. The store

The store is one Parquet file. Every measure-mode `bx compare` delivers to it, so it grows from run
to run, and each series' history with it. `bx head` shows the latest rows at any time:

```sh
$ du -h _work/store.parquet
$ bx head -n 8
```

```text
88K	_work/store.parquet
examples/arrow-demo/_work/store.parquet: 80 result(s); latest 8, newest first
  row  started              run-key      workload       quantity      status   median        revision    project
   79  2026-12-04 11:42:59  env-tracked  BM_Noisy/1024  load-average  success  2.03          b59afe9b1c  demo  {"build":"hardened"}
   78  2026-12-04 11:42:59  env-tracked  BM_Noisy/1024  wall-time     success  0.00887985 s  b59afe9b1c  demo  {"build":"hardened"}
   77  2026-12-04 11:42:55  env-tracked  BM_Quiet/1024  load-average  success  2.03          b59afe9b1c  demo  {"build":"hardened"}
   76  2026-12-04 11:42:55  env-tracked  BM_Quiet/1024  wall-time     success  0.00759647 s  b59afe9b1c  demo  {"build":"hardened"}
   75  2026-12-04 11:42:51  env-tracked  BM_Noisy/1024  load-average  success  2.03          b59afe9b1c  demo  {"build":"plain"}
   74  2026-12-04 11:42:51  env-tracked  BM_Noisy/1024  wall-time     success  0.0085137 s   b59afe9b1c  demo  {"build":"plain"}
   73  2026-12-04 11:42:48  env-tracked  BM_Quiet/1024  load-average  success  2.04          b59afe9b1c  demo  {"build":"plain"}
   72  2026-12-04 11:42:48  env-tracked  BM_Quiet/1024  wall-time     success  0.00738083 s  b59afe9b1c  demo  {"build":"plain"}
```

Starting over is `rm -rf _work`.
