"""Optional array meter policy. Import array_meter_defaults as benchx_meter_defaults in conftest.py."""

import sys
from itertools import chain
from types import SimpleNamespace

import pytest


@pytest.fixture
def array_meter_defaults():
    """Select a built-in meter from direct target arguments in this suite."""
    return SimpleNamespace(meter_for=select_array_meter)


def select_array_meter(args, kwargs):
    """Inspect arrays from already loaded libraries without importing an array stack.

    Use a fixed meter if inputs do not describe the target's execution context.
    No inputs are moved and no trial call is made.
    """
    cupy = sys.modules.get("cupy")
    torch = sys.modules.get("torch")
    jax = sys.modules.get("jax")
    numpy = sys.modules.get("numpy")

    # Keep the library in the key so even NumPy mixed with CPU Torch is ambiguous.
    choices = set()
    for x in chain(args, kwargs.values()):
        if isinstance(x, getattr(cupy, "ndarray", ())):
            if x.device.id != cupy.cuda.runtime.getDevice():
                raise ValueError("CuPy input is on another device. Set benchmark.meter explicitly.")
            choices.add(("cupy", "bx:cupy"))
        elif isinstance(x, getattr(torch, "Tensor", ())):
            if x.device.type == "cpu":
                choices.add(("torch", None))
            elif x.device.type == "cuda" and x.device.index == torch.cuda.current_device():
                choices.add(("torch", "bx:torch-cuda"))
            else:
                raise ValueError("Unsupported or non-current Torch device. Set benchmark.meter explicitly.")
        elif isinstance(x, getattr(jax, "Array", ())):
            choices.add(("jax", "bx:jax"))
        elif isinstance(x, getattr(numpy, "ndarray", ())):
            choices.add(("numpy", None))
        elif hasattr(type(x), "__array_namespace__") or hasattr(type(x), "__cuda_array_interface__"):
            raise ValueError("Unrecognized array input. Set benchmark.meter explicitly.")

    if not choices:
        raise ValueError("No recognized array input. Set benchmark.meter explicitly, including None for CPU work.")
    if len(choices) > 1:
        raise ValueError("Mixed array backends or devices. Set benchmark.meter explicitly.")
    return choices.pop()[1]
