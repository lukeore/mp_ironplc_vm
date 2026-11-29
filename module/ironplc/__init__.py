"""IronPLC runtime for MicroPython.

Executes an IronPLC bytecode container (.iplc) from RAM, one host-driven
scan cycle at a time. See spec/pyruntime_spec.md in the mp_ironplc_vm repository.

Usage:

    import ironplc

    rt = ironplc.Runtime(program_bytes)   # loads, validates, runs init
    rt.poke("Start", True)                # set variables by name
    rt.step(now_us)                       # run one scan at host time now_us
    value = rt.peek("Counter")            # read variables by name
"""

from .errors import ContainerError, IronplcError, Trap, UnsupportedError
from .vm import Runtime

__version__ = "0.1.2"

__all__ = [
    "Runtime",
    "IronplcError",
    "ContainerError",
    "UnsupportedError",
    "Trap",
]
