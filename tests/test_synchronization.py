"""Synchronization in run profiles, on synthetic results including imported per-batch samples."""

import copy
import json

import pytest

from benchx import compare, identity
from benchx.projection import Projection
from benchx.results import store_project
from test_comparator import (
    BASE,
    HEAD,
    VALUES,
    by_name,
    dirty,
    evaluate,
    failing_head,
    invariants,
    labeled,
    of_head,
    result,
    run,
    run_two,
    variants_run,
    vevaluate,
)

STRATEGIES = ("none", "per-call", "per-batch")
GUARD = "compatible-synchronization"


def timing(docs, frequency, meter=None, device=None):
    for doc in docs:
        coords = doc["coordinates"]
        coords["protocol"]["synchronization"] = frequency
        if meter is not None:
            coords["protocol"]["meter"] = meter
        if device is not None:
            coords["resource_selection"] = {"gpu_index": device}


@pytest.mark.parametrize("profile", ["variants", "revisions", "environments"])
@pytest.mark.parametrize("baseline", STRATEGIES)
@pytest.mark.parametrize("contender", STRATEGIES)
def test_frequency_matrix_before_any_method(profile, baseline, contender):
    if profile == "variants":
        docs = variants_run()
        options = {"baseline": VALUES[0], "parameter": "role"}
    elif profile == "revisions":
        docs = run()
        options = {"baseline": BASE}
    else:
        docs = labeled(run())
        options = {"baseline": "plain", "label": "build"}
    for side, frequency in enumerate([baseline, contender]):
        timing(docs[side::2], frequency, "lab:wait" if frequency != "none" else None)
    before = copy.deepcopy(docs)
    selected = compare.RUN_PROFILE.select(docs, run_key="run", profile=profile, **options)
    assert docs == before and not selected.failed
    assert selected.identity_schema == f"benchx/profile/{profile}/v2+benchx/benchx-identity/v1"
    assert GUARD in compare.PROFILES[profile].invariants
    if {baseline, contender} == {"per-call", "per-batch"}:
        assert not selected.units
        (failure,) = selected.disagreements
        assert failure["invariant"] == GUARD and failure["quantity"] == "wall-time"
        assert failure["workload"] == {"name": docs[0]["coordinates"]["workload"]["name"]}
        assert f"baseline {baseline}" in failure["detail"]
        assert f"contender {contender}" in failure["detail"]
    else:
        assert not selected.disagreements
        (evidence,) = selected.units
        projection = compare.profile_projection(profile, label=options.get("label"), parameter=options.get("parameter"))
        assert evidence.series and {
            identity.series_fingerprint(d, store_project(d), identity.MEDIAN, projection) for d in docs
        } == {evidence.series}
        assert len(evidence.caveats) == int(baseline != contender)


def test_an_inconsistent_side_loses_only_its_unit_and_preserves_every_input():
    docs = run_two()
    timing(docs, "none")
    timing(of_head(docs, "BM_B")[:1], "per-call", "lab:a")
    doc = evaluate(docs)
    assert invariants(doc) == [GUARD]
    (failure,) = doc["failed_invariants"]
    assert failure["quantity"] == "wall-time" and failure["workload"] == {"name": "BM_B"}
    assert "baseline none" in failure["detail"] and "contender none, per-call" in failure["detail"]
    assert list(by_name(doc)) == ["BM_A"] and by_name(doc)["BM_A"]["verdict"] == "regressed"
    assert len(doc["inputs"]) == len(docs)
    assert "BM_B: compatible-synchronization" in compare.render(doc)


def test_a_projection_without_timing_overrides_keeps_same_series_matching(monkeypatch):
    strict = Projection(identity.POLICY_DATA, ["/provenance/subject_tree"], profile="test/strict/v1")
    monkeypatch.setitem(compare.PROFILES, "strict", strict)
    docs = run_two()
    timing(docs, "none")
    timing(of_head(docs, "BM_B"), "per-call", "lab:a")
    selected = compare.RUN_PROFILE.select(docs, run_key="run", profile="strict", baseline=BASE)
    assert [unit.workload["name"] for unit in selected.units] == ["BM_A"]
    (problem,) = selected.disagreements
    assert problem["invariant"] == "sides-agree" and problem["workload"]["name"] == "BM_B"


