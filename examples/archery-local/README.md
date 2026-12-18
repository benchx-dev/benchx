# archery-local: a target provider, and what a build option costs

One commit, built two ways (plain and hardened), compared with noise-aware verdicts, where the
comparison says what was built and how. It follows the Arrow local story,
["Measure what a build option costs"](https://github.com/benchx-dev/benchx/blob/main/docs/user_stories/apache-arrow-local-benchmarking.md),
on a small stand-in suite: a quiet and a noisy Google Benchmark case, where hardening adds about
3% of work.

It exercises the target-provider contract of
[system-decomposition.md](https://github.com/benchx-dev/benchx/blob/main/docs/design/system-decomposition.md) §3.4:

- **You are the user, and the provider is your build script.** `provider.sh` configures and builds
  with CMake, as `archery` or a contributor would. benchx builds nothing.
- **The provider tells benchx what it built** in a *target description*: the build directory and its
  source, plus two pieces of text you own, `how_built` (the exact commands) and `activation` (what to
  run to enter the environment, with the `shell` it is written for). Either may be empty.
- **You activate the environment yourself** (`source activate.sh`). benchx never runs `activation`.
  It records the text, as given, in the work order and in every result's `provenance.info`, beside the
  allowlisted environment variables the runner actually inherited. If the two disagree, both stay and
  nothing judges.


## What you need

```sh noexec
python -m venv .venv && . .venv/bin/activate
pip install benchx[parquet]
```

You also need `cmake`, a C++ compiler and `git`, and network access the first time (CMake fetches
Google Benchmark v1.9.1 unless it is installed). The whole example takes a few minutes.

Everything it creates is in `_work/`, including the local store and the logs of the long commands
(a command whose output goes to a log prints the log if it fails). Remove what an earlier run left,
so that the example can run again:

```sh
$ rm -rf _work
$ mkdir _work
```


## The project file, the provider and the environment

The project file, `benchx.conf.json`, names the provider command, the harness and its suite, the
project, the comparison profile, and where the store and the results go:

```sh
$ cat benchx.conf.json
```

```json
{
  "schema_version": "benchx/config/0.1.0",
  "project": "archery-local",
  "provider": { "command": ["./provider.sh"] },
  "adapter": {
    "name": "google-benchmark",
    "suite": "demo-bench",
    "quantities": ["wall-time"],
    "precision": { "repetitions": 5 }
  },
  "paths": { "store": "_work/store.parquet", "results": "_work/results" },
  "compare": { "profile": "environments" }
}
```

The provider is your build script. It reads one JSON request on stdin (`describe` or `prepare`, and
the configuration `plain` or `hardened`) and answers with one target description on stdout. Everything
else, above all the build's own output, goes to stderr. `how_built` is assembled from the very commands
the script runs, so the text cannot drift from what happened:

```sh
$ cat provider.sh
```

```text
#!/usr/bin/env bash
# The target provider of this example (system-decomposition.md §3.4).
#
# It is the user's own build script, speaking the provider contract: one JSON
# request on stdin (schemas/target-provider-request/0.1.0), one target
# description on stdout (schemas/target-description/0.1.0). Everything else,
# above all the build's own output, goes to stderr.
#
#   describe  reports a target that exists and builds nothing; exit 3 if none
#   prepare   configures and builds it, with CMake, as Arrow's contributors do
#             (an incremental no-op when it is already built), then reports it
#
# Configurations: `plain`, and `hardened` (-DDEMO_HARDENED=ON), the same
# commit built two ways, like the -DARROW_HARDENING=ON story.
#
# `how_built` is assembled from the very commands this script runs, so the
# text cannot drift from what happened. benchx never runs any of it.
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
WORK=${BENCHX_EXAMPLE_WORK:-$HERE/_work}
export GIT_AUTHOR_NAME=demo GIT_AUTHOR_EMAIL=demo@example.org
export GIT_COMMITTER_NAME=demo GIT_COMMITTER_EMAIL=demo@example.org

request=$(cat)
field() { python3 -c 'import json,sys; print(json.load(sys.stdin).get(sys.argv[1]) or "")' "$1" <<<"$request"; }
operation=$(field operation)
configuration=$(field configuration)
case "$configuration" in
  plain)    extra=() ;;
  hardened) extra=(-DDEMO_HARDENED=ON) ;;
  *) echo "provider: unknown configuration '$configuration' (plain or hardened)" >&2; exit 2 ;;
esac
SRC=$WORK/src
BUILD=$WORK/build-$configuration

describe() {
  [[ -f $BUILD/.benchx-target.json ]] || { echo "provider: $configuration is not built; use prepare" >&2; exit 3; }
  cat "$BUILD/.benchx-target.json"
}

if [[ $operation == describe ]]; then describe; exit 0; fi

HOW=""
step() {  # step <command...>: record it in how_built, show it, run it (output to stderr)
  local line="$*"
  HOW+="$line"$'\n'
  printf '\033[2m  provider$ %s\033[0m\n' "$line" >&2
  "$@" >&2
}

if [[ ! -d $SRC/.git ]]; then
  mkdir -p "$WORK"
  cp -R "$HERE/../arrow-suite" "$SRC"
  git -C "$SRC" init -q
  git -C "$SRC" remote add origin https://example.org/archery-local/demo-suite.git
  git -C "$SRC" add -A
  git -C "$SRC" commit -qm "demo-suite"
fi
mkdir -p "$WORK/deps/lib"   # stand-in for the dependencies activate.sh points at

step cmake -S "$SRC" -B "$BUILD" -DCMAKE_BUILD_TYPE=Release -DFETCHCONTENT_BASE_DIR="$WORK/_deps" ${extra[@]+"${extra[@]}"}
step cmake --build "$BUILD" -j

BUILD=$BUILD SRC=$SRC HOW=$HOW CONFIGURATION=$configuration HERE=$HERE python3 - >"$BUILD/.benchx-target.json" <<'PY'
import json, os
print(json.dumps({
    "schema_version": "benchx/target-description/0.1.0",
    "target": {"kind": "build", "path": os.environ["BUILD"],
               "source": {"uri": "https://example.org/archery-local/demo-suite.git", "type": "git"},
               "source_dir": os.environ["SRC"]},
    "how_built": os.environ["HOW"].rstrip("\n"),
    "activation": "source " + os.path.join(os.environ["HERE"], "activate.sh"),
    "shell": "bash",
    "provider": {"name": "provider.sh", "version": "1"},
}, indent=1))
PY
describe   # the sidecar just written, which stays with the build directory
```

`activate.sh` is the environment the benchmarks are meant to run in. In the Arrow story this is where
you would load a toolchain or point at the dependencies you built. Here it only puts a stand-in
dependencies directory on the library search path:

```sh
$ cat activate.sh
```

```text
# The environment this example's benchmarks are meant to run in. In the Arrow
# story this is where you would load a toolchain or point at the dependencies
# you built; here it only puts a stand-in "deps" directory on the library
# search path. You source it yourself, before invoking bx: benchx never runs
# it, it records the text that says you did (the target description's
# `activation`) next to the environment it actually inherited.
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
export LD_LIBRARY_PATH="$HERE/_work/deps/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
```


## 1. Activate the environment

This is you, not benchx:

```sh
$ source activate.sh
$ echo "LD_LIBRARY_PATH=$LD_LIBRARY_PATH"
```

```text
LD_LIBRARY_PATH=examples/archery-local/_work/deps/lib
```

Each fence of this page runs in a shell of its own, so the fences that run `bx compare` begin with
`source activate.sh` again. In a terminal you do it once.


## 2. Ask about a target that is not built

`describe` builds nothing, by contract. The provider has nothing to describe yet and says so with
exit status 3, and `bx` refuses:

```sh exit=2
$ bx target describe @plain
```

```text
provider: plain is not built; use prepare
cannot describe @plain: the provider failed to describe @plain (exit 3)
```


## 3. Prepare both configurations

`prepare` makes the provider build. Its CMake output is the build's own, so it goes to stderr and
here to a log; the target description it prints on stdout is the answer. `how_built` is the very
commands the provider ran:

```sh
$ bx target prepare @plain > /dev/null 2> _work/prepare-plain.log \
      || { cat _work/prepare-plain.log; exit 1; }
$ bx target prepare @hardened 2> _work/prepare-hardened.log \
      || { cat _work/prepare-hardened.log; exit 1; }
```

```json
{
 "schema_version": "benchx/target-description/0.1.0",
 "target": {
  "kind": "build",
  "path": "examples/archery-local/_work/build-hardened",
  "source": {
   "uri": "https://example.org/archery-local/demo-suite.git",
   "type": "git"
  },
  "source_dir": "examples/archery-local/_work/src"
 },
 "how_built": "cmake -S examples/archery-local/_work/src -B examples/archery-local/_work/build-hardened -DCMAKE_BUILD_TYPE=Release -DFETCHCONTENT_BASE_DIR=examples/archery-local/_work/_deps -DDEMO_HARDENED=ON\ncmake --build examples/archery-local/_work/build-hardened -j",
 "activation": "source examples/archery-local/activate.sh",
 "shell": "bash",
 "provider": {
  "name": "provider.sh",
  "version": "1"
 }
}
```

The commands, as the provider printed them while it ran:

```sh
$ grep 'provider\$' _work/prepare-hardened.log
```

```text
  provider$ cmake -S examples/archery-local/_work/src -B examples/archery-local/_work/build-hardened -DCMAKE_BUILD_TYPE=Release -DFETCHCONTENT_BASE_DIR=examples/archery-local/_work/_deps -DDEMO_HARDENED=ON
  provider$ cmake --build examples/archery-local/_work/build-hardened -j
```


## 4. Describe works now

The same description is stored in the build directory as `.benchx-target.json`, so a long-lived
build directory carries its own description (point `bx compare` at a bare directory and it reads that
file; no provider needed):

```sh
$ bx target describe @hardened > _work/describe.json
$ head -3 _work/describe.json
$ head -3 _work/build-hardened/.benchx-target.json
```

```text
{
 "schema_version": "benchx/target-description/0.1.0",
 "target": {
{
 "schema_version": "benchx/target-description/0.1.0",
 "target": {
```


## 5. Compare

`bx compare` is the workbench's session loop. It asks the provider to prepare each side (a no-op
build now), then alternates the sides over the rounds, one work order each, delivers the results to
the local store, and compares. The progress and the provider's output go to `_work/compare.log`:

```sh
$ source activate.sh
$ bx compare @plain @hardened --label build=plain,hardened --rounds 5 \
      --run-key hardening --out _work/results 2> _work/compare.log \
      || { cat _work/compare.log; exit 1; }
```

```text
run-key hardening  profile environments  baseline plain  contender hardened
  plain: how built: cmake -S examples/archery-local/_work/src -B examples/archery-local/_work/build-plain -DCMAKE_BUILD_TYPE=Release -DFETCHCONTENT_BASE_DIR=examples/archery-local/_work/_deps (+1 lines)
  plain: activation: source examples/archery-local/activate.sh
  plain: observed env: LD_LIBRARY_PATH=examples/archery-local/_work/deps/lib
  hardened: how built: cmake -S examples/archery-local/_work/src -B examples/archery-local/_work/build-hardened -DCMAKE_BUILD_TYPE=Release -DFETCHCONTENT_BASE_DIR=examples/archery-local/_work/_deps -DDEMO_HARDENED=ON (+1 lines)
  hardened: activation: source examples/archery-local/activate.sh
  hardened: observed env: LD_LIBRARY_PATH=examples/archery-local/_work/deps/lib
  differs: coordinates.subject.configuration.options.DEMO_HARDENED

NO CHANGE DETECTED (2)
  BM_Noisy/1024                    wall-time  effect   +4.62%  noise   2.87%  rounds=5
  BM_Quiet/1024                    wall-time  effect   +3.22%  noise   0.80%  rounds=5
```

The comparison describes itself: what was built, how, and in what environment. And the verdict uses
each benchmark's own noise instead of a flat percentage: a few percent can be a clear change for the
quiet case and well inside the noise of the noisy one. The numbers vary from run to run, and with few
rounds the noisy case may be flagged too.


## 6. What was recorded

The work order of the second slot (round 1, the hardened side) carries the declared text, as the
runner received it:

```python
import json

order = json.load(open("_work/results/orders/order-0001.json"))
print(json.dumps(order["target"], indent=1))
```

```json
{
 "kind": "build",
 "path": "examples/archery-local/_work/build-hardened",
 "source_dir": "examples/archery-local/_work/src",
 "source": {
  "uri": "https://example.org/archery-local/demo-suite.git",
  "type": "git"
 },
 "how_built": "cmake -S examples/archery-local/_work/src -B examples/archery-local/_work/build-hardened -DCMAKE_BUILD_TYPE=Release -DFETCHCONTENT_BASE_DIR=examples/archery-local/_work/_deps -DDEMO_HARDENED=ON\ncmake --build examples/archery-local/_work/build-hardened -j",
 "activation": "source examples/archery-local/activate.sh",
 "shell": "bash",
 "provider": {
  "name": "provider.sh",
  "version": "1"
 }
}
```

and so does every result, next to what the runner saw: the declared text is in `provenance.info`, the
observed environment variables in `environment.system.process.environment`, and the build options,
which the runner read from `CMakeCache.txt`, in `subject.configuration`. Declared and observed are
both kept, and nothing judges:

```python
import subprocess

latest = subprocess.run(["bx", "head", "--json", "-n", "1"], capture_output=True, text=True, check=True)
result = json.loads(latest.stdout.splitlines()[0])
info = result["provenance"]["info"]
recorded = {
    "provenance.info.activation": info["activation"],
    "provenance.info.shell": info["shell"],
    "provenance.info.target_provider": info["target_provider"],
    "environment.system.process.environment": result["coordinates"]["environment"]["system"]["process"]["environment"],
    "subject.configuration": result["coordinates"]["subject"]["configuration"],
}
print(json.dumps(recorded, indent=1))
```

```json
{
 "provenance.info.activation": "source examples/archery-local/activate.sh",
 "provenance.info.shell": "bash",
 "provenance.info.target_provider": {
  "name": "provider.sh",
  "version": "1"
 },
 "environment.system.process.environment": {
  "LD_LIBRARY_PATH": "examples/archery-local/_work/deps/lib"
 },
 "subject.configuration": {
  "build_type": "Release",
  "cxx_compiler": "GNU 15.3.0",
  "options": {
   "DEMO_HARDENED": "ON"
  }
 }
}
```


## 7. Forget to activate

The same comparison with `LD_LIBRARY_PATH` removed from the environment: the declaration still says
`source .../activate.sh`, the observed environment no longer lists `LD_LIBRARY_PATH`, and nothing
refuses. Declarations are recorded as given
([benchmark-environments.md](https://github.com/benchx-dev/benchx/blob/main/docs/design/benchmark-environments.md) §3.2),
never checked. Three rounds are too few for a verdict, which is enough here:

```sh
$ env -u LD_LIBRARY_PATH bx compare @plain @hardened --no-build --label build=plain,hardened \
      --rounds 3 --run-key hardening-unactivated --out _work/results-unactivated 2> _work/unactivated.log \
      || { cat _work/unactivated.log; exit 1; }
```

```text
run-key hardening-unactivated  profile environments  baseline plain  contender hardened
  plain: how built: cmake -S examples/archery-local/_work/src -B examples/archery-local/_work/build-plain -DCMAKE_BUILD_TYPE=Release -DFETCHCONTENT_BASE_DIR=examples/archery-local/_work/_deps (+1 lines)
  plain: activation: source examples/archery-local/activate.sh
  hardened: how built: cmake -S examples/archery-local/_work/src -B examples/archery-local/_work/build-hardened -DCMAKE_BUILD_TYPE=Release -DFETCHCONTENT_BASE_DIR=examples/archery-local/_work/_deps -DDEMO_HARDENED=ON (+1 lines)
  hardened: activation: source examples/archery-local/activate.sh
  differs: coordinates.subject.configuration.options.DEMO_HARDENED

INDETERMINATE (2)
  BM_Noisy/1024                    wall-time  effect        ?  noise       ?  rounds=3  (insufficient-rounds)
  BM_Quiet/1024                    wall-time  effect        ?  noise       ?  rounds=3  (insufficient-rounds)
```


## Try it by hand

After the steps above, the build directories and the store are in `_work/`. In a shell with the
environment activated, from the directory of the example:

```sh noexec
source activate.sh

bx target describe @hardened                 # what exists, nothing built
bx target prepare  @hardened                 # incremental build, then the description
bx target describe _work/build-hardened      # a bare directory: its own sidecar

# the story's own knobs: scope by filter, precision by repetitions
bx compare @plain @hardened --label build=plain,hardened --filter BM_Quiet --rounds 10 \
    --repetitions 5 --run-key mine           # adapter, suite, project and profile: benchx.conf.json

bx compare --run-key mine --label build --baseline plain   # read mode
bx head -n 4                                               # the latest stored results
bx head --json -n 1 | python3 -m json.tool | less          # provenance.info, environment.system
```

Edit the `hardened)` case of `provider.sh` or `activate.sh` and run again to see how each change shows
up in the next comparison. Empty text is fine: set `"activation": ""` (or `null`, or leave it out) in a
description and the runner omits it from the results.


## What is in this directory

| File | Role |
|---|---|
| `README.md` | this page, executed |
| `provider.sh` | the target provider: your build script, speaking the `describe`/`prepare` contract |
| `benchx.conf.json` | the project file: the provider command, the harness and its suite, the project name, the comparison profile, and where the store and results go |
| `activate.sh` | the environment you activate before calling `bx` |
| `../arrow-suite/` | the stand-in suite, shared with `arrow-demo`: `BM_Quiet` and `BM_Noisy`, built with CMake; `-DDEMO_HARDENED=ON` adds about 3% of work |
| `_work/` | everything generated: source copy, build directories, results, store (git-ignored) |

The documents involved are in
[`src/benchx/schemas/`](https://github.com/benchx-dev/benchx/tree/main/src/benchx/schemas):
`target-provider-request`, `target-description`, and `work-order` (its `target` takes the declared text).


## What this does not show

The provider here builds one source tree. Comparing against a tag or a past revision (`@plain=v1.0`)
is the provider's business and is not implemented in this example; the `arrow-demo` example shows
revisions with two prebuilt worktrees. A declared `build` object in a description is refused by the
runner, which reads `CMakeCache.txt` instead.
