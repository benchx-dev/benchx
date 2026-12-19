"""benchx_params: asv's parameter conventions, shared by the adapters whose benchmarks take them."""

import gc
import re
import sys
import weakref
from pathlib import Path
from types import SimpleNamespace

import pytest

from benchx.adapters import asv_runtime, base
from benchx.adapters import benchx_params as params


def test_timing_metadata_records_the_clock_and_only_the_meters_name():
    class Clock:
        def __call__(self):
            return 0

    meter = SimpleNamespace(name="lab:stream", sync=lambda value: None, handle=object())
    assert params.timing_metadata(meter, Clock()) == {
        "benchx_timer": f"{Clock.__module__}.{Clock.__qualname__}",
        "benchx_synchronization": "per-call",
        "benchx_meter": "lab:stream",
    }
    assert params.timing_metadata(None) == {"benchx_timer": "perf_counter", "benchx_synchronization": "none"}


def test_stable_repr_drops_a_default_address_and_nothing_else():
    class Plain:
        pass

    class Own:
        def __repr__(self):
            return "<Own at 0x1234>"  # not the default repr, so it is the benchmark's own text

    assert "0x" not in params.stable_repr(Plain())
    assert params.stable_repr(Plain()).endswith("Plain object>")
    assert params.stable_repr(Own()) == "<Own at 0x1234>"
    assert [params.stable_repr(v) for v in (10, "a", None, (1, 2))] == ["10", "'a'", "None", "(1, 2)"]


def test_normalize_reads_a_flat_list_or_one_list_per_parameter():
    assert params.normalize([1, 2], ["n"]) == ([[1, 2]], ["n"], [["1", "2"]])
    assert params.normalize(([10, 100], ["a", "b"]), ["n", "key"]) == (
        [[10, 100], ["a", "b"]],
        ["n", "key"],
        [["10", "100"], ["'a'", "'b'"]],
    )
    assert params.normalize([], []) == ([], [], [])


def test_normalize_names_the_parameters_that_have_no_name():
    assert params.normalize([[1], [2]], [])[1] == ["param1", "param2"]
    assert params.normalize([[1], [2]], ["n"])[1] == ["n", "param2"]
    assert params.normalize([1], ["n", "unused"])[1] == ["n"]


def test_normalize_tells_equal_values_apart():
    assert params.normalize([[1, 1, 2, 1]], [])[2] == [["1 (0)", "1 (1)", "2", "1 (2)"]]


def test_combinations_are_in_product_order():
    values = [[1, 2], ["a", "b"]]
    assert [params.combination(values, i) for i in range(4)] == [(1, "a"), (1, "b"), (2, "a"), (2, "b")]


def test_the_runtime_loads_the_module_beside_it():
    assert Path(asv_runtime.params_.__file__) == Path(asv_runtime.__file__).with_name("benchx_params.py")


IDS = [["10", "100"], ["'a'", "'b'"]]  # what `normalize` gives for n in (10, 100) and key in ("a", "b")


def test_a_benchmark_without_parameters_is_one_case_named_for_it():
    assert params.expand("m.time_x", [], None) == [("m.time_x", None)]
    assert params.expand("m.time_x", [], r"time_x$") == [("m.time_x", None)]
    assert params.expand("m.time_x", [], "time_y") == []


def test_a_parametrized_benchmark_is_one_case_per_combination():
    assert params.expand("m.C.time_x", IDS, None) == [
        ("m.C.time_x-0", 0),
        ("m.C.time_x-1", 1),
        ("m.C.time_x-2", 2),
        ("m.C.time_x-3", 3),
    ]


def test_a_filter_is_searched_in_the_name_with_its_arguments():
    # `asv run --bench time_x` runs every combination; `time_x$` and a typo run none.
    assert [i for _, i in params.expand("m.C.time_x", IDS, "time_x")] == [0, 1, 2, 3]
    assert [i for _, i in params.expand("m.C.time_x", IDS, r"^m\.C\.time_x\(100, 'a'\)$")] == [2]
    assert [i for _, i in params.expand("m.C.time_x", IDS, r"\(100,")] == [2, 3]
    assert params.expand("m.C.time_x", IDS, "time_x$") == []
    assert params.expand("m.C.time_x", IDS, "time_y") == []


