"""#185: `bx compare` warns when both revisions imported the project from the same file."""

import json
import logging

import pytest

from benchx import session
from benchx.results import MemoryStore

NUMPY = {"name": "numpy", "version": "2.3.0", "path": "/env/numpy/__init__.py"}


def _side(tree):
    return {"identity": {"tree": tree, "dirty": "clean"}, "source": f"/src/{tree}", "benchmark": None}


def _result(tmp_path, name, installed):
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps({"provenance": {"info": {"asv": {"installed": installed}}}}))
    return path


def test_installed_comes_from_the_first_result_that_records_it(tmp_path):
    assert session._installed([_result(tmp_path, "a", {}), _result(tmp_path, "b", NUMPY)]) == NUMPY
    assert session._installed([_result(tmp_path, "c", {"name": "numpy"})]) is None


@pytest.mark.parametrize(
    ("trees", "other", "warned"),
    [
        (("t1", "t2"), NUMPY, True),
        (("t1", "t2"), {**NUMPY, "path": "/other/numpy/__init__.py"}, False),
        (("t1", "t2"), {**NUMPY, "version": "2.4.0"}, False),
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
