"""The pyperf adapter (harness-adapter.md §6.8), against real pyperf where it matters.

Fast tests translate captured native output; the end-to-end ones run pyperf 2
processes × 2 values with a fixed loop count, so they take about a second each.
"""

import copy
import json
import os
import re
import stat
import sys
import textwrap
import warnings
from pathlib import Path

import pytest

pytest.importorskip("pyperf")

from benchx import core, runner, snapshot
from benchx.adapters import pyperf as adapter
from benchx.store import Store
from conftest import SOURCE_URI, order, requires_pyarrow, warnings_of

FIXTURES = Path(__file__).parent / "fixtures"
PRECISION = {
    "repetitions": {"mode": "fixed", "levels": [{"unit": "process", "n": 2}, {"unit": "value", "n": 2}]},
    "calibration": {"mode": "fixed", "n_iterations": 50},
    "warmup": {"mode": "count", "n_warmup": 1},
}
MODULE = textwrap.dedent("""
    import os, time

    def f():
        sum(range(100))

    def needs_openblas():
        if "OPENBLAS_NUM_THREADS" not in os.environ:
            raise RuntimeError("OPENBLAS_NUM_THREADS is missing")

    def boom():
        raise ValueError("boom")

    def _private():
        pass
""")


def results(directory: Path) -> list[dict]:
    """The measurands in `directory`, without the runner's load-average siblings."""
    docs = [json.loads(p.read_text()) for p in sorted(directory.glob("*.json")) if not p.name.startswith("workorder-")]
    return [d for d in docs if d["measurement"].get("kind") != "condition"]


def outcome(doc) -> dict:
    return {k: v for k, v in doc["measurement"].items() if k != "quantity"}


@pytest.fixture
def tree(tmp):
    path = tmp / "tree"
    path.mkdir()
    (path / "mod.py").write_text(MODULE)
    return path


def pyperf_order(tree, run_key, case_filter="^f$", **extra):
    document = order(tree, None, run_key, **extra)
    document["target"] = {
        "kind": "working_tree",
        "path": str(tree),
        "source_dir": str(tree),
        "source": {"uri": SOURCE_URI, "type": "git"},
    }
    document["suites"] = [{"adapter": "pyperf", "suite": "mod.py", "filter": case_filter}]
    document["precision"] = copy.deepcopy(PRECISION)
    return document


def run_order(tmp, document, name):
    path = tmp / f"{name}.json"
    path.write_text(json.dumps(document))
    runner.run(path, tmp / name)
    return results(tmp / name)


# --- the driving half, end to end -------------------------------------------------


def test_end_to_end_result(tmp, tree):
    docs = run_order(tmp, pyperf_order(tree, "e2e"), "e2e")
    assert [d["coordinates"]["workload"]["name"] for d in docs] == ["f"]
    doc = docs[0]
    assert core.check(doc, "measurement-result") == []
    measurement = doc["measurement"]
    assert measurement["status"] == "success"
    observations = measurement["observations"]
    assert [o["group"] for o in observations] == ["0", "0", "1", "1"]  # one group per worker process
    assert [o["ordinal"] for o in observations] == [0, 1, 2, 3]
    assert doc["procedure"]["inner_iterations"] == 50
    assert doc["procedure"]["attempted_repetitions"] == doc["procedure"]["completed_repetitions"] == 4
    assert doc["procedure"]["warmups_performed"] == 2  # one per worker, dropped
    assert doc["procedure"]["repetition_levels"] == [
        {"unit": "process", "attempted": 2, "completed": 2},
        {"unit": "value", "attempted": 4, "completed": 4},
    ]
    protocol = doc["coordinates"]["protocol"]
    assert protocol["repetitions"]["levels"] == PRECISION["repetitions"]["levels"]
    assert protocol["environment"] == "inherit-all"
    assert protocol["harness"]["name"] == "pyperf"
    assert protocol["synchronization"] == "none" and "meter" not in protocol
    assert protocol["timer"] == "perf_counter"
    assert doc["producer"]["mapping_version"] == "pyperf-to-benchx/v2"
    assert doc["coordinates"]["environment"]["system"]["runtime"]["python"]
    kinds = {a["kind"] for a in doc["provenance"]["artifacts"]}
    assert {"native-output", "stdout", "stderr", "driver", "worker-environment"} <= kinds
    assert warnings_of(doc) == []  # the workers had the environment the manager passed
    assert "summaries" not in measurement  # pyperf's file stores none


def test_default_cases_are_bench_prefixed_functions(tmp, tree):
    (tree / "mod.py").write_text(
        "def bench_a():\n    pass\n\ndef benchmark_b():\n    pass\n\ndef helper():\n    pass\n"
    )
    docs = run_order(
        tmp,
        pyperf_order(tree, "default-cases", case_filter=None) | {"suites": [{"adapter": "pyperf", "suite": "mod.py"}]},
        "default-cases",
    )
    assert sorted(d["coordinates"]["workload"]["name"] for d in docs) == ["bench_a", "benchmark_b"]


