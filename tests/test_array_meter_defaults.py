"""The opt-in pytest defaults fixture and its array policy, using CPU stand-ins."""

import sys
from types import SimpleNamespace

import pytest

from benchx.adapters import pytest_runtime as rt
from benchx.pytest import select_array_meter


@pytest.fixture
def arrays(monkeypatch):
    class Tensor:
        def __init__(self, kind, index=0):
            self.device = SimpleNamespace(type=kind, index=index)

    class CuPyArray:
        device = SimpleNamespace(id=0)

    class JaxArray:
        pass

    class NumPyArray:
        pass

    monkeypatch.setitem(
        sys.modules, "torch", SimpleNamespace(Tensor=Tensor, cuda=SimpleNamespace(current_device=lambda: 0))
    )
    runtime = SimpleNamespace(getDevice=lambda: 0)
    monkeypatch.setitem(sys.modules, "cupy", SimpleNamespace(ndarray=CuPyArray, cuda=SimpleNamespace(runtime=runtime)))
    monkeypatch.setitem(sys.modules, "jax", SimpleNamespace(Array=JaxArray))
    monkeypatch.setitem(sys.modules, "numpy", SimpleNamespace(ndarray=NumPyArray))
    return SimpleNamespace(
        cpu=Tensor("cpu"),
        gpu=Tensor("cuda"),
        other=Tensor("cuda", 1),
        cupy=CuPyArray(),
        jax=JaxArray(),
        numpy=NumPyArray(),
    )


def test_array_policy(arrays):
    assert select_array_meter((1, arrays.numpy), {}) is None
    assert select_array_meter((arrays.cpu,), {}) is None
    assert select_array_meter((), {"x": arrays.gpu}) == "bx:torch-cuda"
    assert select_array_meter((arrays.cupy, arrays.cupy), {}) == "bx:cupy"
    assert select_array_meter((arrays.jax,), {}) == "bx:jax"

    class Unknown:
        __array_namespace__ = None

    for args in [
        (),
        (2, 3),
        (arrays.other,),
        (arrays.gpu, arrays.cpu),
        (arrays.numpy, arrays.cpu),
        (arrays.numpy, arrays.cupy),
        (Unknown(), arrays.cpu),
    ]:
        with pytest.raises(ValueError, match="benchmark.meter"):
            select_array_meter(args, {})

    arrays.cupy.device.id = 1
    with pytest.raises(ValueError, match="another device"):
        select_array_meter((arrays.cupy,), {})


def _fixture(**defaults):
    runner = SimpleNamespace(
        metadata={},
        args=SimpleNamespace(calibrate_loops=False, recalibrate_loops=False),
        bench_time_func=lambda case, run: (run(2), run(3)),
    )
    node = SimpleNamespace(name="test", module=None)
    return rt.Fixture(runner, "case", node, defaults=SimpleNamespace(**defaults))


@pytest.mark.parametrize("disable", [False, True])
def test_local_override_suppresses_suite_selector(disable):
    benchmark = _fixture(meter_for=lambda *_: pytest.fail("unexpected selection"))
    waits = []
    benchmark.meter = None if disable else SimpleNamespace(name="lab:cpu", sync=waits.append)
    assert benchmark(abs, -1) == 1
    assert waits == ([] if disable else [1] * 5)


@pytest.mark.parametrize("pedantic", [False, True])
def test_local_selector_receives_target_arguments_once(pedantic):
    seen = []
    benchmark = _fixture(meter="unused")
    benchmark.meter_for = lambda args, kwargs: seen.append((args, kwargs))

    def target(x, *, meter, meter_for):
        return x + meter + meter_for

    kwargs = {"meter": 2, "meter_for": 3}
    if pedantic:
        assert benchmark.pedantic(target, args=(1,), kwargs=kwargs, teardown=lambda *a, **k: None) == 6
    else:
        assert benchmark(target, 1, **kwargs) == 6
    assert seen == [((1,), kwargs)]
    with pytest.raises(RuntimeError, match="meter_for"):
        benchmark.meter_for = select_array_meter


@pytest.mark.parametrize("local", [True, False])
def test_conflicting_declarations(local):
    if local:
        benchmark = _fixture()
        benchmark.meter_for = select_array_meter
        benchmark.meter = None
    else:
        benchmark = _fixture(meter=None, meter_for=select_array_meter)
    with pytest.raises(ValueError, match="same level"):
        benchmark(abs, -1)


def test_pedantic_dynamic_setup_needs_fixed_choice():
    benchmark = _fixture(meter_for=select_array_meter)
    with pytest.raises(ValueError, match="explicit benchmark.meter"):
        benchmark.pedantic(abs, setup=lambda: pytest.fail("unexpected setup"))