def test_a_filter_that_matches_only_the_name_is_noticed():
    assert params.matches_name_only("m.C.time_x", IDS, "time_x$")
    assert not params.matches_name_only("m.C.time_x", IDS, "time_y")
    assert not params.matches_name_only("m.time_x", [], "time_x$")  # nothing to put after the name
    assert not params.matches_name_only("m.C.time_x", IDS, None)


def test_a_filter_that_gives_the_arguments_in_the_wrong_order_is_noticed():
    """The part before the first `\\(` is the benchmark's name; what follows it selected nothing."""
    assert params.expand("m.C.time_x", IDS, r"C\.time_x\('a', 10\)") == []
    assert params.matches_name_only("m.C.time_x", IDS, r"C\.time_x\('a', 10\)")
    assert params.matches_name_only("m.C.time_x", IDS, r"^m\.C\.time_x\(100, 'c'\)$")
    assert not params.matches_name_only("m.C.time_x", IDS, r"C\.time_y\(10, 'a'\)")  # another benchmark
    assert not params.matches_name_only("m.C.time_x", IDS, r"\(10, ")  # no name to go by
    assert not params.matches_name_only("m.C.time_x", IDS, r"^\(10, ")
    assert not params.matches_name_only("m.C.time_x", IDS, r"(unbalanced\(10")  # not a regex: no hint, no error


def test_the_workload_of_a_case_comes_from_the_table_not_from_the_id():
    runnable = {
        "cases": {"m.C.time_x-2": ("m.C.time_x", 2), "m.time_y-1": ("m.time_y", None)},
        "benchmarks": {"m.C.time_x": {"params": IDS, "param_names": ["n", "key"]}, "m.time_y": {}},
    }
    assert base.parametrized_workload("m.C.time_x-2", runnable) == ("m.C.time_x", {"n": "100", "key": "'a'"})
    assert base.parametrized_workload("m.time_y-1", runnable) == ("m.time_y", {})  # a name that looks like -1


NAMES = [
    "bench_function_base.Partition.time_argpartition",
    "bench_function_base.Partition.time_partition",
    "bench_function_base.Sort.time_sort",
    "bench_linalg.Linalg.time_norm",
    "bench_ufunc.UFunc.time_add",
]


def test_a_slip_in_a_word_of_the_filter_finds_the_names_that_have_it():
    assert base.similar("Partiton", NAMES) == NAMES[:2]  # a class, as spelled in the names
    assert (
        base.similar("time_argpartiton", NAMES) == NAMES[:2]
    )  # a method: its own first (0.97), then time_partition (0.87)
    assert base.similar("bench_linalgg", NAMES) == [NAMES[3]]  # a module
    assert base.similar("partition", NAMES) == NAMES[:2]  # the case of a letter is no difference


def test_the_words_of_a_regex_are_what_is_compared():
    assert base.similar(r"^bench_function_base\.Partiton\.time_x\(10, 'a'\)$", NAMES) == NAMES[:2]
    assert base.similar(r"Partiton|time_ad\b", NAMES) == [NAMES[0], NAMES[1], NAMES[4]]  # 0.94, 0.94, then 0.93
    assert base.similar(r"\d+\.\w", NAMES) == []  # escapes and one letter say nothing


def test_nothing_is_similar_to_what_is_not_like_any_name():
    assert base.similar("zzzz", NAMES) == []
    assert base.similar(None, NAMES) == []
    assert base.similar("Partiton", []) == []


def test_the_most_similar_names_come_first_and_at_most_limit_are_returned():
    names = ["m.Alpha.time_a", "m.Alphb.time_a", "m.Alpxx.time_a", "m.Alpha.time_b"]
    assert base.similar("Alpha", names) == ["m.Alpha.time_a", "m.Alpha.time_b", "m.Alphb.time_a"]  # exact, then near
    assert base.similar("Alpha", names, limit=1) == ["m.Alpha.time_a"]


def test_the_note_names_the_benchmarks_it_means():
    found = [{"name": name, "param_names": ["n", "key"], "params": IDS} for name in "abcd"]
    note = base.name_only_note(found)
    assert "(a, b, c)" in note  # three at most
    assert "name(p0, p1)" in note
    # the first one's parameters, in order, and a case of it, each on a line of its own to be copied
    assert note.splitlines()[2:] == ["  a(n, key)", "for example:", "  a(10, 'a')"]