@pytest.mark.parametrize(
    "case_filter, message",
    [
        ("^nosuchfunction$", "filter '^nosuchfunction$' selects no case in mod.py"),
        (None, "no case to run in mod.py"),  # none of the module's functions is named bench_* or benchmark_*
    ],
)
def test_a_plan_with_no_case_is_refused(tmp, tree, case_filter, message):
    document = pyperf_order(tree, "no-case", case_filter=case_filter)
    if case_filter is None:
        del document["suites"][0]["filter"]
    path = tmp / "o.json"
    path.write_text(json.dumps(document))
    with pytest.raises(runner.Refused, match=re.escape(message)):
        runner.run(path, tmp / "out")
    assert results(tmp / "out") == []


PARAM_MODULE = textwrap.dedent("""
    from pathlib import Path

    def bench_sort(n, key):
        Path({seen!r}, f"{{n}}-{{key}}").touch()  # which combinations ran, and with which arguments
        sorted(range(n))

    bench_sort.params = ([10, 100], ["a", "b"])
    bench_sort.param_names = ["n", "key"]

    def bench_plain():
        sum(range(10))

    def helper():
        pass

    helper.params = 5  # not a benchmark, and not a params list: nobody asks
""")
COMBINATIONS = [("bench_sort", {"n": n, "key": key}) for n in ("10", "100") for key in ("'a'", "'b'")]


@pytest.fixture
def param_tree(tmp, tree):
    (tmp / "seen").mkdir()
    (tree / "mod.py").write_text(PARAM_MODULE.format(seen=str(tmp / "seen")))
    return tree


def planned(tree, case_filter):
    """list_cases and the workload of each case, for a filter."""
    env = dict(os.environ)
    runnable = adapter.locate(tree, "mod.py", env)
    cases = adapter.list_cases(runnable, case_filter, env)
    return [(case, *adapter.workload(case, runnable)) for case in cases]


def test_a_function_with_params_is_one_case_per_combination(param_tree):
    assert planned(param_tree, "bench_sort") == [
        (f"bench_sort-{i}", name, parameters) for i, (name, parameters) in enumerate(COMBINATIONS)
    ]
    # With no filter the cases are the bench_* functions, helper (no prefix) and its odd `params` excluded.
    assert [case for case, _, _ in planned(param_tree, None)] == [
        "bench_plain",
        "bench_sort-0",
        "bench_sort-1",
        "bench_sort-2",
        "bench_sort-3",
    ]
    assert planned(param_tree, "bench_plain") == [("bench_plain", "bench_plain", {})]


def test_a_filter_is_searched_in_the_function_and_its_arguments(param_tree):
    assert [case for case, _, _ in planned(param_tree, r"bench_sort\(100, 'a'\)")] == ["bench_sort-2"]
    assert [case for case, _, _ in planned(param_tree, r"\(10, ")] == ["bench_sort-0", "bench_sort-1"]
    assert [case for case, _, _ in planned(param_tree, r"^(bench_sort)(\(.*\))?$")] == [
        f"bench_sort-{i}" for i in range(4)
    ]  # what `bx bench mod.py bench_sort` asks for


def test_a_filter_that_matches_a_name_but_no_arguments_is_refused_with_a_hint(param_tree):
    with pytest.raises(adapter.Unsupported) as refused:
        planned(param_tree, "bench_sort$")
    message = str(refused.value.problems[0])
    assert message.startswith("filter 'bench_sort$' selects no case in mod.py\n")
    assert "\n  similar: bench_sort" in message
    assert "the filter matches the name of a parametrized benchmark (bench_sort) but not its arguments" in message


def test_a_refusal_says_how_the_arguments_of_a_case_are_searched(param_tree):
    """Arguments in the wrong order: the filter names the function, so the note gives the order
    of `param_names` and a case as it is searched."""
    with pytest.raises(adapter.Unsupported) as refused:
        planned(param_tree, r"bench_sort\('a', 10\)")
    message = str(refused.value.problems[0])
    assert "the filter matches the name of a parametrized benchmark (bench_sort) but not its arguments" in message
    assert message.splitlines()[3:6] == ["    bench_sort(n, key)", "  for example:", "    bench_sort(10, 'a')"]
    assert message.index("not its arguments") < message.index("similar:")  # the hint comes before the list


def test_a_filter_with_no_name_in_it_gets_no_note_about_arguments(param_tree):
    with pytest.raises(adapter.Unsupported) as refused:
        planned(param_tree, r"\(7, ")
    assert "not its arguments" not in str(refused.value.problems[0])


def test_the_driver_of_a_case_gives_python_nothing_to_warn_about(tmp, param_tree):
    """The driver is a script of its own, run once per worker. It has `if <index> is not None:` for a
    parametrized case, and Python warns about `is not` with a literal: a SyntaxWarning on the
    stderr of every worker, which a failing case's message was once taken from."""
    run_order(tmp, pyperf_order(param_tree, "quiet", case_filter="bench_sort|bench_plain"), "quiet")
    drivers = sorted((tmp / "quiet").rglob("*.driver.py"))
    assert len(drivers) == 5  # four combinations and a function without parameters
    for driver in drivers:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            compile(driver.read_text(), str(driver), "exec")


