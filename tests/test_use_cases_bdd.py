"""BDD scenario tests covering UC-01 through UC-04 via pytest-bdd."""

import json
import shlex
import sys
import textwrap
from pathlib import Path

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from benchx import cli, core
from conftest import cases, git, make_build

RUN = "bdd-run"
PYPERF_FAST = ["--processes", "2", "--values", "2", "--loops", "20", "--no-project"]
ASV_FAST = ["--processes", "2", "--values", "2", "--warmups", "0", "--min-time", "0.001", "--no-project"]
ASV_CONF = '{"version": 1, "project": "uc02", "benchmark_dir": "benchmarks"}\n'
COLLECTOR_SCRIPT = 'import json, os; print(json.dumps({"summary": {"dep": os.environ.get("FAKE_DEP", "unset")}}))'

_PYPERF_SCALE = textwrap.dedent("""
    def bench_scale(size):
        sum(range(size))

    bench_scale.params = [10, 100]
    bench_scale.param_names = ["size"]
""")
_PYPERF_1P = textwrap.dedent("""
    def bench_truncate(role):
        sum(range(10 if role == "baseline" else 2000))

    bench_truncate.params = ["baseline", "variant"]
    bench_truncate.param_names = ["role"]
""")
_PYPERF_2P = textwrap.dedent("""
    def bench_truncate(role, size):
        sum(range(size if role == "baseline" else 20 * size))

    bench_truncate.params = [["baseline", "variant"], [10, 100]]
    bench_truncate.param_names = ["role", "size"]
""")
_PLAIN_PYPERF = "def bench_a():\n    sum(range(100))\n"

SUITES = {
    "pyperf-scale": ("pyperf", "tree", {"mod.py": _PYPERF_SCALE}),
    "pyperf-1p": ("pyperf", "tree", {"mod.py": _PYPERF_1P}),
    "pyperf-2p": ("pyperf", "tree", {"mod.py": _PYPERF_2P}),
    "asv-1p": (
        "asv_runner",
        "proj",
        {
            "asv.conf.json": ASV_CONF,
            "benchmarks/__init__.py": "",
            "benchmarks/trunc.py": _PYPERF_1P.replace("bench_", "time_"),
        },
    ),
    "asv-2p": (
        "asv_runner",
        "proj",
        {
            "asv.conf.json": ASV_CONF,
            "benchmarks/__init__.py": "",
            "benchmarks/trunc.py": _PYPERF_2P.replace("bench_", "time_"),
        },
    ),
}

scenarios(str(Path(__file__).with_name("features")))


@pytest.fixture
def ctx(tmp, monkeypatch):
    """Per-scenario state (workspace path, builds, captured stdio, exit code, parsed doc)."""
    return {"tmp": tmp, "monkeypatch": monkeypatch}


def _run_cli(ctx: dict, capsys, argv: list[str], *, expect_json: bool = False) -> None:
    capsys.readouterr()
    code = cli.main(argv)
    captured = capsys.readouterr()
    ctx["prev_doc"] = ctx.get("doc")
    ctx["code"], ctx["out"], ctx["err"] = code, captured.out, captured.err
    ctx["doc"] = json.loads(captured.out) if (expect_json and captured.out.strip()) else None


def _env_bench_call(ctx, side, round_, slot, *, dep=None, setup=None):
    if dep is not None:
        ctx["monkeypatch"].setenv("FAKE_DEP", dep)
    if setup is not None:
        ctx["monkeypatch"].setenv("BENCHX_SETUP_FILE", str(setup))
    argv = ["bench", "mod.py", "bench_a", "--run-key", RUN, "--label", f"env={side}"]
    assert cli.main([*argv, "--round", str(round_), "--slot", str(slot), *PYPERF_FAST]) == cli.EXIT_OK


@given(parsers.re(r'^a clean "(?P<suite>[^"]+)" repo$'))
def given_suite_repo(ctx, suite):
    dep, dir_name, files = SUITES[suite]
    pytest.importorskip(dep)
    root = ctx["tmp"] / dir_name
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q")
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "init")
    ctx["monkeypatch"].chdir(root)
    ctx["tree"] = root


