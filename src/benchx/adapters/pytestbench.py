"""pytest-benchmark adapter (#88): pytest-benchmark's benchmark language, timed by pyperf.

As with asv (see `asv`), the language is kept and the harness is not: pytest collects and
sets up the suite, `pytest_runtime` supplies the `benchmark` fixture (what it supports is
said there), and pyperf times each case, so the harness in every result is pyperf and the
translating half is the pyperf adapter's.

Driving: the suite is a test file or directory inside the target, run by the `python` first
on the child's PATH, which must import pytest, pyperf and the project being measured. pytest
runs from the target, its `--rootdir`. A case is a collected test that requests the
fixture, named by its node id (`benchmarks/test_sort.py::test_sorted[10]`); a filter is a
regex searched in it. Each pyperf worker is one pytest session that runs the case alone.
The project's pytest configuration is not read; its conftest.py files are.

Parameters: a parametrized test's `callspec.params`, as `benchx_params.stable_repr` strings,
are the workload parameters, and the workload name is the node id without its `[...]`; a
test two of whose cases have the same reprs is left out, with a warning.

Version: the test function's source hash, in `protocol.pytest_benchmark.benchmark_version`,
so an edited benchmark starts a new series. Precision is the order's (pyperf's): what
pytest-benchmark's own settings ask for is not applied, and `@pytest.mark.benchmark(...)`'s,
and pedantic's other than its defaults, are recorded in provenance. The garbage collector is
off while calls are timed unless the order's `precision.gc` is "enabled", as in the other adapters.
"""

import logging
import re
import tempfile
from pathlib import Path

from .. import log, snapshot
from . import pyperf
from .base import (
    Unsupported,
    check_filter,
    copy_runtime,
    last_json,
    no_cases,
    note_cases,
    run_bounded,
)

say = log.console(__name__)
logger = logging.getLogger(__name__)

NAME = "pytest-benchmark"
CONTEXT_KEY = "pytest_benchmark"
WORKLOAD_PARAMETERS = False
SUITE_IS_SOURCE = True
PRODUCER = {"name": "benchx/pytest-benchmark-adapter", "version": "0.2.0", "mapping_version": "pytest-on-pyperf/v2"}
QUANTITIES = pyperf.QUANTITIES
ENV_ALLOWLIST = pyperf.ENV_ALLOWLIST

MESSAGE = "benchx: "  # how the runtime starts the line on stderr that says why a case failed
# pytest's exit codes for a session that stopped before its tests: interrupted, internal error, usage error.
PYTEST_STOPPED = (2, 3, 4)
RUNTIME = Path(__file__).with_name("pytest_runtime.py")

# The translating half, and the precision, are pyperf's.
protocol = pyperf.protocol
default_precision = pyperf.default_precision
attempted = pyperf.attempted
repetition_levels = pyperf.repetition_levels
harness = pyperf.harness
observed_environment = pyperf.observed_environment
explain_warnings = pyperf.explain_warnings


def _last_line(text: str) -> str:
    return (text.strip().splitlines() or ["no output"])[-1]


def locate(target_path, suite, env, timeout=None) -> dict:
    """The test file or directory, the interpreter that will run it, and the project it measures."""
    root = Path(target_path).resolve()
    path = (root / suite).resolve()
    if not path.exists():
        raise Unsupported(f"suite not found: {path}")
    if not path.is_relative_to(root):
        # pytest names tests relative to its rootdir, the target, whose configuration applies to them
        raise Unsupported(f"the tests {path} are outside the target {root}")
    python = pyperf._which_python(env)
    if python is None:
        raise Unsupported("no `python` on the PATH the benchmark would run with")
    probe = run_bounded(
        [python, "-c", "import pyperf, pytest"],
        timeout=timeout,
        what=f"importing pyperf and pytest with {python}",
        env=env,
    )
    if probe.returncode != 0:
        raise Unsupported(f"pyperf and pytest are not both importable by {python}: {_last_line(probe.stderr)}")
    return {
        "python": python,
        "root": root,
        "suite": path.relative_to(root).as_posix(),
        "project": pyperf._project(root),
        "cases": {},
    }


def list_cases(runnable, case_filter, env, timeout=None) -> list[str]:
    """The collected tests that request the `benchmark` fixture and whose node id the filter (a regex)
    is found in. Collection errors are warned about and their modules left out, as pytest's
    --continue-on-collection-errors would."""
    check_filter(case_filter)
    where = runnable["suite"] if runnable["suite"] != "." else str(runnable["root"])
    with tempfile.TemporaryDirectory() as scratch:
        runtime = copy_runtime(RUNTIME, scratch)
        out = run_bounded(
            [runnable["python"], str(runtime), "list", str(runnable["root"]), runnable["suite"]],
            timeout=timeout,
            what=f"collecting the pytest-benchmark tests in {where}",
            env=env,
            cwd=runnable["root"],
            temporary=[scratch],
        )
    if out.returncode != 0:
        raise Unsupported(f"cannot collect {where} with pytest: {_last_line(out.stderr)}")
    listing = last_json(out, where)
    for failure in listing["failed"]:
        say.warning(f"pytest-benchmark: skipped {failure['module']}: {failure['error']}")
    if listing["exit"] in PYTEST_STOPPED:
        log.harness_output(logger, "pytest --collect-only", "stdout", out.stdout, failed=True)
        # what stopped it: the exception, the last line with pytest's `E` or `INTERNALERROR>` margin
        said = [
            line for line in (out.stderr + "\n" + out.stdout).splitlines() if line.startswith(("E ", "INTERNALERROR>"))
        ]
        reason = (
            said[-1].removeprefix("INTERNALERROR>").strip().removeprefix("E ").strip()
            if said
            else _last_line(out.stderr)
        )
        raise Unsupported(f"pytest could not collect {where} (exit {listing['exit']}): {reason}")
    if listing["other"]:
        logger.debug("%d collected test(s) do not request the benchmark fixture and are not cases", listing["other"])
    cases = []
    for info in listing["benchmarks"]:
        if case_filter and not re.search(case_filter, info["nodeid"]):
            continue
        runnable["cases"][info["nodeid"]] = info
        cases.append(info["nodeid"])
    if not cases:
        notes = []
        if listing["failed"]:
            notes.append(f"{len(listing['failed'])} module(s) failed to collect")
        if listing["other"] and not listing["benchmarks"]:
            notes.append(f"{listing['other']} test(s) were collected, but none requests the benchmark fixture")
        raise no_cases(where, case_filter, [info["nodeid"] for info in listing["benchmarks"]], notes)
    return note_cases(logger, cases, case_filter)


