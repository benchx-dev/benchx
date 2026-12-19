"""Optional checks on real CUDA devices. Each library is independent.

The same contracts are tested without any accelerator packages in test_params
and the adapter tests. Keep CUDA imports out of collection and out of those tests.
"""

import pytest

from benchx.adapters import benchx_params as params


@pytest.fixture
def cupy():
    cp = pytest.importorskip("cupy", exc_type=ImportError)
    try:
        count = cp.cuda.runtime.getDeviceCount()
    except cp.cuda.runtime.CUDARuntimeError as exc:
        pytest.skip(f"CuPy cannot access CUDA: {exc}")
    if not count:
        pytest.skip("CuPy has no CUDA device")
    return cp


@pytest.fixture
def torch():
    torch = pytest.importorskip("torch", exc_type=ImportError)
    if not torch.version.cuda or not torch.cuda.is_available():
        pytest.skip("Torch has no CUDA device")
    return torch


@pytest.fixture
def jax(monkeypatch):
    # Leave room for other workers and libraries on a shared card.
    monkeypatch.setenv("XLA_PYTHON_CLIENT_PREALLOCATE", "false")
    jax = pytest.importorskip("jax", exc_type=ImportError)
    if not any(d.platform == "gpu" and "cuda" in d.client.platform_version.lower() for d in jax.devices()):
        pytest.skip("JAX has no CUDA device")
    return jax


def test_cupy_waits_for_the_captured_non_default_stream(cupy):
    for index in range(min(cupy.cuda.runtime.getDeviceCount(), 2)):
        with cupy.cuda.Device(index):
            stream = cupy.cuda.Stream(non_blocking=True)
            with stream:
                meter = params.resolve_meter("bx:cupy")
                x = cupy.ones((64, 64), dtype=cupy.float32)
                result = x @ x
                ready = stream.record()
            # The captured stream still owns the work after leaving its context.
            assert cupy.cuda.get_current_stream() != stream
            meter.sync(None)
            assert ready.done and result.device.id == index
            assert float(result[0, 0]) == 64


def test_torch_waits_on_the_current_cuda_device(torch):
    for index in range(min(torch.cuda.device_count(), 2)):
        with torch.cuda.device(index):
            meter = params.resolve_meter("bx:torch-cuda")
            with torch.cuda.stream(torch.cuda.Stream()):
                x = torch.ones((64, 64), device="cuda")
                result = x @ x
                ready = torch.cuda.Event()
                ready.record()
            meter.sync(None)
            assert ready.query() and result.device.index == index
            assert result[0, 0].item() == 64


def test_jax_waits_for_the_leaves_of_a_cuda_result(jax):
    import jax.numpy as jnp

    meter = params.resolve_meter("bx:jax")
    for device in jax.devices("cuda")[:2]:
        with jax.default_device(device):
            x = jnp.ones((64, 64), dtype=jnp.float32)
            result = {"products": [x @ x, (x * x,)]}
            meter.sync(result)
            assert all(a.is_ready() and a.devices() == {device} for a in jax.tree.leaves(result))
            assert float(result["products"][0][0, 0]) == 64
