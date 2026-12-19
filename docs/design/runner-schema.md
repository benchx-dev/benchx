# Runner Schemas: Work Order, Environment Policy, Run Context

**Status:** Draft for review. Following [benchmark environments](benchmark-environments.md) §§2.2–2.3 and 8, the runner accepts prebuilt targets, controls only its child process, and refuses unmet requirements. The revision-building target, build cache, and machine-state enforcement have been removed.

**Companion to:** `runner.md` (PR #24), `benchmark-result-schema.md`, `benchmark-environments.md`

## 1. Purpose and scope

The [runner](runner.md) contract combines three proposed versioned schemas with `schemas/measurement-result/0.1.0`. The **work order** supplies input, the **environment policy** specifies rules, and the **run context** maps facts into results.

Version 0.1.0 covers one invocation on one node. Fleets can issue independent orders. Multi-node benchmarks (§9), scheduler state, store APIs, verdicts, and native harness formats (owned by adapters) are outside scope.

## 2. Principles

These rules follow the runner and [result schema](benchmark-result-schema.md).

1. **Replayable JSON.** The runner reads a single order with `schema_version`, `work_order_id`, and a content hash. People, schedulers, and CI can author and store orders.
2. **Resolve before execution.** Specify everything that changes the run in the order or a policy it references by name and version. Resolve ambiguous draft references such as “latest” or a branch name before execution (§3.2). Hash and cite the resolved order.
3. **Reuse result fields.** Populate `coordinates.environment`, `coordinates.subject.configuration`, `procedure`, and `provenance`. Emit sibling results for conditions.
4. **Use the order as manifest.** List every planned case to distinguish lost results from unrequested work (result schema §5.1).
5. **Record availability.** Represent unreadable facts as `null` and unavailable probes as `skipped` with reason `probe-unavailable`. Omission means no attempt.

## 3. Work order

Each `benchx/work-order/0.1.0` order requires all four groups from runner §3. The table maps each input to its destination in the result.

| Field | Type | Req. | Group | Meaning | Lands in result as |
|---|---|---|---|---|---|
| `schema_version` | const | yes | — | `benchx/work-order/0.1.0` | — |
| `work_order_id` | URI or UUID | yes | — | Stable name for this order | `provenance.artifacts` (kind `work-order`, with sha256) |
| `state` | `draft` \| `resolved` | yes | — | Only `resolved` orders execute (§3.2) | — |
| `project` | token | no | what | Project in the store; omit for an ad hoc run (results are then thin) | `project` |
| `suites[]` | array | yes | what | `{adapter, suite, filter, include[], exclude[], parameters}` per harness suite; `filter` is a harness-native string, an alternative to `include`/`exclude` for adapters with only single-pattern selection | `coordinates.workload` via the adapter |
| `quantities[]` | array of names | yes | what | Quantities to collect, e.g. `wall-time`, `peak-rss` | `measurement.quantity` |
| `harness_verbosity` | integer | no | what | benchx extension: how much the harness itself is asked to say, 0 (absent) for nothing more; pyperf and asv `--verbose`, Google Benchmark `--v=N`; not part of the identity | `provenance.info.harness_verbosity` |
| `environment_variables` | string map | no | what | `{NAME: value}` set on the measured process, on top of what the runner inherited; a workload coordinate, not a machine fact — `OMP_NUM_THREADS=1` and `=10` are different, non-pooling variants | `coordinates.workload.parameters` |
| `workload_parameters` | map | no | what | Parameters passed to the runner or harness, never as environment variables; a name may not appear in both maps | `coordinates.workload.parameters` |
| `target` | one of 3 kinds | yes | at what | What code to measure (§3.1) | `source`, `revision`, dirty flags, tree ids |
| `benchmark` | object | no | at what | `{source, revision}` naming where the benchmark suite's own code lives, when different from `target` (§3.3, added here to close a gap) | top-level `benchmark.source`, `benchmark.revision` |
| `components[]` | array | no | at what | Pinned non-primary components `{name, role, source, revision}` | `coordinates.subject.components` |
| `build` | object | no | how | `{profile, type, compiler, flags[], options{}}`: the **declared** configuration of the prebuilt target, for facts the runner cannot read from it. Never an instruction to build | `coordinates.subject.configuration` |
| `precision` | object | yes | how | `{repetitions, calibration, warmup}`, spelled per Appendix B (`repetitions` a bare int or `{mode: fixed, levels[]}`; `calibration.mode`: `adaptive` + `minimum_sample_seconds`, or `fixed` + `n_iterations`; `warmup.mode`: `none`, `count` + `n_warmup`, or `time` + `seconds`) | intended: `protocol`; realized: `procedure` |
| `schedule` | object | no | how | `{kind: sequential \| alternating \| random, seed}` across sides | `protocol.schedule`; realized `procedure.slot` |
| `timeouts` | object | yes | how | `{case_s, order_s}`, both positive | exceeded: `censored` or `error` result |
| `environment_policy` | `{name, version}` | no | how | Named policy (§4); absent means the runner applies none and only records the environment system and condition measurements, the default `benchmark-environments.md`'s laptop scenario describes | policy identity in `coordinates.environment.identity` |
| `run_key` | token | yes | for whom | Groups this order with sibling orders in one comparison | `provenance.run_key` |
| `round` | integer | no | for whom | Position in an interleaved run; set by the run author | `procedure.round` |
| `labels` | string map | no | for whom | Caller labels, e.g. `{"env": "numpy-2.0"}` | `provenance.labels` |
| `requester` | `{kind, name}` | yes | for whom | `kind`: `scheduler` \| `ci` \| `workbench` \| `person` | `provenance.info.requester` |
| `reason` | string | no | for whom | Free text: why this run exists | `provenance.info.reason` |
| `plan[]` | array | resolved only | — | Every case × quantity the run will attempt | the run manifest (§6) |

### 3.1 Target kinds

| `target.kind` | Required fields | What the runner must verify |
|---|---|---|
| `working_tree` | `path`, `source.uri`; optional `source_dir` | Records HEAD, dirty state, and tree id as found at `source_dir` (default `path`); never cleans or checks out the tree |
| `build` | `path`, `source.uri`; optional `source_dir` | Build config and staleness vs. the tree at `source_dir`, when it differs from what the build itself records (`runner.md` open question 2) |
| `artifact` | `uri`, `sha256`, `source.uri`, `revision` | Checksum matches; `revision` is the artifact's declared source, taken on trust and flagged in `quality.warnings` |

Targets already exist. The runner never checks out, configures, or builds them. `source.uri` identifies the canonical repository. For revision, dirty state, and tree id, inspect `source_dir` if supplied, otherwise use the target's own information (e.g. `CMAKE_HOME_DIRECTORY`).

All kinds accept four optional declarations copied from the provider's `schemas/target-description/0.1.0` ([system decomposition](system-decomposition.md) §3.4).

| Field | Meaning | Lands in result as |
|---|---|---|
| `how_built` | what the user did to build the target: the commands, or the build script's name | `provenance.info.how_built` |
| `activation` | what the user ran to enter the target's environment: sourcing a script, loading modules, exporting library paths | `provenance.info.activation` |
| `shell` | the shell `activation` is written for, such as `bash` | `provenance.info.shell` |
| `provider` | `{name, version}` of the target provider that produced the description | `provenance.info.target_provider` |

The runner copies declarations verbatim without executing, verifying, or including them in identity. Omit absent, null, empty, or whitespace-only values. Keep secrets out of these fields because results may reach a shared store. Users activate before invoking benchx. The runner records the inherited environment (§5.3) alongside the declaration without preferring either (environment guide §3.2).

### 3.2 Draft and resolved orders

A **draft** can name branches, `include` globs, and unversioned policies. A **resolved** order pins full commit ids and policy versions and expands `plan`. Resolve as early as possible without changing fixed fields. Results cite the resolved order's hash (§7). Pass fully resolved orders through unchanged.

- **Requester.** The scheduler, CI job, or workbench fixes shared facts once per `run_key`, including commit ids, policy versions, precision defaults, and cases known without executing the target.
- **Runner.** Resolve local HEAD, dirty state, tree id, cases discoverable only by listing the prebuilt target, and enforced values. For each `plan` entry the runner expands, record the suite's `filter` or `include` pattern in `from` to distinguish it from a hand-authored entry. Save the resolved order as a provenance artifact before execution.
- **Refusal.** Reject unresolved shared fields, including branches and unversioned policies. Never infer them from a local clone (runner principle 1).

A laptop user can submit a loose `working_tree` draft. Fleet orders arrive pinned. Pass the destination (store URL or local file) at invocation so replay elsewhere cannot silently post to the original store.

### 3.3 Benchmark suite location (addendum)

A non-thin result requires `benchmark.source` and `benchmark.revision` alongside `provenance.benchmark_dirty` and `benchmark_tree` (result schema §§4.1, 5.2). The optional order field `benchmark` holds `{source, revision}`, pairing `sourceRef` with a bare revision key as in `target.kind: revision`.

- **With `benchmark`.** Read the revision from the specified checkout as for `target`, without fetching.
- **Without `benchmark`.** Assume a shared checkout. Reuse the subject's resolved source and revision for `benchmark.*`, along with its dirty flag and tree.
- **Suite file in another git repository.** Use that repository's source and HEAD revision and the file's blob id as tree. Mark it `clean` if it matches the file at HEAD.
- **Unversioned file.** Omit `benchmark.revision`. Use the directory's `file://` URI (`type: directory`), the file's git blob id (`git hash-object FILE`) as `provenance.benchmark_tree`, and `dirty` as `benchmark_dirty`. The hash excludes imports. Including the URI in identity ties history to that machine and folder.

The implementation discovers identity for source suites (pyperf) and treats built binaries (Google Benchmark) as part of the subject. It refuses conflicting `benchmark` declarations.

## 4. Environment policy

A `benchx/environment-policy/0.1.0` policy is a named, versioned list of rules. Each rule specifies a **check**, **tier**, parameters, and `on_fail` action. The tier determines behavior and field placement.

| Tier | Runner action | On failure | Lands in result as | Enters identity? |
|---|---|---|---|---|
| `enforce` | Sets the condition on the launched process before execution; never changes machine state | Refuse the order | `coordinates.environment.identity` (policy name + version + enforced values) | Yes |
| `verify` | Checks before, and optionally after, execution | `refuse` or `warn`, per rule | Value read in `environment.system`, or a condition measurement; failures in `quality.warnings` | No |
| `record` | Observes only | Never fails; unreadable = `null` or a `skipped` measurement | `environment.system` or condition measurements | No |

A new policy version changes environment identity and splits the series (runner §5).

### 4.1 Core check vocabulary

Core checks span CPUs and GPUs. Project-specific checks use a namespace such as `x-arrow.*` or `x-cupy.*` to extend the vocabulary without a schema change (runner question 1).

| Check | Parameters | Laptop policy | Tuned-node policy |
|---|---|---|---|
| `threads.max` | `n` | enforce | enforce |
| `cpu.affinity` | CPU set | — | enforce |
| `cpu.governor` | e.g. `performance` | record | verify, refuse |
| `cpu.boost` | on/off | record | verify off, refuse |
| `cpu.smt` | on/off | record | verify |
| `gpu.device` | index or UUID | enforce | enforce |
| `gpu.clocks-locked` | MHz | — | verify, refuse |
| `accel.sync` | `events` \| `device-sync` | enforce | enforce |
| `load.quiescent` | max 1-min load, window s | record | verify, refuse |
| `hardware.present` | CPU model pattern, GPU count, min RAM | verify, warn | verify, refuse |
| `tree.clean` | — | record | verify, refuse |
| `thermal.throttle` | counters to diff | record | verify, warn |
| `thermal.temperature` | sensors, sample interval s | record | record |

Among core checks, only `threads.max`, `cpu.affinity`, `gpu.device`, and `accel.sync` allow `enforce`. Operators set machine state, so governor, boost, SMT, and GPU clock locks allow only `verify` or `record`. Laptop policies mostly record. Tuned nodes mainly verify and enforce. Both use the same result format.

### 4.2 Refusal is still a result

To report refusal before measurement while accounting for every outcome (runner §6 and principle 5), emit one `error` per `plan` entry with `measurement.reason = "policy-unsatisfied-<check>"`.

## 5. Run context

The runner uses existing result fields. It defines conventions for environment identity and condition measurements.

### 5.1 Identity and revision

| Fact | Result field | If unknown |
|---|---|---|
| Subject commit | `revision.key` | Order refused; no measurement without a revision |
| Subject dirty state | `provenance.subject_dirty` | `unknown`, never `clean` by default |
| Subject tree hash | `provenance.subject_tree` | Omitted; comparators then treat it as not code-identical |
| Benchmark code dirty state / tree | `provenance.benchmark_dirty`, `benchmark_tree` | as above |
| Build configuration | `coordinates.subject.configuration` | `quality.warnings`: `build_config_unverified` |
| Runner software | `provenance.runner` `{name, version}` | never unknown |
| Resolved work order | `provenance.artifacts` (kind `work-order`, URI + sha256) | never unknown |

### 5.2 Environment identity: `benchx/env-identity/0.1.0`

This goes in `coordinates.environment` with `schema = "benchx/env-identity/0.1.0"`. A fact goes in `identity` when it names the machine, and in `system` otherwise; whether either splits history is the identity policy's choice (`benchmark-result-schema.md` §4.3).

- **identity:** `machine_id` (salted hash of `/etc/machine-id` or equivalent), `cpu.model`, `cpu.logical_cores`, `memory_bytes`, `gpus[] {model, memory_bytes}`, `os.family`, `virtualization` (`bare-metal` | `vm` | `container` | `wsl`), `policy` (`name@version`), `enforced{}` (the values actually applied)
- **system:** hostname, GPU UUIDs, BIOS/firmware strings, and the fields of §5.3

GPU UUIDs stay out of identity, because swapping a card of the same model shouldn't split history. The device each result used goes in `coordinates.resource_selection`.

### 5.3 System and condition measurements

**System facts** describe fixed properties of an attempt (result schema §4.2). Group them in `coordinates.environment.system` on every result. Use `null` for failed reads and omit unattempted fields.

| Field | Typical source (Linux) |
|---|---|
| `os.kernel`, `os.release` | `uname`, `/etc/os-release` |
| `libc.name`, `libc.version` | `ldd --version`, `gnu_get_libc_version` |
| `cpu.microcode` | `/proc/cpuinfo` |
| `cpu.governor`, `cpu.boost`, `cpu.smt` | cpufreq and SMT sysfs |
| `gpu.driver`, `gpu.uuids`, `gpu.clocks_locked_mhz` | NVML or the vendor equivalent |
| `container.image_digest` | runtime |
| `runtime.*` | the interpreter or VM the harness runs on |
| `process.environment`, `process.cgroup` | the launched process, allowlisted (`benchmark-environments.md` §3.1) |

**Condition measurements** are states the machine passes through. Each is a sibling result for its own quantity, sharing the measurand's `attempt_key`, with the probe and how it was read in `protocol.probe` (`benchmark-result-schema.md` §4.4). A probe that cannot read on this machine yields status `skipped` with reason `probe-unavailable`.

| Quantity | Unit | Typical source (Linux) | `probe.sampling.mode` |
|---|---|---|---|
| `cpu-frequency` | `MHz` | cpufreq sysfs | `before-attempt`, `interval` |
| `load-average` | `1` | `/proc/loadavg` | `before-attempt`, `after-attempt` |
| `cpu-temperature`, `gpu-temperature` | `Cel` | hwmon or thermal zones; NVML for GPUs | `interval` |
| `throttle-events` | `1` | throttle counters, after minus before; NVML throttle reasons | `delta` |

Throttle evidence is recorded separately from temperature. It's the signal that can explain a slower result, and it's available on some machines that don't expose temperature.

## 6. Outcome statuses

Every planned entry yields exactly one result with one of five statuses and its id in `provenance.info.plan_entry`. A missing planned result means the runner died and the run was **lost**. An explicit skip still produces a result.

| Runner outcome | Stage | `measurement.status` | `measurement.reason` | Extra evidence |
|---|---|---|---|---|
| All requested repetitions completed | execute | `success` | — | — |
| Some repetitions failed or were cut short | execute | `partial` | `repetitions-incomplete` | `procedure.completed_repetitions` |
| Case exceeded `timeouts.case_s`, time quantity | execute | `censored` | `timeout-case` | constraint `lower_bound` = `case_s`, `cause` = `timeout` |
| Case exceeded `timeouts.case_s`, other quantity | execute | `error` | `timeout-case` | — |
| Harness explicitly skipped the case | execute | `skipped` | harness's own reason | — |
| Harness crashed mid-suite (remaining entries) | execute | `error` | `harness-crashed` | log in `provenance.artifacts` |
| Adapter could not translate output | emit | `error` | `adapter-error` | raw output as artifact |
| Target missing or not identifiable (no build directory, checksum mismatch) | identify target | `error` (every entry) | `target-unavailable` | detail in `provenance.info` |
| Policy check failed with `refuse` | prepare | `error` (every entry) | `policy-unsatisfied-<check>` | value read in `environment.system`, or the condition measurement |
| `timeouts.order_s` exceeded (unstarted entries) | any | `error` | `timeout-order` | — |
| Policy check failed with `warn` | prepare / after | unchanged | — | `quality.warnings` entry |
| Runner process killed | any | no result | — | resolved order shows the gap |

**Reason format.** Choose a code from the closed list so dashboards can group failures by prefix. `measurement.reason` must match `^[a-z0-9]+([.-][a-z0-9]+)*$` (`schemas/measurement-result/0.1.0/schema.json`), as in the [adapter's](harness-adapter.md) `harness.no-output`. Join words and optional details with hyphens. Thus `policy-unsatisfied-<check>` requires a compatible `<check>` name such as `gpu.clocks-locked`. The schema allows `.` and `-` between lowercase alphanumeric segments, excluding `:`.

Hyphens alone cannot tell an automated reader where a multiword code ends without the code list. An alternative would keep `policy-unsatisfied` in `reason` and place the check beside `constraint` or in `provenance.info`. This would require a result schema change and remains open.

## 7. Versioning and hashing

All three schemas use the same scheme as `schemas/measurement-result/0.1.0`: semver in a directory path, with JSON Schema 2020-12 files and examples beside them.

| Schema | Path | Hash used for |
|---|---|---|
| Work order | `schemas/work-order/0.1.0/` | citing the resolved order from results |
| Environment policy | `schemas/environment-policy/0.1.0/` | detecting a policy edited without a version bump |
| Env identity | `schemas/env-identity/0.1.0/` | referenced by `coordinates.environment.schema_version` |
| Identity policy | `schemas/identity-policy/0.1.0/` | `identity_schema` names the policy and enters `comparison_fingerprint` (`benchmark-result-schema.md` §4.3) |

Orders and policies are hashed the same way the result schema hashes its fingerprints:

```text
work_order_sha256 = SHA-256("benchx-work-order-v1\0" + JCS(resolved_order))
policy_sha256     = SHA-256("benchx-env-policy-v1\0" + JCS(policy))
```

- Hash only resolved orders. Drafts have no stable meaning.
- Bind each policy `(name, version)` to one hash. The store rejects a different body under the same pair, enforcing a series split on policy changes.
- Refuse unknown major `schema_version` values. Minor versions may add only optional fields. Older runners must refuse unknown fields unless explicitly listed as `ignorable`, since ignoring precision or policy can misrepresent a run.

## 8. Worked example: Arrow on a laptop

A contributor measures an uncommitted Parquet change on a WSL2 laptop: the local story from `docs/user_stories/apache-arrow-local-benchmarking.md`, using the names from `schemas/measurement-result/0.1.0/examples/arrow.json`.

**Resolved work order**

```json
{
  "schema_version": "benchx/work-order/0.1.0",
  "work_order_id": "urn:uuid:6f1c2b7e-3d4a-4e8b-9a51-0c2d7e9f4b13",
  "state": "resolved",
  "project": "arrow",
  "suites": [{"adapter": "google-benchmark", "suite": "parquet-read",
              "include": ["parquet-read/snappy"], "parameters": {}}],
  "quantities": ["wall-time"],
  "target": {"kind": "working_tree", "path": "~/arrow",
             "source": {"uri": "https://github.com/apache/arrow", "type": "git"}},
  "build": {"profile": "ninja-release", "type": "release", "compiler": "clang-18"},
  "precision": {"repetitions": 5, "min_time_s": 0.01, "warmups": 1},
  "timeouts": {"case_s": 60, "order_s": 1800},
  "environment_policy": {"name": "laptop-default", "version": "1.0.0"},
  "run_key": "local:parquet-snappy-2026-09-23",
  "round": 1,
  "labels": {"side": "contender"},
  "requester": {"kind": "workbench", "name": "local"},
  "reason": "check snappy decode change before opening PR",
  "plan": [{"id": "p0", "case": "parquet-read/snappy", "quantity": "wall-time"}]
}
```

**Runner-owned fields of the resulting `success` result** (everything else comes from the adapter)

```json
{
  "revision": {"key": "02addad7a1f3ce7d6de6a6230ec4c17828cb8f52"},
  "coordinates": {
    "subject": {"configuration": {"build_type": "release", "compiler": "clang-18"}},
    "environment": {
      "schema_version": "benchx/env-identity/0.1.0",
      "identity": {"machine_id": "sha256:3e1f...", "cpu": {"model": "Intel Core i7-1260P", "logical_cores": 16},
                   "memory_bytes": 17179869184, "os": {"family": "linux"}, "virtualization": "wsl",
                   "policy": "laptop-default@1.0.0", "enforced": {"threads.max": 1}},
      "system": {"os": {"kernel": "6.6.87.2-microsoft-standard-WSL2"}, "cpu": {"governor": null}}
    }
  },
  "provenance": {
    "run_key": "local:parquet-snappy-2026-09-23",
    "labels": {"side": "contender"},
    "subject_dirty": "dirty",
    "subject_tree": "9fceb02d0ae598e95dc970b74767f19372d61af8",
    "runner": {"name": "benchx-runner", "version": "0.1.0"},
    "artifacts": [{"kind": "work-order", "media_type": "application/json",
                   "schema": "benchx/work-order/0.1.0",
                   "uri": "file:///home/me/.benchx/orders/6f1c2b7e.json", "sha256": "..."}],
    "info": {"plan_entry": "p0", "requester": "workbench:local",
             "reason": "check snappy decode change before opening PR"}
  }
}
```

The runner also emits sibling results under the same `attempt_key`: `load-average` with one observation of `0.42` (`before-attempt`), and `cpu-temperature` and `throttle-events` with status `skipped` and reason `probe-unavailable`. WSL2 exposes no governor, temperature, or throttle counters, so the governor fact is `null` and the two probes are skipped. The dirty tree makes any comparison using this result local-only (`benchmark-result-schema.md` §5.5).

## 9. Open questions

1. **Multi-node benchmarks.** Should a future order name `target.nodes[]` and a coordinator, or should the harness coordinate behind one runner?
2. **Manifest storage.** Should the store-unaware runner upload resolved orders with results, or should the scheduler or workbench retain them?
3. **Failure before planning.** If listing or identification fails before `plan` exists (§3.2), should one order-level `target-unavailable` result represent it? Which workload coordinates would apply?
4. **Sampling overhead.** Which default interval (e.g. 1 s) and core placement minimize temperature and frequency probe interference? May policy disable sampling?
5. **Delivery.** Should CI or other deployments put the destination in the order instead of passing it at invocation?
6. **Refusals.** Keep per-entry errors (§4.2) or report only to the requester (runner §6)?