def workload(case, runnable) -> tuple[str, dict]:
    """The node id without its parameter id, and the parameters as value strings."""
    info = runnable["cases"][case]
    return info["name"], dict(info["parameters"])


DRIVER = """\
# Generated by benchx. Runs one pytest-benchmark test under pyperf.
import hashlib, json, os, sys
from pathlib import Path

# Before anything of the user's is imported: what this process was given.
_ENV = dict(os.environ)
_DIGEST = hashlib.sha256(
    json.dumps(_ENV, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()

import importlib.util
import pyperf

runner = pyperf.Runner()
runner.parse_args()
runner.metadata[{digest_key!r}] = _DIGEST

if not runner.args.worker:
    runner.bench_time_func({case!r}, lambda loops: 0.0)  # the manager only spawns workers
    sys.exit(0)

# Only the allowlisted names: the digest above covers the whole environment,
# the file is shared, and CI environments carry secrets.
Path({worker_env!r}).write_text(json.dumps({{k: _ENV[k] for k in {env_names!r} if k in _ENV}}, sort_keys=True, indent=1))

spec = importlib.util.spec_from_file_location("benchx_pytest_runtime", {runtime!r})
rt = importlib.util.module_from_spec(spec)
sys.modules["benchx_pytest_runtime"] = rt
spec.loader.exec_module(rt)

facts = {{}}
status = rt.run_case(runner, {root!r}, {case!r}, {skipped!r}, facts, keep_gc={keep_gc!r})
project = {project!r}
if project:  # after the suite's own imports
    facts["project"] = rt.params_.installed(project)
if facts:
    Path({facts!r}).write_text(json.dumps(facts))
sys.exit(status)
"""


def run_case(runnable, case, invocation, env, timeout, native_path, env_names=None, harness_verbosity=0) -> dict:
    """One pyperf run for the case, from the target; never raises for harness failures, which become results.
    `invocation` is `protocol`'s."""
    return pyperf.run_driver(
        "pytest",
        RUNTIME,
        DRIVER,
        {"root": str(runnable["root"]), "keep_gc": invocation["gc"] == "enabled"},
        {"benchmark": runnable["cases"][case]},
        runnable=runnable,
        case=case,
        flags=invocation["flags"],
        env=env,
        env_names=snapshot.env_allowlist(env, ENV_ALLOWLIST) if env_names is None else env_names,
        timeout=timeout,
        native_path=native_path,
        harness_verbosity=harness_verbosity,
        cwd=runnable["root"],
    )


def case_protocol(applied: dict, run: dict, case: str) -> dict:
    """The order's protocol, and the test function's version when there is one."""
    version = run["native"]["benchx_pytest"]["benchmark"].get("version")
    protocol = {**applied, **pyperf.case_timing(run, case).protocol}
    if version:
        protocol["pytest_benchmark"] = {"benchmark_version": version}
    return protocol


def translate(case: str, quantities: list[str], run: dict, attempted_: int) -> list[dict]:
    skipped = run["native"]["benchx_pytest"].get("skipped")
    if skipped is not None:
        return pyperf.skipped(quantities, skipped["reason"], attempted_)
    outputs = pyperf.translate(case, quantities, run, attempted_)
    # A failed test: the runtime's own line says why, which pyperf's manager's traceback does not
    said = [line.removeprefix(MESSAGE) for line in run["stderr"].splitlines() if line.startswith(MESSAGE)]
    if said:
        for output in outputs:
            if output["measurement"].get("reason") == "harness.error":
                output["info"]["message"] = said[-1]
    return outputs


def context_facts(native: dict | None) -> tuple[dict, dict]:
    """pyperf's facts; in provenance, the installed project the workers saw, the test function's
    version, the `@pytest.mark.benchmark` settings it declares, and pedantic's rounds, iterations
    and warmup_rounds other than pytest-benchmark's defaults (all recorded, not applied)."""
    native = native or {}
    system, info = pyperf.context_facts(native)
    case = native.get("benchx_pytest", {})
    if case.get("project"):
        info["installed"] = case["project"]
    benchmark = case.get("benchmark") or {}
    if benchmark.get("version"):
        info["benchmark_version"] = benchmark["version"]
    if benchmark.get("declared"):
        info["declared"] = benchmark["declared"]
    if case.get("pedantic"):
        info["pedantic"] = case["pedantic"]
    return system, info