@given(parsers.re(r'^two prepared google-benchmark revision builds with a 2x slowdown on "(?P<case_name>[^"]+)"$'))
def given_gbench_builds(ctx, repo, case_name):
    ctx["repo"] = repo
    ctx["base_build"] = make_build(ctx["tmp"] / "build-base", repo["wt-base"], cases(quiet=1.0e-3))
    ctx["head_build"] = make_build(ctx["tmp"] / "build-head", repo["wt-head"], cases(quiet=2.0e-3))


@given(parsers.re(r'^an environments project with "(?P<mode>[^"]+)"$'))
def given_env_project(ctx, mode):
    pytest.importorskip("pyperf")
    tree = ctx["tmp"] / "tree"
    tree.mkdir(parents=True, exist_ok=True)
    (tree / "mod.py").write_text(_PLAIN_PYPERF, encoding="utf-8")
    cfg = {"schema_version": "benchx/config/0.1.0", "adapter": {"name": "pyperf"}}
    if mode != "setup":
        collector = {"command": [sys.executable, "-c", COLLECTOR_SCRIPT]}
        if mode.startswith("expected-"):
            collector.update({"expect": {"summary": {"dep": mode.removeprefix("expected-")}}, "on_fail": "warn"})
        cfg["collectors"] = {"deps": collector}
    (tree / "benchx.conf.json").write_text(json.dumps(cfg), encoding="utf-8")
    ctx["monkeypatch"].chdir(tree)
    ctx["tree"] = tree


@given(parsers.re(r'^I edit "(?P<filename>[^"]+)"$'))
def given_edit_file(ctx, filename):
    path = ctx["tree"] / filename
    path.write_text(path.read_text(encoding="utf-8") + "# uncommitted edit\n", encoding="utf-8")


@given("the contender checkout has uncommitted changes")
def given_dirty_contender_checkout(ctx):
    contender = ctx["repo"]["wt-head"] / "bench.cpp"
    contender.write_text(contender.read_text(encoding="utf-8") + "// uncommitted edit\n", encoding="utf-8")


@given("a single non-alternating bx bench call")
def given_single_bench_call():
    assert cli.main(["bench", "mod.py", "--run-key", RUN, *PYPERF_FAST]) == cli.EXIT_OK


@given(
    parsers.re(
        r'^a (?P<rounds>\d+)-round interleaved "(?P<adapter>[^"]+)" loop by (?P<mode>case|filter)'
        r"(?P<with_out> with per-call out dirs)?$"
    )
)
def given_interleaved_loop(rounds, adapter, mode, with_out):
    target, fast = ([".", "--adapter", "asv"], ASV_FAST) if adapter == "asv" else (["mod.py"], PYPERF_FAST)
    fn = "trunc.time_truncate" if adapter == "asv" else "bench_truncate"
    selectors = (
        [[f"{fn}({v})"] for v in ("'baseline'", "'variant'")]
        if mode == "case"
        else [["--filter", "'baseline'"], ["--filter", "'variant'"]]
    )
    slot = 0
    for round_ in range(int(rounds)):
        for selector in selectors:
            extra = ["--out", f"out/call-{slot}"] if with_out else []
            argv = [
                "bench",
                *target,
                *selector,
                "--run-key",
                RUN,
                "--round",
                str(round_),
                "--slot",
                str(slot),
                *extra,
                *fast,
            ]
            assert cli.main(argv) == cli.EXIT_OK
            slot += 1


@given(
    parsers.re(
        r'^(?P<rounds>\d+) alternating "(?P<mode>collector|setup)" rounds? '
        r'for "(?P<side_a>[^"]+)" \("(?P<val_a>[^"]+)"\) and "(?P<side_b>[^"]+)" \("(?P<val_b>[^"]+)"\)$'
    )
)
def given_alternating_env_calls(ctx, rounds, mode, side_a, val_a, side_b, val_b):
    setups = {}
    if mode == "setup":
        for side, val in ((side_a, val_a), (side_b, val_b)):
            path = ctx["tmp"] / f"setup-{side}.json"
            path.write_text(json.dumps({"dep": val}), encoding="utf-8")
            setups[side] = path
    slot = 0
    for round_ in range(int(rounds)):
        for side, val in ((side_a, val_a), (side_b, val_b)):
            _env_bench_call(ctx, side, round_, slot, dep=val if mode == "collector" else None, setup=setups.get(side))
            slot += 1