def test_params_that_cannot_be_read_matter_only_to_the_function_that_has_them(param_tree):
    with pytest.raises(adapter.Unsupported, match="cannot read the params of helper in mod.py: TypeError"):
        planned(param_tree, "helper")


def test_a_refusal_names_a_suite_that_lives_outside_the_target(tmp, tree):
    (tmp / "elsewhere").mkdir()
    (tmp / "elsewhere" / "m.py").write_text("def bench_a():\n    pass\n")
    env = dict(os.environ)
    runnable = adapter.locate(tree, str(tmp / "elsewhere" / "m.py"), env)
    with pytest.raises(adapter.Unsupported, match=re.escape(f"selects no case in {tmp / 'elsewhere' / 'm.py'}")):
        adapter.list_cases(runnable, "nosuch", env)


def test_each_combination_runs_with_its_own_arguments(tmp, param_tree):
    docs = run_order(tmp, pyperf_order(param_tree, "params", case_filter="bench_sort"), "params")
    assert sorted(
        (d["coordinates"]["workload"]["name"], json.dumps(d["coordinates"]["workload"]["parameters"], sort_keys=True))
        for d in docs
    ) == sorted((name, json.dumps(parameters, sort_keys=True)) for name, parameters in COMBINATIONS)
    assert {d["measurement"]["status"] for d in docs} == {"success"}
    # The function gets the values themselves (the string `a`, the int 10); the result records their repr().
    assert sorted(p.name for p in (tmp / "seen").iterdir()) == ["10-a", "10-b", "100-a", "100-b"]
    assert {"driver", "params-helper"} <= {a["kind"] for a in docs[0]["provenance"]["artifacts"]}


def test_an_environment_variable_named_like_a_parameter_is_refused(tmp, param_tree):
    document = pyperf_order(param_tree, "clash", case_filter="bench_sort")
    document["environment_variables"] = {"n": "1"}
    path = tmp / "o.json"
    path.write_text(json.dumps(document))
    with pytest.raises(runner.Refused, match="environment variables named like workload parameters: n;"):
        runner.run(path, tmp / "out")
    assert results(tmp / "out") == []


def test_environment_passes_through_to_the_workers(tmp, tree):
    """The function fails if OPENBLAS_NUM_THREADS is missing; with it set the run succeeds."""
    document = pyperf_order(tree, "env-pass", case_filter="^needs_openblas$")
    missing = run_order(tmp, document, "env-missing")
    assert outcome(missing[0]) == {"status": "error", "reason": "harness.error"}
    assert "OPENBLAS_NUM_THREADS is missing" in missing[0]["provenance"]["info"]["message"]

    document["environment_variables"] = {"OPENBLAS_NUM_THREADS": "1"}
    document["run_key"] = "env-pass-set"
    docs = run_order(tmp, document, "env-set")
    doc = docs[0]
    assert doc["measurement"]["status"] == "success"
    assert doc["coordinates"]["environment"]["system"]["process"]["environment"]["OPENBLAS_NUM_THREADS"] == "1"
    artifact = next(a for a in doc["provenance"]["artifacts"] if a["kind"] == "worker-environment")
    captured = json.loads(Path(artifact["uri"].removeprefix("file://")).read_text())
    assert captured["OPENBLAS_NUM_THREADS"] == "1"
    assert warnings_of(doc) == []


NAMES = snapshot.env_allowlist({}, adapter.ENV_ALLOWLIST)


def test_the_worker_environment_artifact_holds_only_allowlisted_names(tmp, tree):
    env = {"OPENBLAS_NUM_THREADS": "1", "PYTHONHASHSEED": "0", "MY_CI_TOKEN": "hunter2"}
    _, _, run = _case_run(tmp, tree, None, "f", env=env)
    kind, _, path = next(a for a in run["artifacts"] if a[0] == "worker-environment")
    assert "hunter2" not in path.read_text()
    assert run["worker_env"]["OPENBLAS_NUM_THREADS"] == "1" and run["worker_env"]["PYTHONHASHSEED"] == "0"
    assert "MY_CI_TOKEN" not in run["worker_env"]
    assert adapter.observed_environment(run, "f", NAMES)[1] == []  # the digest still covers everything


def test_a_project_name_reaches_the_worker_capture(tmp, tree):
    env = {"BENCHX_ENV_ALLOWLIST": "MY_FLAG", "MY_FLAG": "on"}
    _, _, run = _case_run(tmp, tree, None, "f", env=env)
    assert run["worker_env"]["MY_FLAG"] == "on"


def _case_run(tmp, tree, flags, case, env=None):
    env = {**os.environ, **(env or {})}
    runnable = adapter.locate(tree, "mod.py", env)
    applied, invocation = adapter.protocol(PRECISION)
    if flags is not None:
        invocation = {**invocation, "flags": flags}
    native = tmp / "case" / "0000.native.json"
    native.parent.mkdir(exist_ok=True)
    return runnable, env, adapter.run_case(runnable, case, invocation, env, 60, native)