def test_search_name_is_exactly_what_expand_searches():
    """The session picks a case by this text, and the runner expands its filter against the same text."""
    one = [["'a'", "'b'"]]
    two = [["'a'", "'b'"], ["1", "2"]]
    dupes = [["1 (0)", "1 (1)"], ["'x'"]]
    assert params.search_name("f", one, 1) == "f('b')"
    assert params.search_name("f", two, 3) == "f('b', 2)"
    assert params.search_name("f", dupes, 1) == "f(1 (1), 'x')"
    assert params.search_name("f", [], None) == "f"  # a benchmark without parameters
    for ids in (one, two, dupes):
        for case, index in params.expand("f", ids, None):
            exactly = "^" + re.escape(params.search_name("f", ids, index)) + "$"
            assert params.expand("f", ids, exactly) == [(case, index)]
    assert params.expand("g", [], "^" + re.escape(params.search_name("g", [], None)) + "$") == [("g", None)]


@pytest.fixture
def restore_gc():
    before = gc.isenabled()
    yield
    gc.enable() if before else gc.disable()


@pytest.mark.parametrize("loops", [1, 5])
def test_timed_loop_reads_the_clock_once_before_and_once_after_the_calls(loops):
    calls, ticks = [], iter([100.0, 102.5])
    run = params.timed_loop(lambda *args: calls.append(args), (1, 2), timer=lambda: next(ticks))
    assert run(loops) == 2.5  # the two readings, nothing else
    assert calls == [(1, 2)] * loops  # the arguments are bound once and passed to every call


def test_timed_loop_passes_keyword_arguments_to_every_call():
    calls = []
    params.timed_loop(lambda *args, **kwargs: calls.append((args, kwargs)), (1,), kwargs={"x": 2})(3)
    assert calls == [((1,), {"x": 2})] * 3