@given(
    parsers.re(
        r'^non-alternating calls for "(?P<side_a>[^"]+)" \("(?P<val_a>[^"]+)"\) then "(?P<side_b>[^"]+)" \("(?P<val_b>[^"]+)"\)$'
    )
)
def given_nonalternating_env_calls(ctx, side_a, val_a, side_b, val_b):
    for slot, (side, round_, dep) in enumerate(
        [(side_a, 0, val_a), (side_a, 1, val_a), (side_b, 0, val_b), (side_b, 1, val_b)]
    ):
        _env_bench_call(ctx, side, round_, slot, dep=dep)


@given(parsers.re(r'^a single call for "(?P<side>[^"]+)" \("(?P<val>[^"]+)"\)$'))
def given_single_env_call(ctx, side, val):
    _env_bench_call(ctx, side, 0, 0, dep=val)


@when(parsers.re(r'^I run bx bench on "(?P<filename>[^"]+)"$'))
def when_run_bench(ctx, capsys, filename):
    _run_cli(ctx, capsys, ["bench", filename, *PYPERF_FAST])


@when(parsers.re(r"^I measure variants with (?P<flags>.+)$"))
def when_measure_variants(ctx, capsys, flags):
    extra = shlex.split(flags)
    _run_cli(
        ctx,
        capsys,
        [
            "compare",
            ".",
            "--profile",
            "variants",
            "--suite",
            "mod.py",
            "--adapter",
            "pyperf",
            "--run-key",
            RUN,
            *extra,
            *PYPERF_FAST,
        ],
        expect_json="--json" in extra,
    )


@when(parsers.re(r"^I compare variants with (?P<flags>.+)$"))
def when_compare_variants(ctx, capsys, flags):
    extra = shlex.split(flags)
    _run_cli(ctx, capsys, ["compare", "--run", RUN, "--profile", "variants", *extra], expect_json="--json" in extra)


@when(parsers.re(r"^I compare revisions for (?P<rounds>\d+) rounds$"))
def when_compare_revisions(ctx, capsys, rounds):
    argv = [
        "compare",
        str(ctx["base_build"]),
        str(ctx["head_build"]),
        "--profile",
        "revisions",
        "--adapter",
        "google-benchmark",
        "--suite",
        "demo-bench",
        "--rounds",
        rounds,
        "--min-rounds",
        rounds,
        "--no-project",
        "--json",
    ]
    _run_cli(ctx, capsys, argv, expect_json=True)


@when(parsers.re(r"^I compare environments with (?P<flags>.+)$"))
def when_compare_environments(ctx, capsys, flags):
    extra = shlex.split(flags)
    _run_cli(ctx, capsys, ["compare", "--run", RUN, "--profile", "environments", *extra], expect_json="--json" in extra)


@then(parsers.re(r"^it exits (?P<code>\d+)$"))
def then_exit_code(ctx, code):
    assert ctx["code"] == int(code)


@then(parsers.re(r'^(?P<stream>stdout|stderr|output) (?P<op>includes|omits) "(?P<text>[^"]+)"$'))
def then_stream_text(ctx, stream, op, text):
    haystack = {"stdout": ctx["out"], "stderr": ctx["err"], "output": ctx["out"] + ctx["err"]}[stream]
    assert (text in haystack) if op == "includes" else (text not in haystack)


@then(parsers.re(r'^stdout includes "(?P<text>[^"]+)" (?P<count>\d+) times$'))
def then_stdout_count(ctx, text, count):
    assert ctx["out"].count(text) == int(count)


@then(parsers.re(r'^stdout includes "(?P<text>[^"]+)" after "(?P<marker>[^"]+)"$'))
def then_stdout_after(ctx, text, marker):
    assert text in ctx["out"].split(marker, 1)[1]


@then(parsers.re(r'^stdout matches either "(?P<first>[^"]+)" or "(?P<second>[^"]+)"$'))
def then_stdout_either(ctx, first, second):
    assert first in ctx["out"] or second in ctx["out"]


@then(parsers.re(r"^the local store holds (?P<count>\d+) results$"))
def then_store_holds_results(capsys, count):
    capsys.readouterr()
    assert cli.main(["head"]) == cli.EXIT_OK
    assert f"{count} result(s)" in capsys.readouterr().out


@then(parsers.re(r"^no comparison document was written to stdout$"))
def then_no_doc(ctx):
    assert ctx["doc"] is None


@then(parsers.re(r"^the comparison document matches the previous one$"))
def then_doc_matches_previous(ctx):
    assert ctx["doc"] == ctx["prev_doc"]