def test_scrubbing_is_real_without_copy_env(tmp, tree):
    """The negative case: pyperf alone scrubs the environment, so the test above would catch it."""
    _, invocation = adapter.protocol(PRECISION)
    without = [f for f in invocation["flags"] if f != "--copy-env"]
    _, _, run = _case_run(tmp, tree, without, "needs_openblas", env={"OPENBLAS_NUM_THREADS": "1"})
    assert run["exit_status"] != 0 and run["native"] is None
    assert "OPENBLAS_NUM_THREADS is missing" in run["stderr"]


def test_scrubbed_workers_are_reported_as_env_mismatch(tmp, tree):
    _, invocation = adapter.protocol(PRECISION)
    without = [f for f in invocation["flags"] if f != "--copy-env"]
    _, _, run = _case_run(tmp, tree, without, "f")
    assert run["native"] is not None
    facts, warnings = adapter.observed_environment(run, "f", NAMES)
    assert warnings == ["env-mismatch"]
    assert facts["process"]["environment"] is not None  # what the workers had, however little


def test_digest_mismatch_with_a_fake_native_file(tmp, tree):
    _, _, run = _case_run(tmp, tree, None, "f")
    assert adapter.observed_environment(run, "f", NAMES)[1] == []
    tampered = copy.deepcopy(run)
    tampered["native"]["metadata"][adapter.ENV_DIGEST_KEY] = "0" * 64
    assert adapter.observed_environment(tampered, "f", NAMES)[1] == ["env-mismatch"]
    missing = copy.deepcopy(run)
    del missing["native"]["metadata"][adapter.ENV_DIGEST_KEY]
    assert adapter.observed_environment(missing, "f", NAMES)[1] == ["env-mismatch"]
    uncaptured = dict(run, worker_env=None)
    facts, warnings = adapter.observed_environment(uncaptured, "f", NAMES)
    # nothing substituted: null, which matches nothing (schema §4.3)
    assert warnings == ["env-capture-missing"] and facts["process"]["environment"] is None


def test_driver_digest_matches_the_adapters(tmp, tree):
    _, env, run = _case_run(tmp, tree, None, "f")
    digests = {
        md.get(adapter.ENV_DIGEST_KEY)
        for md in [run["native"]["metadata"], *(r["metadata"] for r in run["native"]["benchmarks"][0]["runs"])]
        if adapter.ENV_DIGEST_KEY in md
    }
    assert digests == {adapter.env_digest(env)} == {run["passed_env_digest"]}  # over the whole environment
    assert adapter.env_digest(run["worker_env"]) != adapter.env_digest(env)  # the capture is filtered


def test_environment_variables_make_distinct_workload_variants(tmp, tree):
    keys = set()
    for threads in ("1", "10"):
        document = pyperf_order(tree, f"variants-{threads}", case_filter="^needs_openblas$")
        document["environment_variables"] = {"OPENBLAS_NUM_THREADS": threads}
        doc = run_order(tmp, document, f"variants-{threads}")[0]
        keys.add(json.dumps(doc["coordinates"]["workload"], sort_keys=True))
    assert len(keys) == 2


def test_import_time_is_not_measured(tmp, tree):
    (tree / "mod.py").write_text("import time\ntime.sleep(1.0)\n\ndef slow_import():\n    time.sleep(0.01)\n")
    doc = run_order(tmp, pyperf_order(tree, "startup", case_filter="slow_import"), "startup")[0]
    values = [o["value"] for o in doc["measurement"]["observations"]]
    assert all(0.009 < v < 0.1 for v in values), values  # loops=50 is per-loop, already divided


def test_a_failing_function_is_an_error_result_with_stderr(tmp, tree):
    doc = run_order(tmp, pyperf_order(tree, "boom", case_filter="^boom$"), "boom")[0]
    assert outcome(doc) == {"status": "error", "reason": "harness.error"}
    assert "ValueError: boom" in doc["provenance"]["info"]["message"]
    stderr = next(a for a in doc["provenance"]["artifacts"] if a["kind"] == "stderr")
    assert "ValueError: boom" in Path(stderr["uri"].removeprefix("file://")).read_text()
    assert not any(a["kind"] == "native-output" for a in doc["provenance"]["artifacts"])


def test_timeout_kills_the_workers_too(tmp, tree):
    (tree / "mod.py").write_text("import time\n\ndef slow():\n    time.sleep(30)\n")
    document = pyperf_order(tree, "timeout", case_filter="slow", timeout_seconds=3)
    doc = run_order(tmp, document, "timeout")[0]
    assert outcome(doc) == {"status": "error", "reason": "timeout"}
    alive = [p for p in Path("/proc").glob("[0-9]*/cmdline") if str(tree).encode() in _read(p)]
    assert alive == []  # no orphaned workers


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError:  # the process exited while we looked
        return b""


