# mp_ironplc_vm

A pure-Python [IronPLC](https://www.ironplc.com) bytecode VM for MicroPython,
with a desktop command-line simulator.

- **`module/`** — the `ironplc` MicroPython module: loads a standard `.iplc`
  container from RAM and executes it one host-driven scan at a time. See
  [module/README.md](module/README.md) for the API, the `proc_in`/`proc_out`
  process-image convention, and testing instructions.
- **`simulator/`** — a desktop (CPython) command-line harness: live
  process-image hex view, variable read/write, interactive scanning.
- **`spec/`** — the runtime specification
  ([spec/pyruntime_spec.md](spec/pyruntime_spec.md)).

## Quick start

```bash
# Run the test suite (CPython)
cd module
python -m unittest discover -s tests

# Run a program in the simulator
python simulator/simulator.py path/to/program.iplc
```

## Origin and license

The runtime targets the IronPLC bytecode container format and was developed
against the [ironplc/ironplc](https://github.com/ironplc/ironplc) compiler
and VM sources. MIT licensed; see [LICENSE](LICENSE) (the IronPLC project's
license, carried with this derived work). The test fixtures under
`module/tests/fixtures/` originate from the IronPLC repository.