def _assert_clean_doc(ctx):
    doc = ctx["doc"]
    assert doc is not None and core.check(doc, "comparison-document") == [] and doc["failed_invariants"] == []
    return doc


@then(parsers.re(r"^the comparison is clean$"))
def then_clean(ctx):
    _assert_clean_doc(ctx)


@then(parsers.re(r"^the comparison is clean with positive effect$"))
def then_clean_positive(ctx):
    doc = _assert_clean_doc(ctx)
    assert all(u["effect"]["value"] > 0 for u in doc["units"])


@then(
    parsers.re(
        r'^the comparison is clean with sides "(?P<base>[^"]+)" vs "(?P<contender>[^"]+)" and (?P<sign>positive|negative) effect$'
    )
)
def then_clean_sides_and_sign(ctx, base, contender, sign):
    doc = _assert_clean_doc(ctx)
    assert (doc["sides"]["baseline"], doc["sides"]["contender"]) == (base, contender)
    val = doc["units"][0]["effect"]["value"]
    assert (val > 0) if sign == "positive" else (val < 0)


@then(parsers.re(r"^the comparison is clean with (?P<count>\d+) unit and local_only (?P<flag>true|false)$"))
def then_clean_unit_count_local(ctx, count, flag):
    doc = _assert_clean_doc(ctx)
    assert len(doc["units"]) == int(count) and doc["local_only"] is (flag == "true")


@then(parsers.re(r'^varying is "(?P<varying>[^"]+)" with (?P<rounds>\d+) rounds and local_only (?P<flag>true|false)$'))
def then_varying_rounds_local(ctx, varying, rounds, flag):
    doc = ctx["doc"]
    assert doc["sides"]["varying"] == varying
    assert doc["units"][0]["details"]["rounds"] == int(rounds)
    assert doc["local_only"] is (flag == "true")


@then(parsers.re(r"^local_only is (?P<flag>true|false)$"))
def then_local_only(ctx, flag):
    assert ctx["doc"]["local_only"] is (flag == "true")


@then(parsers.re(r'^the units are "(?P<workload>[^"]+)"$'))
def then_single_unit(ctx, workload):
    assert [u["workload"] for u in ctx["doc"]["units"]] == [{"name": workload}]


@then(parsers.re(r'^the units are "(?P<workload>[^"]+)" with "(?P<param>[^"]+)" values "(?P<values>[^"]+)"$'))
def then_multi_units(ctx, workload, param, values):
    expected = [{"name": workload, "parameters": {param: v.strip()}} for v in values.split(",")]
    assert [u["workload"] for u in ctx["doc"]["units"]] == expected


@then(parsers.re(r'^unit "(?P<name>[^"]+)" has verdict "(?P<verdict>[^"]+)"$'))
def then_unit_verdict(ctx, name, verdict):
    [unit] = [u for u in ctx["doc"]["units"] if u["workload"]["name"] == name]
    assert unit["verdict"] == verdict


@then(parsers.re(r"^dirty tree caveats appear on both sides$"))
def then_dirty_caveats(ctx):
    expected = {f"{side}: dirty-{what}-tree" for side in ("baseline", "contender") for what in ("subject", "benchmark")}
    assert set(ctx["doc"]["units"][0]["caveats"]) == expected


@then(parsers.re(r'^invariant "(?P<inv>[^"]+)" fails mentioning "(?P<text>[^"]+)"$'))
def then_failed_invariant(ctx, inv, text):
    doc = ctx["doc"]
    assert doc["units"] == [] and [f["invariant"] for f in doc["failed_invariants"]] == [inv]
    assert text in doc["failed_invariants"][0]["detail"]


@then(parsers.re(r'^the results directory only contains "(?P<name>[^"]+)"$'))
def then_results_only_contains(ctx, name):
    assert [p.name for p in (ctx["tree"] / "results").glob("*/*")] == [name]


@then(parsers.re(r'^directories "(?P<first>[^"]+)" and "(?P<last>[^"]+)" exist$'))
def then_dirs_exist(ctx, first, last):
    assert (ctx["tree"] / first).is_dir() and (ctx["tree"] / last).is_dir()


@then(parsers.re(r'^caveats include "(?P<caveat>[^"]+)"$'))
def then_caveats_include(ctx, caveat):
    line = next(line for line in ctx["out"].splitlines() if line.strip().startswith("caveats:"))
    assert caveat in line