def _fake_python(directory: Path, body: str) -> dict:
    directory.mkdir(exist_ok=True)
    script = directory / "python"
    script.write_text(f"#!/bin/sh\n{body}\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return {"PATH": f"{directory}{os.pathsep}{os.environ['PATH']}"}


def test_python_comes_from_the_childs_path_not_sys_executable(tmp, tree, monkeypatch):
    log = tmp / "python.log"
    path = _fake_python(tmp / "fakebin", f'echo "$@" >> {log}\nexec {sys.executable} "$@"')
    monkeypatch.setenv("PATH", path["PATH"])
    doc = run_order(tmp, pyperf_order(tree, "which-python"), "which-python")[0]
    assert doc["measurement"]["status"] == "success"
    assert log.exists() and "driver.py" in log.read_text()


def test_pyperf_must_be_importable_or_the_order_is_refused(tmp, tree, monkeypatch):
    path = _fake_python(
        tmp / "nopyperf",
        f'case "$*" in *"import pyperf"*) echo "No module named pyperf" >&2; exit 1;; esac\nexec {sys.executable} "$@"',
    )
    monkeypatch.setenv("PATH", path["PATH"])
    file = tmp / "o.json"
    file.write_text(json.dumps(pyperf_order(tree, "no-pyperf")))
    with pytest.raises(runner.Refused, match="pyperf is not importable"):
        runner.run(file, tmp / "no-pyperf")
    assert not (tmp / "no-pyperf").exists() or not list((tmp / "no-pyperf").glob("*.json"))


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda o: o.update(quantities=["cpu-time"]), "quantities"),
        (lambda o: o["precision"].update(repetitions=5), "two levels"),
        (lambda o: o["precision"].update(warmup={"mode": "time", "seconds": 1}), "count-based"),
        (
            lambda o: o["precision"].update(repetitions={"mode": "fixed", "levels": [{"unit": "repetition", "n": 3}]}),
            "'process' and 'value'",
        ),
        (lambda o: o["suites"][0].update(suite="missing.py"), "not found"),
    ],
)
def test_refusals(tmp, tree, change, message):
    document = pyperf_order(tree, "refused")
    change(document)
    file = tmp / "o.json"
    file.write_text(json.dumps(document))
    with pytest.raises(runner.Refused, match=message):
        runner.run(file, tmp / "refused")


def test_an_unimportable_module_is_refused_with_the_reason(tmp, tree):
    (tree / "mod.py").write_text("import not_a_module_anywhere\n")
    file = tmp / "o.json"
    file.write_text(json.dumps(pyperf_order(tree, "bad-import")))
    with pytest.raises(runner.Refused, match="not_a_module_anywhere"):
        runner.run(file, tmp / "bad-import")


# --- the translating half, on captured native output -------------------------------


def _translate(native, attempted=4, exit_status=0, **run):
    record = {"exit_status": exit_status, "timed_out": False, "stdout": "", "stderr": "", "native": native, **run}
    return adapter.translate("f", ["wall-time"], record, attempted)[0]


def test_translating_captured_output():
    native = json.loads((FIXTURES / "pyperf-native.json").read_text())
    out = _translate(native)
    assert out["measurement"]["status"] == "success"
    assert [o["group"] for o in out["measurement"]["observations"]] == ["0", "0", "1", "1"]
    assert out["procedure"] == {
        "attempted_repetitions": 4,
        "completed_repetitions": 4,
        "inner_iterations": 50,
        "warmups_performed": 2,
    }
    system, info = adapter.context_facts(native)
    assert info["library_version"] == "2.10.0" and "config" in system["cpu"] and system["runtime"]["python"]
    assert adapter.harness(info) == {"name": "pyperf", "version": "2.10.0"}


def test_timing_uses_effective_metadata_from_measured_workers_only():
    native = json.loads((FIXTURES / "pyperf-calibrated.json").read_text())
    benchmark = native["benchmarks"][0]
    benchmark["metadata"] = {"benchx_synchronization": "per-call", "benchx_meter": "lab:wait"}
    for worker in benchmark["runs"]:
        if worker.get("values"):
            worker["metadata"]["benchx_timer"] = "lab.elapsed"
        else:
            worker["metadata"]["benchx_synchronization"] = "invalid"
    before = copy.deepcopy(native)
    applied = {"timer": "perf_counter", "gc": "enabled"}
    protocol = adapter.case_protocol(applied, {"native": native, "benchmark_version": "v"}, "f")
    assert protocol == {
        "timer": "lab.elapsed",
        "gc": "enabled",
        "synchronization": "per-call",
        "meter": "lab:wait",
        "pyperf": {"benchmark_version": "v"},
    }
    out = _translate(native)
    assert [o["value"] for o in out["measurement"]["observations"]] == [
        v for worker in benchmark["runs"] for v in worker.get("values", [])
    ]
    assert native == before and applied == {"timer": "perf_counter", "gc": "enabled"}


@pytest.mark.parametrize(
    "fields, message",
    [
        ({}, "benchx_synchronization"),
        ({"benchx_synchronization": ["none"]}, "benchx_synchronization"),
        ({"benchx_synchronization": "per-batch"}, "benchx_synchronization"),
        ({"benchx_synchronization": "none", "benchx_timer": " "}, "benchx_timer"),
        ({"benchx_synchronization": "none", "benchx_timer": 12}, "benchx_timer"),
        ({"benchx_synchronization": "none", "benchx_meter": None}, "benchx_meter"),
        ({"benchx_synchronization": "per-call"}, "benchx_meter"),
        ({"benchx_synchronization": "per-call", "benchx_meter": " "}, "benchx_meter"),
        ({"benchx_synchronization": "per-call", "benchx_meter": {}}, "benchx_meter"),
    ],
)
def test_malformed_timing_cannot_be_a_new_success(fields, message):
    native = json.loads((FIXTURES / "pyperf-native.json").read_text())
    del native["metadata"]["benchx_synchronization"]
    native["metadata"].update(fields)
    out = _translate(native)
    assert out["measurement"] == {"status": "error", "reason": "adapter.mapping-failed"}
    assert message in out["info"]["message"]
    assert adapter.case_protocol({}, {"native": native}, "f") == {}
    assert _translate(native, timed_out=True)["measurement"]["reason"] == "timeout"