def test_timed_loop_binds_nothing_for_a_call_without_arguments(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a call without arguments went through functools.partial")

    monkeypatch.setattr(params.functools, "partial", refuse)
    params.timed_loop(lambda: None, (), kwargs={})(2)


@pytest.mark.parametrize("loops", [1, 5])
def test_timed_loop_keeps_what_the_last_call_returned(loops):
    returned = iter(range(1, 100))
    run = params.timed_loop(lambda: next(returned))
    assert run.last is None
    run(loops)
    assert run.last == loops  # the calls returned 1, 2, ..., loops
    run(2)
    assert run.last == loops + 2


@pytest.mark.parametrize("before", [True, False])
def test_timed_loop_switches_the_collector_off_while_it_runs_and_back_as_it_was(restore_gc, before):
    seen = []
    gc.enable() if before else gc.disable()
    params.timed_loop(lambda: seen.append(gc.isenabled()))(3)
    assert seen == [False] * 3 and gc.isenabled() is before


@pytest.mark.parametrize("before", [True, False])
def test_timed_loop_with_keep_gc_leaves_the_collector_as_found(restore_gc, before):
    seen = []
    gc.enable() if before else gc.disable()
    params.timed_loop(lambda: seen.append(gc.isenabled()), keep_gc=True)(3)
    assert seen == [before] * 3 and gc.isenabled() is before


@pytest.mark.parametrize("names", [[], ["backend", "size"], ["renamed", "other"]])
def test_meter_for_gets_the_live_values_of_each_combination(names):
    lib = {"xp": "jax.numpy"}  # unhashable
    values, _, _ = params.normalize([[lib, {}], [10, 20]], names)
    source = SimpleNamespace(meter_for=lambda xp, n: "bx:jax" if xp is lib and n == 20 else None)
    assert [params.meter_choice([source], params.combination(values, i)) for i in range(4)] == [
        None,
        "bx:jax",
        None,
        None,
    ]


def test_the_first_meter_declaration_wins_including_none():
    absent = SimpleNamespace()
    fixed = SimpleNamespace(meter="bx:jax")
    selector = SimpleNamespace(meter_for=lambda: "bx:cupy")
    assert params.meter_choice([absent], ()) is None
    assert params.meter_choice([absent, selector, fixed], ()) == "bx:cupy"
    assert params.meter_choice([fixed, selector], ()) == "bx:jax"
    assert params.meter_choice([SimpleNamespace(meter=None), fixed], ()) is None
    fixed.meter_for = lambda: None
    assert params.meter_choice([selector, fixed], ()) == "bx:cupy"
    with pytest.raises(ValueError, match="meter and meter_for"):
        params.meter_choice([fixed], ())
    with pytest.raises(TypeError, match="meter_for must be callable"):
        params.meter_choice([SimpleNamespace(meter_for=None)], ())


def test_only_the_selected_builtin_is_imported(monkeypatch):
    waits = []
    monkeypatch.setitem(sys.modules, "jax", SimpleNamespace(block_until_ready=waits.append))
    monkeypatch.setitem(sys.modules, "cupy", None)
    monkeypatch.setitem(sys.modules, "torch", None)
    module = SimpleNamespace(benchx_register_meters=lambda registry: pytest.fail("unexpected hook"))
    assert params.resolve_meter(None, module) is None
    meter = params.resolve_meter("bx:jax", module)
    tree = {"x": [object(), object()]}
    meter.sync(tree)
    assert meter.name == "bx:jax" and waits == [tree] and waits[0] is tree
    with pytest.raises(ValueError, match="unknown meter"):
        params.resolve_meter("bx:missing", module)


@pytest.mark.parametrize("name, library", [("bx:jax", "jax"), ("bx:torch-cuda", "torch"), ("bx:cupy", "cupy")])
def test_unavailable_meter_names_the_library(monkeypatch, name, library):
    monkeypatch.setitem(sys.modules, library, None)
    with pytest.raises(ImportError, match=f"{name}.*{library}"):
        params.resolve_meter(name)


@pytest.mark.parametrize("choice", ["bx:cupy", "lab:cupy-stream", "instance"])
def test_cupy_stream_is_captured_once_per_case(monkeypatch, choice):
    captures, waits, hooks = [], [], []

    def get_current_stream():
        captured = cupy.cuda.device
        captures.append(captured)
        return SimpleNamespace(synchronize=lambda: waits.append(captured))

    cupy = SimpleNamespace(cuda=SimpleNamespace(get_current_stream=get_current_stream))
    monkeypatch.setitem(sys.modules, "cupy", cupy)

    class CuPyStreamMeter:
        name = "lab:cupy-stream"

        def __init__(self):
            self.stream = cupy.cuda.get_current_stream()

        def sync(self, value):
            self.stream.synchronize()

    def register(registry):
        hooks.append(cupy.cuda.device)
        registry.register(CuPyStreamMeter())

    module = SimpleNamespace(benchx_register_meters=register)
    meters = []
    for device in [0, 1]:
        cupy.cuda.device = device
        meters.append(params.resolve_meter(CuPyStreamMeter() if choice == "instance" else choice, module))
    assert hooks == ([0, 1] if choice == "lab:cupy-stream" else [])
    for meter in meters:
        assert meter.name == ("bx:cupy" if choice == "bx:cupy" else "lab:cupy-stream")
        meter.sync(None)
        meter.sync(object())
    assert captures == [0, 1] and waits == [0, 0, 1, 1]
    with pytest.raises(ValueError, match="unknown meter 'lab:cupy-stream'"):
        params.resolve_meter("lab:cupy-stream", SimpleNamespace())


def test_torch_wait_uses_the_current_device_and_takes_no_arguments(monkeypatch):
    waits = []
    cuda = SimpleNamespace(synchronize=lambda: waits.append(cuda.device))
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(cuda=cuda))
    for device in [0, 1]:
        cuda.device = device
        meter = params.resolve_meter("bx:torch-cuda")
        assert meter.name == "bx:torch-cuda"
        meter.sync(None)
        meter.sync(object())
    assert waits == [0, 0, 1, 1]


@pytest.mark.parametrize(
    "obj, error, message",
    [
        (object(), TypeError, "instance"),
        (SimpleNamespace(name=2), TypeError, "string name"),
        (SimpleNamespace(name=" "), TypeError, "nonempty"),
        (SimpleNamespace(name="bx:jax", sync=str), ValueError, "reserved"),
        (SimpleNamespace(name="pad ", sync=str), ValueError, "whitespace"),
        (SimpleNamespace(name="two\nlines", sync=str), ValueError, "newlines"),
        (SimpleNamespace(name="bad", sync=42), TypeError, "callable sync"),
        (SimpleNamespace(name="bad", sync=lambda: None), TypeError, "accept sync"),
        (type("NotAnInstance", (), {"name": "lab:class", "sync": str}), TypeError, "instance"),
    ],
)
def test_invalid_meter_instances_fail_even_in_an_unused_registration(obj, error, message):
    with pytest.raises(error, match=message):
        params.resolve_meter(obj)
    module = SimpleNamespace(benchx_register_meters=lambda registry: registry.register(obj))
    with pytest.raises(error, match=message):
        params.resolve_meter("lab:other", module)


