"""The order-side harness specs used by bx bench and bx compare."""

import re

import pytest

from benchx import adapters, harnesses
from benchx.errors import SessionError


def test_every_harness_has_a_runner_adapter():
    assert set(harnesses.HARNESSES) <= set(adapters.ADAPTERS)


def test_unknown_harness_is_refused():
    with pytest.raises(SessionError, match="no harness"):
        harnesses.get("no-such-harness")


def test_exact_filter_matches_names_exactly():
    assert harnesses.exact_filter([]) is None
    assert harnesses.exact_filter(["f", "a.b"]) == r"^(f|a\.b)$"


def test_exact_filter_lets_a_name_take_arguments():
    pattern = re.compile(harnesses.exact_filter(["time_sum", "m.C.time_x(1, 'a')"], arguments=True))
    for text in ("time_sum", "time_sum(10, 'a')", "m.C.time_x(1, 'a')"):
        assert pattern.search(text), text
    for text in ("time_sum_fast", "time_sum_fast(10)", "a.time_sum", "m.C.time_x(2, 'a')"):
        assert not pattern.search(text), text
    assert [h.name for h in harnesses.HARNESSES.values() if h.NAMES_TAKE_ARGUMENTS] == ["pyperf", "asv"]


@pytest.mark.parametrize("harness", list(harnesses.HARNESSES.values()))
def test_suite_entry_leaves_out_an_empty_filter(harness):
    assert harness.suite_entry("s") == {"adapter": harness.name, "suite": "s"}
    assert harness.suite_entry("s", "^x$")["filter"] == "^x$"


def test_google_benchmark_precision():
    gb = harnesses.GOOGLE_BENCHMARK
    assert gb.precision({}) == adapters.get("google-benchmark").default_precision()
    flags = gb.flags_to_precision(repetitions=3, min_time=0.25)
    precision = gb.precision(flags)
    assert (precision["repetitions"], precision["calibration"]) == (
        3,
        {"mode": "adaptive", "minimum_sample_seconds": 0.25},
    )


@pytest.mark.parametrize(
    "harness, flag", [(harnesses.GOOGLE_BENCHMARK, "processes"), (harnesses.PYPERF, "repetitions")]
)
def test_a_flag_the_harness_does_not_take_is_refused(harness, flag):
    with pytest.raises(SessionError, match=f"takes no --{flag}"):
        harness.flags_to_precision(**{flag: 2})


def test_unset_flags_are_not_refused():
    assert harnesses.PYPERF.flags_to_precision(repetitions=None) == {}


def test_pyperf_calibration_is_one_or_the_other():
    with pytest.raises(SessionError, match="both set calibration"):
        harnesses.PYPERF.flags_to_precision(min_time=0.1, loops=5)


def test_pyperf_precision_falls_back_to_its_defaults():
    assert harnesses.PYPERF.precision({}) == adapters.get("pyperf").default_precision()


def test_every_adapter_satisfies_harness_adapter_protocol():
    for adapter in adapters.ADAPTERS.values():
        assert isinstance(adapter, adapters.base.HarnessAdapter)


def test_harness_abc_cannot_be_instantiated():
    with pytest.raises(TypeError):
        harnesses.Harness()


def test_harness_exposes_adapter_capabilities():
    assert harnesses.GOOGLE_BENCHMARK.adapter is adapters.gbench
    assert not harnesses.GOOGLE_BENCHMARK.suite_is_source
    assert not harnesses.GOOGLE_BENCHMARK.supports_variants
    assert harnesses.PYPERF.suite_is_source and harnesses.PYPERF.supports_variants
    assert harnesses.ASV.suite_is_source and harnesses.ASV.supports_variants
    assert "wall-time" in harnesses.PYPERF.quantities