@pytest.mark.parametrize(
    "first, second",
    [
        ({}, {"benchx_timer": "time.monotonic"}),
        ({}, {"benchx_synchronization": "per-call", "benchx_meter": "lab:other"}),
        (
            {"benchx_synchronization": "per-call", "benchx_meter": "lab:one"},
            {"benchx_synchronization": "per-call", "benchx_meter": "lab:two"},
        ),
    ],
)
def test_inconsistent_workers_do_not_describe_the_case(first, second):
    native = json.loads((FIXTURES / "pyperf-native.json").read_text())
    for worker, fields in zip(native["benchmarks"][0]["runs"], [first, second]):
        worker["metadata"].update(fields)
    out = _translate(native)
    assert out["measurement"] == {"status": "error", "reason": "adapter.mapping-failed"}
    assert "workers disagree" in out["info"]["message"]
    assert adapter.case_protocol({}, {"native": native}, "f") == {}


def test_only_calibration_or_a_timeout_does_not_establish_a_frequency():
    native = json.loads((FIXTURES / "pyperf-native.json").read_text())
    assert adapter.case_protocol({}, {"native": native, "timed_out": True}, "f") == {}
    native["benchmarks"][0]["runs"] = [{"warmups": [[1, 0.1]]}]
    assert adapter.case_protocol({}, {"native": native}, "f") == {}
    assert _translate(native)["measurement"]["reason"] == "harness.no-output"


@pytest.mark.parametrize("suffix", ["jsonl", pytest.param("parquet", marks=requires_pyarrow)])
def test_timing_and_only_reported_resources_survive_the_store(tmp, tree, monkeypatch, suffix):
    (tree / "mod.py").write_text(
        textwrap.dedent("""
        from types import SimpleNamespace

        def bench_work(device):
            return device
        bench_work.params = ["cuda:0", "cuda:1"]
        bench_work.param_names = ["device"]
        bench_work.meter = SimpleNamespace(name="lab:stream", sync=lambda value: None)
    """)
    )
    run_case = adapter.run_case

    def report(runnable, case, *args, **kwargs):
        run = run_case(runnable, case, *args, **kwargs)
        if case == "bench_work-0":
            run["resource_selection"] = {"gpu_index": 0}
        return run

    monkeypatch.setattr(adapter, "run_case", report)
    docs = run_order(tmp, pyperf_order(tree, "reported", "bench_work"), "reported")
    assert len(docs) == 2
    for doc in docs:
        coords = doc["coordinates"]
        assert coords["protocol"]["meter"] == "lab:stream"
        assert coords["protocol"]["synchronization"] == "per-call"
        if coords["workload"]["parameters"]["device"] == "'cuda:0'":
            assert coords["resource_selection"] == {"gpu_index": 0}
        else:
            assert "resource_selection" not in coords
    store = Store(tmp / f"results.{suffix}")
    assert store.ingest_paths([tmp / "reported"])["ingested"] == 4
    stored = store.documents("reported")
    assert all(doc in stored for doc in docs)
    if suffix == "parquet":
        import pyarrow.parquet as pq

        rows = pq.read_table(store.path, columns=["ingest_key", "coordinates"]).to_pylist()
        columns = {row["ingest_key"]: row["coordinates"] for row in rows}
        for doc in stored:
            row = columns[doc["ingest_key"]]
            assert json.loads(row["protocol"]) == doc["coordinates"]["protocol"]
            assert json.loads(row["resource_selection"] or "null") == doc["coordinates"].get("resource_selection")
    for doc in stored:
        if doc["measurement"].get("kind") == "condition":
            assert "resource_selection" not in doc["coordinates"]
            assert doc["coordinates"]["protocol"] == {"probe": runner.LOAD_PROBE}


def test_a_worker_disagreement_fails_only_that_case(tmp, tree):
    (tree / "mod.py").write_text(
        textwrap.dedent(f"""
        from pathlib import Path
        from types import SimpleNamespace

        def select():
            path = Path({str(tmp / "selected")!r})
            if path.exists():
                return SimpleNamespace(name="lab:other", sync=lambda value: None)
            path.touch()

        def bench_conflict():
            return 1
        bench_conflict.meter_for = select

        def bench_consistent():
            return 2
    """)
    )
    docs = run_order(tmp, pyperf_order(tree, "conflict", "bench_"), "conflict")
    bad, good = sorted(docs, key=lambda doc: doc["coordinates"]["workload"]["name"])
    assert outcome(bad) == {"status": "error", "reason": "adapter.mapping-failed"}
    assert "workers disagree" in bad["provenance"]["info"]["message"]
    assert "synchronization" not in bad["coordinates"]["protocol"]
    assert good["measurement"]["status"] == "success"
    assert good["coordinates"]["protocol"]["synchronization"] == "none"


