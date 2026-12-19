"""Optional checks on real CUDA devices. Each library is independent.

The same contracts are tested without any accelerator packages in test_params
and the adapter tests. Keep CUDA imports out of collection and out of those tests.
"""

import json
import os
import sys
import textwrap
from pathlib import Path

import pytest

from benchx import cli
from benchx.adapters import benchx_params as params
from conftest import git


@pytest.fixture
def cupy():
    cp = pytest.importorskip("cupy", exc_type=ImportError)
    if cp.cuda.runtime.is_hip:
        pytest.skip("This CuPy build targets HIP")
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
    try:
        devices = jax.devices("cuda")
    except RuntimeError as exc:
        pytest.skip(f"JAX cannot access CUDA: {exc}")
    if not devices:
        pytest.skip("JAX has no CUDA device")
    return jax


def test_cupy_waits_for_the_captured_non_default_stream(cupy):
    for index in range(min(cupy.cuda.runtime.getDeviceCount(), 2)):
        with cupy.cuda.Device(index):
            stream = cupy.cuda.Stream(non_blocking=True)
            with stream:
                meter = params.resolve_meter("bx:cupy")
                x = cupy.ones((64, 64), dtype=cupy.float32)
                stream.synchronize()

            def matmul(x, stream):
                with stream:
                    return x @ x, stream.record()

            # Each call leaves the captured stream before the meter waits.
            assert cupy.cuda.get_current_stream() != stream
            run = params.timed_loop(matmul, (x, stream), meter=meter)
            run(3)
            result, ready = run.last
            assert ready.done and result.device.id == index
            assert float(result[0, 0]) == 64


def test_torch_waits_on_the_current_cuda_device(torch):
    for index in range(min(torch.cuda.device_count(), 2)):
        with torch.cuda.device(index):
            meter = params.resolve_meter("bx:torch-cuda")
            stream = torch.cuda.Stream()
            x = torch.ones((64, 64), device="cuda")
            torch.cuda.synchronize()

            def matmul(x, stream):
                with torch.cuda.stream(stream):
                    result = x @ x
                    ready = torch.cuda.Event()
                    ready.record()
                    return result, ready

            run = params.timed_loop(matmul, (x, stream), meter=meter)
            run(3)
            result, ready = run.last
            assert ready.query() and result.device.index == index
            assert result[0, 0].item() == 64


def test_jax_waits_for_the_leaves_of_a_cuda_result(jax):
    import jax.numpy as jnp

    meter = params.resolve_meter("bx:jax")
    for device in jax.devices("cuda")[:2]:
        with jax.default_device(device):
            x = jnp.ones((64, 64), dtype=jnp.float32)
            x.block_until_ready()
            run = params.timed_loop(lambda x: {"products": [x @ x, (x * x,)]}, (x,), meter=meter)
            run(3)
            result = run.last
            assert all(a.is_ready() and a.devices() == {device} for a in jax.tree_util.tree_leaves(result))
            assert float(result["products"][0][0, 0]) == 64


def _run_cuda_case(tmp, monkeypatch, target, meter):
    # The child interpreter is found on PATH. Use the same libraries as the fixture.
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent), prepend=os.pathsep)
    flags = ["--processes", "1", "--values", "2", "--loops", "3", "--warmups", "1"]
    assert cli.main(["bench", *target, "--no-project", "--no-ingest", "--run-key", "cuda", *flags]) == cli.EXIT_OK
    out = tmp / "results" / "cuda"
    (native,) = out.rglob("*.native.json")
    md = json.loads(native.read_text())["metadata"]
    assert md["benchx_meter"] == meter and md["benchx_synchronization"] == "per-call"
    (result,) = out.glob("*wall-time*.json")
    doc = json.loads(result.read_text())
    coords = doc["coordinates"]
    assert coords["protocol"]["meter"] == meter and coords["protocol"]["synchronization"] == "per-call"
    assert coords["protocol"]["timer"] == "perf_counter"
    assert "resource_selection" not in coords
    measurement = doc["measurement"]
    assert measurement["status"] == "success" and len(measurement["observations"]) == 2