def test_missing_and_failed_sides_keep_their_ordinary_status():
    docs = failing_head(run_two())
    docs += [result(BASE, i, 2 * i, 1, workload="BM_C") for i in range(3)]
    timing(docs, "none")
    timing(of_head(docs, "BM_B"), "per-batch", "lab:failed", 1)
    timing([docs[-1]], "per-call", "lab:only")
    doc = evaluate(docs)
    assert not doc["failed_invariants"] and len(doc["exclusions"]) == 3
    assert doc["missing"] == [{"workload": {"name": "BM_C"}, "quantity": "wall-time", "side": "contender"}]
    assert by_name(doc)["BM_B"]["reason"] == "not-measured"
    assert "caveats" not in by_name(doc)["BM_B"]


def test_failed_attempts_contribute_no_timing_or_resource_evidence():
    docs = variants_run()
    timing(docs, "per-call", "lab:same")
    failed = docs[1]
    failed["measurement"] = {"quantity": failed["measurement"]["quantity"], "status": "error", "reason": "timeout"}
    timing([failed], "per-batch", "lab:failed", 1)
    doc = vevaluate(docs)
    assert not doc["failed_invariants"]
    (unit,) = doc["units"]
    assert unit["reason"] == "side-failed" and "caveats" not in unit
    assert unit["unmatched_differences"] == []


@pytest.mark.parametrize(
    "producer, mapping",
    [
        ("benchx/pyperf-adapter", "pyperf-to-benchx/v1"),
        ("benchx/asv-adapter", "asv-on-pyperf/v1"),
        ("benchx/asv-adapter", "asv-on-pyperf/v2"),
        ("benchx/pytest-benchmark-adapter", "pytest-on-pyperf/v1"),
    ],
)
def test_only_a_known_old_mapping_establishes_none_without_rewriting_history(producer, mapping):
    docs = run()
    for doc in docs[::2]:
        doc["producer"] = {"name": producer, "mapping_version": mapping}
    timing(docs[1::2], "per-call", "bx:jax")
    before = copy.deepcopy(docs)
    doc = evaluate(docs)
    assert docs == before and invariants(doc) == []
    (warning,) = doc["units"][0]["caveats"]
    assert "baseline none" in warning and "bx:jax" in warning and "per-call" in warning
    # An explicit legacy scope overrides any inference from the mapping.
    timing(docs[::2], "stream")
    assert invariants(evaluate(docs)) == [GUARD]


@pytest.mark.parametrize(
    "producer, mapping",
    [
        ("other", "asv-on-pyperf/v2"),
        ("benchx/asv-adapter", "pyperf-to-benchx/v1"),
        ("benchx/pyperf-adapter", "pyperf-to-benchx/v2"),
        ("benchx/asv-adapter", "asv-on-pyperf/v3"),
        ("benchx/pytest-benchmark-adapter", "pytest-on-pyperf/v2"),
    ],
)
def test_unknown_or_new_mapping_cannot_supply_a_missing_frequency(producer, mapping):
    docs = run()
    for doc in docs[::2]:
        doc["producer"] = {"name": producer, "mapping_version": mapping}
    timing(docs[1::2], "none")
    doc = evaluate(docs)
    assert invariants(doc) == [GUARD] and "unreported" in doc["failed_invariants"][0]["detail"]


@pytest.mark.parametrize(
    "baseline, contender, allowed",
    [
        ("stream", "stream", True),
        ("stream", "device", False),
        ("device", "none", False),
        ("async", "per-call", False),
        ("async", "async", True),
        ({"scope": "x"}, {"scope": "x"}, True),
        (None, "null", False),
    ],
)
def test_unknown_frequencies_only_match_themselves(baseline, contender, allowed):
    docs = run()
    timing(docs[::2], baseline)
    timing(docs[1::2], contender)
    doc = evaluate(docs)
    assert invariants(doc) == ([] if allowed else [GUARD])


def test_a_missing_frequency_does_not_match_an_explicit_unreported_value():
    docs = run()
    assert invariants(evaluate(docs)) == []
    timing(docs[1::2], "unreported")
    assert invariants(evaluate(docs)) == [GUARD]


