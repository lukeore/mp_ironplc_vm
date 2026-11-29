# ironplc — MicroPython runtime module

A pure-Python implementation of the IronPLC bytecode VM for embedding in a
MicroPython program on an embedded target. Implements
[pyruntime_spec.md](../spec/pyruntime_spec.md).

## Usage

```python
import ironplc

rt = ironplc.Runtime(program_bytes)   # load a standard .iplc from RAM
rt.poke("Start", True)                # write a variable by name
rt.step(now_us)                       # run one scan at host time (µs)
value = rt.peek("Counter")            # read a variable by name
```

- `Runtime(program)` parses and validates the container, then runs each
  program instance's init function once. Raises `ContainerError` (V6002) for
  a malformed container and `UnsupportedError` for anything outside the
  supported language surface (floats, 64-bit types, strings, calendar types,
  multiple tasks, >16 KiB of code+constants, >1024 B of operand stack).
- `step(now_us)` runs exactly one scan cycle. `now_us` is the sole time
  source (timers never read a clock). A VM trap raises `Trap` carrying its
  V-code; afterwards the runtime is faulted and `step` keeps raising until a
  new `Runtime` is created.
- `peek(name)` / `poke(name, value)` convert between IEC and Python values
  (`BOOL` ↔ `bool`, integers and `TIME` milliseconds ↔ `int`). They need the
  container's debug/name section. `names()` lists the peekable names.
- **Process image (`proc_in` / `proc_out` convention):** a program variable
  named `proc_in` or `proc_out` — any ARRAY or STRUCT type, the program's
  choice of indexed or named access — is exposed to the host as raw bytes:
  `image_size(name)`, `image_read(name, offset=0, length=None)`,
  `image_write(name, data, offset=0)`. Each array element or structure field
  occupies one little-endian 8-byte slot (field *k* is bytes `8k..8k+7`).
  The byte size is inferred from the array descriptors the bytecode uses
  with the variable, so the program must actually read/write the image.
  Out-of-range access raises an error.
- `inputs` / `outputs` are the %I/%Q process-image buffers sized from the
  container header (always zero-sized with today's compiler, which discards
  `AT` addresses — hence the `proc_in`/`proc_out` convention above).

## Files

- `ironplc/container.py` — `.iplc` container parser (format version 4)
- `ironplc/vm.py` — load-time validation and the bytecode interpreter
- `ironplc/intrinsics.py` — TON, TOF, TP, CTU/CTD/CTUD (DINT/UDINT), SR, RS,
  R_TRIG, F_TRIG
- `ironplc/errors.py` — `ContainerError`, `UnsupportedError`, `Trap`

## Simulator

[../simulator/simulator.py](../simulator/simulator.py) is a desktop (CPython)
command-line harness around this module:

```
python ../simulator/simulator.py path/to/program.iplc
```

It runs the program continuously with the host clock, redrawing the
`proc_in` / `proc_out` process images (hex) and variable values each scan.
Press `i` to write proc_in bytes (`<offset> <hex bytes>`, e.g. `0 FF01A0`),
`r` to read a variable by name, `w` to write a variable (`<name> <value>`,
`TRUE`/`FALSE` or a number), `q` to quit. `--interval-ms N` sets the scan
interval; `--scans N` runs N scans non-interactively and prints the final
state (for scripting).

## Testing

```
cd module
python -m unittest discover -s tests
```

The tests run under CPython. They include two golden containers in
`tests/fixtures/`, copied from the IronPLC repository:
`steel_thread.iplc` (from `compiler/vm-cli/resources/test/` there), checked
against the variable values the Rust VM's `--dump-vars` asserts, and
`debug_source_file_table.iplc`.

## Known limitations

- The header `content_hash` is not verified (BLAKE3 is unavailable on
  MicroPython targets; the Rust reader also accepts an absent hash).
- `REF_TO` is rejected at load, as the spec requires. The compiler
  initialises every reference variable to `NULL` with `LOAD_CONST_I64`,
  and builds `REF(v)` and `NULL` the same way; `=`/`<>` on references
  compile to `EQ_I64`/`NE_I64`. All three are 64-bit opcodes outside the
  supported surface. The dereference instructions (`LOAD_INDIRECT`,
  `STORE_INDIRECT`, `*_DEREF`) are accepted, because `VAR_IN_OUT` uses
  them too.
- The process-image header buffers (%I/%Q) are not mapped to variables: the
  container format carries no such mapping yet and the Rust VM's
  INPUT_FREEZE / OUTPUT_FLUSH phases are likewise no-ops. Use the
  `proc_in`/`proc_out` convention instead.
- Task watchdogs are not enforced (the runtime never measures execution
  time; the host owns the clock).
