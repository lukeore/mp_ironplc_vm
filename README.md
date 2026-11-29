# mp_ironplc_vm

[![tests](https://github.com/lukeore/mp_ironplc_vm/actions/workflows/tests.yml/badge.svg)](https://github.com/lukeore/mp_ironplc_vm/actions/workflows/tests.yml)

A pure-Python VM for [IronPLC](https://www.ironplc.com) bytecode, for
MicroPython. Write a PLC program in IEC 61131-3 Structured Text, compile it
with IronPLC, and run the compiled `.iplc` file inside your own MicroPython
program on a microcontroller. Your program owns the clock and the I/O: it
calls the VM once per scan and exchanges inputs and outputs with it as bytes.

This is an independent project. It is not affiliated with or endorsed by the
IronPLC project; please report problems here, not to IronPLC.

- **`module/`**: the `ironplc` MicroPython module. See
  [module/README.md](module/README.md) for the full API, the
  `proc_in`/`proc_out` process-image convention and testing.
- **`simulator/`**: a desktop (CPython) command-line harness: live
  process-image hex view, variable read/write, interactive scanning.
- **`spec/`**: the runtime specification
  ([spec/pyruntime_spec.md](spec/pyruntime_spec.md)), the authoritative list
  of what is supported.
- **`examples/`**: a small Structured Text program and its compiled `.iplc`.

## What it runs

An integer subset of IEC 61131-3: `BOOL`, the 8/16/32-bit integer and bit
string types, `TIME`, arrays, structures, enumerations, functions and function
blocks, and the standard timers, counters, edge and bistable blocks. Not
supported: `REAL`/`LREAL`, 64-bit types, strings, calendar types and
`REF_TO`. One task, up to 16 KiB of code and constants, 1 KiB of operand
stack. A program outside this subset is rejected when it is loaded, with an
error naming what is unsupported; it never runs half-way.

## Compatibility

- **IronPLC:** container format version 4, developed against IronPLC commit
  [`1f8550d`](https://github.com/ironplc/ironplc/tree/1f8550dbc4ef62daa3c81cacd20916fd3ca0f99d).
  A newer compiler may produce containers this VM does not accept yet.
- **MicroPython:** tested with v1.29.0 (webassembly port). The module also
  compiles cleanly to `.mpy` with mpy-cross v1.29.0. Testing on rp2 hardware
  is in progress.
- **CPython:** 3.9 or later, for the tests and the simulator.

## Quick start

From the repository root:

```bash
# Run the test suite (CPython)
python -m unittest discover -s module/tests

# Run the example in the simulator
python simulator/simulator.py examples/program.iplc
```

## Compiling a program

With the IronPLC command-line compiler
([installation](https://www.ironplc.com/quickstart/installation.html)):

```bash
ironplcc compile main.st --output main.iplc
```

Or in the browser at [playground.ironplc.com](https://playground.ironplc.com).
The playground does not offer a download, but pasting this into the browser's
developer console compiles the editor contents and saves `program.iplc`:

```javascript
const m = await import('/pkg/ironplc_playground.js');
await m.default();
const src = document.getElementById('editor').value;
const res = JSON.parse(m.compile(src, "", "", ""));
if (!res.ok) { console.log(res.diagnostics); throw new Error("compile failed"); }
const bytes = Uint8Array.from(atob(res.bytecode), c => c.charCodeAt(0));
const a = Object.assign(document.createElement('a'), {
  href: URL.createObjectURL(new Blob([bytes])), download: 'program.iplc' });
a.click();
```

Reading and writing variables by name, and the `proc_in`/`proc_out` images,
need the container's debug (name) section.

## Installing on a board

With [mpremote](https://docs.micropython.org/en/latest/reference/mpremote.html),
either straight from GitHub:

```bash
mpremote mip install github:lukeore/mp_ironplc_vm
```

or from a clone:

```bash
mpremote cp -r module/ironplc :lib/
```

Both put the package in `/lib/ironplc/`. If you have run the tests, delete
`module/ironplc/__pycache__/` before copying, so it doesn't go to the board
too. Copy your compiled program alongside, for example
`mpremote cp main.iplc :`. For faster imports and less RAM, compile the
module with `mpy-cross` and copy the `.mpy` files instead; mpy-cross must
match the board's MicroPython version.

## Embedding it

The host runs the scan loop. Pass `step()` a time in microseconds that only
ever increases; build it from `ticks_diff`, because `ticks_us()` itself wraps.

```python
import time
import ironplc

with open("main.iplc", "rb") as f:
    rt = ironplc.Runtime(f.read())      # validates and runs the init code

SCAN_MS = 10
now_us, last = 0, time.ticks_us()
while True:
    t = time.ticks_us()
    now_us += time.ticks_diff(t, last)
    last = t
    rt.image_write("proc_in", read_inputs())      # your I/O -> program
    try:
        rt.step(now_us)                           # one scan
    except ironplc.Trap as e:                     # e.g. divide by zero
        print("PLC stopped:", e.v_code, e)        # the runtime stays faulted
        break
    write_outputs(rt.image_read("proc_out"))      # program -> your I/O
    time.sleep_ms(SCAN_MS)
```

`read_inputs()` and `write_outputs()` are yours. Each element or field of
`proc_in`/`proc_out` is one little-endian 8-byte slot; see
[module/README.md](module/README.md).

## Status

Version 0.1.0. On every push and pull request, CI runs the test suite under
CPython 3.9 and 3.13, including golden containers from IronPLC checked
against the Rust VM's results, runs the example in the simulator, and
compiles the module with mpy-cross v1.29.0. The API may
still change before 1.0.

## Origin and license

The runtime targets the IronPLC bytecode container format and was developed
against the [ironplc/ironplc](https://github.com/ironplc/ironplc) compiler
and VM sources. The MicroPython runtime and the simulator are by Luke Orehawa.
The test fixtures under `module/tests/fixtures/` originate from the IronPLC
repository, so the IronPLC copyright notice (Garret Fick) is kept alongside.

MIT licensed; see [LICENSE](LICENSE).