def test_equal_sets_of_meters_and_devices_still_warn_once_each():
    docs = run(rounds=2)
    timing([docs[0], docs[3]], "per-call", "lab:a", 0)
    timing([docs[1], docs[2]], "per-call", "lab:b", 1)
    doc = evaluate(docs, min_rounds=2)
    (unit,) = doc["units"]
    assert unit["verdict"] == "regressed" and unit["unmatched_differences"] == []
    meters, resources = unit["caveats"]
    assert "Different meters for BM_W" in meters and "Different resource selections for BM_W" in resources
    for warning in (meters, resources):
        assert "baseline" in warning and "contender" in warning
    for name in ("lab:a", "lab:b"):
        assert meters.count(name) == 2
    for index in ("0", "1"):
        assert resources.count(f'"gpu_index":{index}') == 2
    assert doc == evaluate(json.loads(json.dumps(docs[::-1])), min_rounds=2)


def test_unreported_meter_names_do_not_count_but_are_shown():
    docs = run()
    timing(docs, "per-call")
    timing(docs[1::2], "per-call", "lab:a")
    assert "caveats" not in evaluate(docs)["units"][0]
    timing([docs[1]], "per-call", "lab:b")
    (warning,) = evaluate(docs)["units"][0]["caveats"]
    assert "baseline unreported" in warning and "lab:a" in warning and "lab:b" in warning


@pytest.mark.parametrize("gpu", [0, None])
def test_one_meter_on_different_or_unreported_devices_warns_only_about_resources(gpu):
    docs = variants_run(name="device", values=("cuda:0", "cuda:1"))
    timing(docs[::2], "per-call", "bx:torch-cuda", gpu)
    timing(docs[1::2], "per-call", "bx:torch-cuda", 1)
    doc = vevaluate(docs, parameter="device", baseline="cuda:0")
    assert not doc["local_only"] and not doc["failed_invariants"]
    (unit,) = doc["units"]
    (warning,) = unit["caveats"]
    assert "resource selections" in warning and "bench_truncate" in warning
    assert ('baseline {"gpu_index":0}' if gpu == 0 else "baseline unreported") in warning
    assert 'contender {"gpu_index":1}' in warning
    path = "/coordinates/resource_selection" + ("/gpu_index" if gpu == 0 else "")
    assert unit["unmatched_differences"] == [path]


def test_device_evidence_alone_cannot_define_environment_sides():
    docs = labeled(run(), ("same", "same"))
    timing(docs[::2], "per-call", "bx:torch-cuda", 0)
    timing(docs[1::2], "per-call", "bx:torch-cuda", 1)
    doc = compare.compare(docs, run_key="run", profile="environments", label="build", baseline="plain")
    assert invariants(doc) == ["sides-differ"] and doc["units"] == []


def test_dirty_and_timing_warnings_are_visible_together_without_changing_the_verdict():
    docs = run()
    dirty(docs, HEAD)
    before = evaluate(docs)
    timing(docs[::2], "none")
    timing(docs[1::2], "per-call", "bx:jax", 0)
    doc = evaluate(docs)
    (unit,) = doc["units"]
    assert unit["verdict"] == before["units"][0]["verdict"] == "regressed"
    assert doc["local_only"] and before["local_only"]
    assert unit["unmatched_differences"] == [
        "/coordinates/protocol/meter",
        "/coordinates/protocol/synchronization",
        "/coordinates/resource_selection",
    ]
    dirty_warning, meters, resources = unit["caveats"]
    assert dirty_warning == "contender: dirty-subject-tree"
    for caveat in (meters, resources):
        assert "BM_W" in caveat and "baseline" in caveat and "contender" in caveat
        assert "none" in caveat and "per-call" in caveat
    text = compare.render(doc)
    assert "[local-only]" in text
    assert f"  caveats: {dirty_warning}\n           {meters}\n           {resources}" in text


@pytest.mark.parametrize("field", ["timer", "gc", "identity", "benchmark_version"])
def test_other_matches_and_version_checks_still_apply(field):
    docs = run()
    timing(docs[::2], "none")
    timing(docs[1::2], "per-call", "lab:wait")
    for d in docs:
        head = d["revision"]["key"] == HEAD
        coords = d["coordinates"]
        if field == "identity":
            coords["environment"]["identity"]["runner"] = "other" if head else "host"
        elif field == "benchmark_version":
            coords["protocol"]["asv"] = {"benchmark_version": "new" if head else "old"}
        else:
            coords["protocol"][field] = "one" if head else "two"
    doc = evaluate(docs)
    if field == "benchmark_version":
        assert not doc["failed_invariants"] and doc["units"][0]["reason"] == "benchmark-changed"
    else:
        assert invariants(doc) == ["sides-agree"] and field in doc["failed_invariants"][0]["detail"]