def test_boot_time_is_provenance_not_environment():
    # btime drifts on WSL2; as a system fact it split one environment into several sides (#121)
    native = {"metadata": {"boot_time": "2026-11-16 16:28:41", "platform": "Linux"}}
    system, info = adapter.context_facts(native)
    assert system == {"os": {"platform": "Linux"}}
    assert info["boot_time"] == "2026-11-16 16:28:41"


def test_translation_is_idempotent_and_does_not_mutate_input():
    native = json.loads((FIXTURES / "pyperf-native.json").read_text())
    before = copy.deepcopy(native)
    assert _translate(native) == _translate(native)
    assert native == before


def test_calibration_runs_are_not_observations():
    native = json.loads((FIXTURES / "pyperf-calibrated.json").read_text())
    out = _translate(native, attempted=4)
    assert len(out["measurement"]["observations"]) == 4
    assert out["procedure"]["calibration_runs"] == 1
    assert out["procedure"]["inner_iterations"] == native["metadata"]["loops"]  # what calibration chose
    assert out["procedure"]["warmups_performed"] == 2  # the calibration run's warmups are not counted


def test_fewer_runs_than_requested_is_partial():
    native = json.loads((FIXTURES / "pyperf-native.json").read_text())
    del native["benchmarks"][0]["runs"][-1]
    out = _translate(native, attempted=4)
    assert out["measurement"]["status"] == "partial" and out["measurement"]["reason"] == "harness.partial"
    assert out["procedure"]["completed_repetitions"] == 2


def _levels(native, **run):
    record = {"exit_status": 0, "timed_out": False, "native": native, **run}
    return adapter.repetition_levels(PRECISION, record, "f")


def test_a_lost_process_shows_at_the_process_level():
    native = json.loads((FIXTURES / "pyperf-native.json").read_text())
    assert [lv["completed"] for lv in _levels(native)] == [2, 4]
    del native["benchmarks"][0]["runs"][-1]
    assert _levels(native) == [
        {"unit": "process", "attempted": 2, "completed": 1},
        {"unit": "value", "attempted": 4, "completed": 2},
    ]


def test_no_output_completes_no_level():
    assert _levels(None) == [
        {"unit": "process", "attempted": 2, "completed": 0},
        {"unit": "value", "attempted": 4, "completed": 0},
    ]


def test_a_missing_output_file_is_an_error_result():
    out = _translate(None, exit_status=1, stderr="Traceback\nValueError: boom\n")
    assert out["measurement"] == {"status": "error", "reason": "harness.error"}
    assert out["info"]["message"] == "ValueError: boom"
    assert _translate(None, exit_status=0)["measurement"] == {"status": "error", "reason": "harness.no-output"}


def test_a_non_time_unit_is_a_mapping_error():
    native = json.loads((FIXTURES / "pyperf-native.json").read_text())
    native["metadata"]["unit"] = "byte"
    assert _translate(native)["measurement"] == {"status": "error", "reason": "adapter.mapping-failed"}


def test_pythonhashseed_is_recorded_when_set(tmp, tree):
    document = pyperf_order(tree, "hashseed")
    document["environment_variables"] = {"PYTHONHASHSEED": "7"}
    doc = run_order(tmp, document, "hashseed")[0]
    assert doc["measurement"]["status"] == "success"
    assert doc["coordinates"]["environment"]["system"]["process"]["environment"]["PYTHONHASHSEED"] == "7"


def test_relative_output_directory(tmp, tree, monkeypatch):
    """The workers run in the tree, so the driver and output paths must not depend on the caller's cwd."""
    elsewhere = tmp / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    order_path = tmp / "rel.json"
    order_path.write_text(json.dumps(pyperf_order(tree, "rel")))
    runner.run(order_path, Path("rel-out"))
    docs = results(elsewhere / "rel-out")
    assert [d["measurement"]["status"] for d in docs] == ["success"]


def test_the_runner_records_the_order_the_parameters_were_declared_in(tmp, param_tree):
    """The store keeps a document with its keys sorted, so `n, key` would come back as `key, n`
    (PARAMETER_ORDER_PLAN.md): the result says in which order they were declared."""
    docs = run_order(tmp, pyperf_order(param_tree, "declared", case_filter="bench_sort|bench_plain"), "declared")
    sort = [d for d in docs if d["coordinates"]["workload"]["name"] == "bench_sort"]
    plain = [d for d in docs if d["coordinates"]["workload"]["name"] == "bench_plain"]
    assert sort and all(d["provenance"]["info"]["parameter_names"] == ["n", "key"] for d in sort)
    assert plain and all("parameter_names" not in d["provenance"]["info"] for d in plain)  # nothing to put in order


def test_the_collector_is_off_while_calls_are_timed(tmp, tree):
    (tree / "mod.py").write_text(
        "import gc\n\ndef f():\n    if gc.isenabled():\n        raise RuntimeError('the collector ran while timed')\n"
    )
    (doc,) = run_order(tmp, pyperf_order(tree, "gc-off"), "gc-off")
    assert outcome(doc)["status"] == "success"
    assert doc["coordinates"]["protocol"]["gc"] == "disabled"