def test_pyperf_worker_waits_for_a_jax_numpy_tree_on_cuda(tmp, monkeypatch, jax):
    (tmp / "suite.py").write_text(
        textwrap.dedent("""
        import jax
        import jax.numpy as jnp

        with jax.default_device(jax.devices("cuda")[0]):
            x = jnp.ones((64, 64), dtype=jnp.float32).block_until_ready()

        def bench_square(n):
            return {"squares": [x * x, x @ x], "size": n}

        bench_square.params = [64]
        bench_square.meter_for = lambda n: "bx:jax"
    """)
    )
    _run_cuda_case(tmp, monkeypatch, ["suite.py"], "bx:jax")


def test_asv_worker_captures_the_cupy_stream_selected_in_setup(tmp, monkeypatch, cupy):
    suite = tmp / "benchmarks"
    suite.mkdir()
    (suite / "__init__.py").write_text("")
    (suite / "stream.py").write_text(
        textwrap.dedent("""
        import cupy

        class Matmul:
            setup_scope = "sample"

            def setup(self):
                if not hasattr(self, "stream"):
                    self.stream = cupy.cuda.Stream(non_blocking=True)
                self.previous = cupy.cuda.get_current_stream()
                self.stream.use()
                self.x = cupy.ones((64, 64), dtype=cupy.float32)
                self.stream.synchronize()
                self.meter = "bx:cupy"

            def time_matmul(self):
                assert cupy.cuda.get_current_stream() == self.stream
                return self.x @ self.x

            def teardown(self):
                self.previous.use()
                assert self.stream.done
    """)
    )
    _run_cuda_case(tmp, monkeypatch, [".", "--adapter", "asv", "--suite", "benchmarks"], "bx:cupy")


def test_pytest_worker_waits_for_torch_on_the_current_cuda_device(tmp, monkeypatch, torch):
    suite = tmp / "benchmarks"
    suite.mkdir()
    (suite / "test_gpu.py").write_text(
        textwrap.dedent("""
        import pytest
        import torch

        @pytest.fixture
        def xp_bench(benchmark):
            benchmark.meter = "bx:torch-cuda"
            return benchmark

        def test_matmul(xp_bench):
            with torch.cuda.device(min(1, torch.cuda.device_count() - 1)):
                x = torch.ones((64, 64), device="cuda")
                torch.cuda.synchronize()
                result = xp_bench.pedantic(torch.matmul, args=(x, x))
                assert result.device.index == torch.cuda.current_device()
                assert result[0, 0].item() == 64
    """)
    )
    _run_cuda_case(tmp, monkeypatch, ["benchmarks", "--adapter", "pytest-benchmark"], "bx:torch-cuda")


def test_torch_cpu_and_cuda_variants_compare_with_a_meter_warning(tmp, monkeypatch, torch, capsys):
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent), prepend=os.pathsep)
    (tmp / "suite.py").write_text(
        textwrap.dedent("""
        def prepare(device):
            import torch
            global x
            x = torch.ones((64, 64), device=device)
            if device == "cuda":
                torch.cuda.synchronize()
                return "bx:torch-cuda"

        def bench_matmul(device):
            return x @ x

        bench_matmul.params = ["cpu", "cuda"]
        bench_matmul.param_names = ["device"]
        bench_matmul.meter_for = prepare
    """)
    )
    git(tmp, "init", "-q")
    git(tmp, "add", "suite.py")
    git(tmp, "commit", "-qm", "suite")
    flags = ["--processes", "1", "--values", "2", "--loops", "3", "--warmups", "1"]
    target = ["compare", ".", "--profile", "variants", "--adapter", "pyperf", "--suite", "suite.py"]
    options = ["--baseline", "'cpu'", "--no-project", "--no-ingest", "--rounds", "2", "--min-rounds", "2", "--json"]
    assert cli.main([*target, *options, *flags]) == cli.EXIT_OK
    doc = json.loads(capsys.readouterr().out)
    assert not doc["failed_invariants"]
    (unit,) = doc["units"]
    assert unit["details"]["rounds"] == 2
    (warning,) = unit["caveats"]
    assert "baseline none" in warning and "bx:torch-cuda" in warning and "per-call" in warning
