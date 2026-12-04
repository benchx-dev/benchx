"""#185: `bx compare` warns when both revisions imported the project from the same file."""

import json
import logging
import sys
import textwrap

import pytest

from benchx import harnesses, session
from benchx.adapters import benchx_params
from benchx.results import MemoryStore
from conftest import SOURCE_URI, git

NUMPY = {"name": "numpy", "version": "2.3.0", "path": "/env/numpy/__init__.py"}


def _side(tree):
    return {"identity": {"tree": tree, "dirty": "clean"}, "source": f"/src/{tree}", "benchmark": None}


def _result(tmp_path, name, installed, adapter="asv"):
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps({"provenance": {"info": {adapter: {"installed": installed}}}}))
    return path


def test_installed_comes_from_the_first_result_that_records_it(tmp_path):
    assert session._installed([_result(tmp_path, "a", {}), _result(tmp_path, "b", NUMPY)], "asv") == NUMPY
    assert session._installed([_result(tmp_path, "c", {"name": "numpy"})], "asv") is None


def test_installed_is_read_under_the_adapters_own_key(tmp_path):
    pyperf_result = _result(tmp_path, "d", NUMPY, adapter="pyperf")
    assert session._installed([pyperf_result], "pyperf") == NUMPY
    assert session._installed([pyperf_result], "asv") is None


def test_the_installed_project_is_found_without_importing_it(tmp_path, monkeypatch):
    """A suite may import the project only inside its benchmarks, so the path is the file an
    import would load; a distribution name's `-` is the module name's `_`."""
    (tmp_path / "my_lib").mkdir()
    (tmp_path / "my_lib" / "__init__.py").write_text("raise RuntimeError('imported')\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    found = benchx_params.installed("my-lib")
    assert found == {"name": "my-lib", "path": str(tmp_path / "my_lib" / "__init__.py")}
    assert "my_lib" not in sys.modules
    assert benchx_params.installed("no-such-project-185") == {"name": "no-such-project-185"}


@pytest.mark.parametrize(
    ("trees", "other", "warned"),
    [
        (("t1", "t2"), NUMPY, True),
        (("t1", "t2"), {**NUMPY, "path": "/other/numpy/__init__.py"}, False),
        (("t1", "t2"), {"name": "numpy", "path": NUMPY["path"]}, True),  # one side recorded no version: same file
        (("t1", "t2"), None, False),  # not asv: nothing recorded
        (("t1", "t1"), NUMPY, False),  # A/A: one build on purpose
    ],
)
def test_same_build_warning(trees, other, warned, caplog):
    caplog.set_level(logging.WARNING, logger="benchx")
    session._warn_same_build([_side(t) for t in trees], [NUMPY, other])
    assert bool(caplog.records) is warned
    if warned:
        assert NUMPY["path"] in caplog.records[0].getMessage()


@pytest.mark.parametrize("profile", ["revisions", "environments"])
def test_compare_targets_checks_revisions_once(profile, tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="benchx")
    sides = iter([_side("t1"), _side("t2")])
    result = _result(tmp_path, "r", NUMPY)
    monkeypatch.setattr(session, "_side", lambda *a, **k: next(sides))
    monkeypatch.setattr(session, "_source_uri", lambda *a: "uri")
    outcome = ({"files": ["order", result], "results": 1}, {"rejected": []})
    monkeypatch.setattr(session, "_run_side", lambda *a, **k: outcome)
    monkeypatch.setattr(session.compare_mod, "compare", lambda *a, **k: {})
    session.compare_targets(
        "A",
        "B",
        profile=profile,
        suite="s",
        rounds=3,
        adapter="asv",
        label=("env", "x", "y") if profile == "environments" else None,
        store=MemoryStore(),
        out=tmp_path / "out",
    )
    warned = [r for r in caplog.records if "both sides imported" in r.getMessage()]
    assert len(warned) == (profile == "revisions")  # environments may share an install by design


# --- end to end, with real pyperf (the reproducer in #189's review) ---------------------------

SUITE = textwrap.dedent("""
    def bench_work():
        import my_lib
        my_lib.work()
""")


def _checkout(tmp_path, name, work, layout):
    """A tiny project `my-lib` with the suite at its root: `src` layout, where the tree's root does
    not hold the package, so the workers import whatever copy the environment has; or `flat`, where
    the root, first on the workers' `sys.path`, holds it."""
    tree = tmp_path / name
    package = tree / ("src" if layout == "src" else "") / "my_lib"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(f"def work():\n    sum(range({work}))\n")
    (tree / "pyproject.toml").write_text('[project]\nname = "my-lib"\nversion = "1.0"\n')
    (tree / "bench_mylib.py").write_text(SUITE)
    git(tree, "init", "-q")
    git(tree, "add", "-A")
    git(tree, "commit", "-qm", name)
    return tree


@pytest.mark.parametrize(("layout", "warned"), [("src", True), ("flat", False)])
def test_a_pyperf_comparison_says_when_both_sides_imported_one_copy(tmp_path, monkeypatch, caplog, layout, warned):
    pytest.importorskip("pyperf")
    caplog.set_level(logging.WARNING, logger="benchx")
    a = _checkout(tmp_path, "rev-a", 20000, layout)
    b = _checkout(tmp_path, "rev-b", 200, layout)
    monkeypatch.setenv("PYTHONPATH", str(a / "src"))  # as if rev-a were installed: both src trees get it
    session.compare_targets(
        str(a),
        str(b),
        profile="revisions",
        suite="bench_mylib.py",
        rounds=1,
        min_rounds=1,
        store=MemoryStore(),
        adapter="pyperf",
        flags={"processes": 1, "values": 2, "loops": 10, "warmups": 1},
        filter=harnesses.exact_filter(["bench_work"]),
        source_uri=SOURCE_URI,
        out=tmp_path / "out",
        run_key="aa",
    )
    recorded = {
        json.loads(path.read_text())["provenance"]["info"]["pyperf"]["installed"]["path"]
        for path in (tmp_path / "out").rglob("*.json")
        if "measurement" in json.loads(path.read_text())
    }
    package = "src/my_lib/__init__.py" if layout == "src" else "my_lib/__init__.py"
    # each result records the copy its workers would import: rev-a's for both src trees, its own for a flat one
    assert recorded == ({str(a / package)} if warned else {str(a / package), str(b / package)})
    said = [r for r in caplog.records if "both sides imported" in r.getMessage()]
    assert len(said) == warned
    if warned:
        assert str(a / "src" / "my_lib" / "__init__.py") in said[0].getMessage()
        assert getattr(said[0], "console", False)  # on the terminal, not only in the log