def test_the_orders_gc_enabled_leaves_the_collector_as_found(tmp, tree):
    (tree / "mod.py").write_text(
        "import gc\n\ndef f():\n    if not gc.isenabled():\n        raise RuntimeError('the collector was off')\n"
    )
    default, enabled = pyperf_order(tree, "gc-default"), pyperf_order(tree, "gc-enabled")
    enabled["precision"]["gc"] = "enabled"
    (off,), (on,) = run_order(tmp, default, "gc-default"), run_order(tmp, enabled, "gc-enabled")
    assert outcome(off)["status"] == "error"  # off by default, so this function saw it off
    assert outcome(on)["status"] == "success"
    assert on["coordinates"]["protocol"]["gc"] == "enabled"


def test_worker_selects_from_live_values_and_registers_only_a_custom_name(tmp, tree):
    events = tmp / "events"
    (tree / "mod.py").write_text(
        textwrap.dedent(f"""
        from types import SimpleNamespace
        def _note(event):
            with open({str(events)!r}, "a") as out:
                out.write(event)

        def _wait(value):
            assert value is result
            _note("w")

        result = object()
        direct = SimpleNamespace(name="lab:direct", sync=_wait)

        def benchx_register_meters(registry):
            _note("r")
            registry.register(SimpleNamespace(name="lab:registered", sync=_wait))

        def _select(backend, n):
            assert backend is live
            _note("s")
            return "lab:registered" if n == 1 else None

        def bench_grid(backend, n):
            _note("c")
            return result
        live = {{"backend": "test"}}
        bench_grid.params = [[live], [1, 2]]
        bench_grid.param_names = ["renamed", "other"]
        bench_grid.meter_for = _select

        def bench_fixed():
            _note("c")
            return result
        bench_fixed.meter = direct
    """)
    )
    env = dict(os.environ)
    runnable = adapter.locate(tree, "mod.py", env)
    cases = adapter.list_cases(runnable, ".*", env)
    assert cases == ["bench_fixed", "bench_grid-0", "bench_grid-1"]
    assert not events.exists()  # discovery calls neither the selector nor the hook
    applied, invocation = adapter.protocol(PRECISION)
    for case, name, setup in zip(cases, ["lab:direct", "lab:registered", None], ["", "sr", "s"]):
        events.write_text("")
        run = adapter.run_case(runnable, case, invocation, env, 60, tmp / f"{case}.native.json")
        assert run["exit_status"] == 0, run["stderr"]
        # Two workers, one warmup and two values each, fifty calls each time.
        assert events.read_text() == (setup + ("cw" if name else "c") * 150) * 2
        md = run["native"]["metadata"]
        assert md["benchx_timer"] == "perf_counter"
        assert md["benchx_synchronization"] == ("per-call" if name else "none")
        assert md.get("benchx_meter") == name
        protocol = adapter.case_protocol(applied, run, case)
        assert protocol["synchronization"] == md["benchx_synchronization"]
        assert protocol.get("meter") == name
        assert "meter" not in applied and "synchronization" not in applied


def test_a_parameterless_selector_runs_in_calibration_workers_too(tmp, tree):
    events = tmp / "events"
    (tree / "mod.py").write_text(
        textwrap.dedent(f"""
        from types import SimpleNamespace
        def _note(event):
            with open({str(events)!r}, "a") as out:
                out.write(event)
        def _choose():
            _note("s")
            return SimpleNamespace(name="lab:wait", sync=lambda value: _note("w"))
        def f():
            _note("c")
        f.meter_for = _choose
    """)
    )
    _, _, run = _case_run(
        tmp, tree, ["--processes", "1", "--values", "2", "--warmups", "1", "--min-time", "0.001"], "f"
    )
    native = run["native"]
    assert run["exit_status"] == 0, run["stderr"]
    runs = adapter._runs(native, adapter._benchmark(native, "f"))
    assert any("calibrate_loops" in md for _, md in runs)
    assert all(md["benchx_meter"] == "lab:wait" for _, md in runs)
    # Even the calibration worker selects once and waits for every call.
    assert re.fullmatch(r"(?:s(?:cw)+){" + str(len(runs)) + "}", events.read_text())


@pytest.mark.parametrize("failure", ["selection", "wait"])
def test_meter_failures_are_case_errors(tmp, tree, failure):
    (tree / "mod.py").write_text(
        textwrap.dedent("""
        def f():
            return 10

        class Meter:
            name = "lab:bad"
            def sync(self, value):
                raise ValueError("wait failed")
    """)
        + ("f.meter = 'lab:unknown'" if failure == "selection" else "f.meter = Meter()")
    )
    (doc,) = run_order(tmp, pyperf_order(tree, "error"), "error")
    assert outcome(doc) == {"status": "error", "reason": "harness.error"}
    assert ("unknown meter" if failure == "selection" else "wait failed") in doc["provenance"]["info"]["message"]
    assert "synchronization" not in doc["coordinates"]["protocol"]