def test_duplicate_registration_and_invalid_hook_are_refused():
    def register(registry):
        meter = SimpleNamespace(name="lab:example", sync=lambda value: None)
        registry.register(meter)
        registry.register(meter)

    with pytest.raises(ValueError, match="duplicate meter name 'lab:example'"):
        params.resolve_meter("lab:example", SimpleNamespace(benchx_register_meters=register))
    with pytest.raises(TypeError, match="benchx_register_meters must be callable"):
        params.resolve_meter("lab:example", SimpleNamespace(benchx_register_meters=None))


def test_a_registration_does_not_outlive_its_case():
    # Some extension callables (like str) have no inspectable signature.
    meter = SimpleNamespace(name="lab:example", sync=str)
    module = SimpleNamespace(benchx_register_meters=lambda registry: registry.register(meter))
    assert params.resolve_meter("lab:example", module) is meter
    module.benchx_register_meters = lambda registry: None
    with pytest.raises(ValueError, match="unknown meter 'lab:example'"):
        params.resolve_meter("lab:example", module)


@pytest.mark.parametrize("loops", [1, 17])
@pytest.mark.parametrize("synchronized", [False, True])
def test_each_wait_is_inside_the_two_clock_readings(loops, synchronized):
    events, values = [], []
    now = 0

    def clock():
        events.append("clock")
        assert run.last is None  # even at the closing read
        return now

    def target(x, *, meter):
        nonlocal now
        assert (x, meter) == (42, "target argument")
        events.append("call")
        now += 2
        values.append(object())
        return values[-1]

    def wait(value):
        nonlocal now
        assert value is values[-1]
        events.append("wait")
        now += 3
        return object()  # the wait cannot replace the result

    meter = SimpleNamespace(sync=wait) if synchronized else None
    run = params.timed_loop(target, (42,), clock, kwargs={"meter": "target argument"}, meter=meter)
    if synchronized:
        meter.sync = None  # bound when constructing the loop
    assert run(loops) == (5 if synchronized else 2) * loops
    assert events == ["clock", *(["call", "wait"] if synchronized else ["call"]) * loops, "clock"]
    assert run.last is values[-1]


def test_device_wait_receives_none_every_time():
    waits = []
    run = params.timed_loop(lambda: None, meter=SimpleNamespace(sync=waits.append))
    run(3)
    run(1)
    assert waits == [None] * 4 and run.last is None


def test_a_wait_releases_intermediate_results_before_the_next_call():
    class Result:
        pass

    seen = []

    def target():
        assert not any(ref() is not None for ref in seen)
        return Result()

    run = params.timed_loop(target, meter=SimpleNamespace(sync=lambda value: seen.append(weakref.ref(value))))
    run(4)
    assert len(seen) == 4 and seen[-1]() is run.last


@pytest.mark.parametrize("before", [False, True])
@pytest.mark.parametrize("keep_gc", [False, True])
@pytest.mark.parametrize("fail", ["call", "wait", None])
@pytest.mark.parametrize("loops", [1, 3])
def test_synchronized_calls_and_waits_share_gc_policy_even_on_error(restore_gc, before, keep_gc, fail, loops):
    seen = []

    def step(name):
        seen.append((name, gc.isenabled()))
        if name == fail:
            raise RuntimeError(name)

    run = params.timed_loop(lambda: step("call"), keep_gc=keep_gc, meter=SimpleNamespace(sync=lambda v: step("wait")))
    gc.enable() if before else gc.disable()
    if fail:
        with pytest.raises(RuntimeError, match=fail):
            run(loops)
        assert run.last is None
    else:
        run(loops)
    assert gc.isenabled() is before
    expected = ["call"] if fail == "call" else ["call", "wait"] * (1 if fail else loops)
    assert seen == [(name, before and keep_gc) for name in expected]
