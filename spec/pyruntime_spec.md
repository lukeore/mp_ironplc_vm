
# Spec: MicroPython Runtime

## Overview

This spec defines `ironplc`, a pure-Python MicroPython module that executes an
IronPLC bytecode program from RAM. The runtime is embedded into a host
MicroPython program on an embedded target: the host owns timing and I/O, and
drives the runtime one scan cycle at a time.

This spec builds on the IronPLC design specs, pinned to IronPLC commit
[`1f8550d`](https://github.com/ironplc/ironplc/tree/1f8550dbc4ef62daa3c81cacd20916fd3ca0f99d) (the version this runtime targets):

- **[Bytecode Container Format](https://github.com/ironplc/ironplc/blob/1f8550dbc4ef62daa3c81cacd20916fd3ca0f99d/specs/design/bytecode-container-format.md)**: the container the runtime loads
- **[Bytecode Instruction Set](https://github.com/ironplc/ironplc/blob/1f8550dbc4ef62daa3c81cacd20916fd3ca0f99d/specs/design/bytecode-instruction-set.md)**: the instructions the runtime executes
- **[Runtime Execution Model](https://github.com/ironplc/ironplc/blob/1f8550dbc4ef62daa3c81cacd20916fd3ca0f99d/specs/design/runtime-execution-model.md)**: the scan cycle the runtime implements
- **[VM Error Codes](https://github.com/ironplc/ironplc/blob/1f8550dbc4ef62daa3c81cacd20916fd3ca0f99d/specs/design/vm-error-codes.md)**: the V-codes the runtime reports
- **[VM Testing](https://github.com/ironplc/ironplc/blob/1f8550dbc4ef62daa3c81cacd20916fd3ca0f99d/specs/design/vm-testing.md)**: the shared conformance programs the runtime must pass

## Design Goals

1. **Host-driven** — the embedding MicroPython program controls when scans run,
   what time it is, and how I/O reaches hardware. The runtime never sleeps,
   never reads the clock, and never touches hardware.
2. **Standard container** — the runtime consumes the same `.iplc` container
   produced by `ironplcc`, with no MicroPython-specific format.
3. **Defined failure** — anything the runtime does not support is rejected at
   load time with a defined error; nothing is undefined behavior.
4. **Same behavior as the Rust VM** — for supported programs, execution results
   are identical to `ironplcvm`, verified by the shared conformance programs.

## Scope

In scope: a single MicroPython module implementing load, scan execution,
variable peek/poke, and an I/O process image.

Out of scope:

- The debugger protocol (no breakpoints, stepping, or debug sessions).
- The data types, functions, and function blocks listed as unsupported in
  [Supported Language Surface](#supported-language-surface).
- Multiple tasks and the task scheduler.
- The desktop simulator (I/O simulation and visualisation). That is a separate
  future spec that embeds this runtime; nothing in this spec depends on it.

## Supported Language Surface

This section is the authoritative list of what the runtime executes. Anything
listed as unsupported is rejected at load time (REQ-PY-pyruntime-004).

### Data Types

Supported elementary types — 32-bit and smaller, no floating point, no strings:

| Category | Types |
|----------|-------|
| Boolean | `BOOL` |
| Signed integers | `SINT`, `INT`, `DINT` |
| Unsigned integers | `USINT`, `UINT`, `UDINT` |
| Bit strings | `BYTE`, `WORD`, `DWORD` |
| Duration | `TIME` |

Supported derived types, when built from supported types:

- Enumerations
- Subranges
- `ARRAY` (elements of supported types)
- `STRUCT` (fields of supported types)
- User-defined function and function block types

Unsupported types:

| Category | Types | Why |
|----------|-------|-----|
| Floating point | `REAL`, `LREAL` | No floating point |
| 64-bit integers | `LINT`, `ULINT` | No 64-bit types |
| 64-bit bit string | `LWORD` | No 64-bit types |
| 64-bit time and date | `LTIME`, `LDATE`, `LTIME_OF_DAY`, `LDATE_AND_TIME` | No 64-bit types |
| Calendar | `DATE`, `TIME_OF_DAY`, `DATE_AND_TIME` | No wall-clock/RTC; only the monotonic `now_us` exists |
| Strings | `STRING`, `WSTRING` | No string storage |
| References | `REF_TO` | Minimises scope |

64-bit index arithmetic is the one exception to "no 64-bit types". The
compiler builds array indices with `LOAD_CONST_I64`, `SUB_I64`, `ADD_I64` and
`MUL_I64` (lower bound, row stride, offset of an array inside a structure),
even in a program with no 64-bit variables, so the runtime executes these four
instructions. The other 64-bit instructions, and variables of 64-bit types,
are still rejected at load.

### Standard-Library Functions

Supported functions. Generic functions (`ANY`, `ANY_ELEMENTARY`, `ANY_NUM`,
`ANY_INT`, `ANY_BIT`) are supported only at supported types:

| Category | Functions |
|----------|-----------|
| Numeric | `ADD`, `SUB`, `MUL`, `DIV`, `MOD`, `ABS` |
| Bit string | `AND`, `OR`, `XOR`, `NOT`, `SHL`, `SHR`, `ROL`, `ROR` |
| Comparison | `GT`, `GE`, `EQ`, `LE`, `LT`, `NE` |
| Selection | `SEL`, `MUX`, `MOVE`, `MIN`, `MAX`, `LIMIT` |
| BCD | `BCD_TO_INT`, `INT_TO_BCD` (at `BYTE`/`WORD`/`DWORD` widths) |
| Time arithmetic | `ADD_TIME`, `SUB_TIME`, `MUL_TIME`, `DIV_TIME` |
| Type conversion | `<T1>_TO_<T2>` between supported types (e.g. `INT_TO_DINT`, `DINT_TO_WORD`) |

Unsupported functions — every function whose signature requires an unsupported
type:

| Category | Functions | Requires |
|----------|-----------|----------|
| Math | `SQRT`, `LN`, `LOG`, `EXP`, `EXPT`, `TRUNC`, `SIN`, `COS`, `TAN`, `ASIN`, `ACOS`, `ATAN` | `REAL`/`LREAL` |
| String | `LEN`, `LEFT`, `RIGHT`, `MID`, `CONCAT`, `INSERT`, `DELETE`, `REPLACE`, `FIND` | `STRING` |
| 64-bit time and date arithmetic | `ADD_LTIME`, `ADD_LTOD_LTIME`, `ADD_LDT_LTIME`, `SUB_LTIME`, `SUB_LDATE_LDATE`, `SUB_LTOD_LTIME`, `SUB_LTOD_LTOD`, `SUB_LDT_LDT`, `SUB_LDT_LTIME`, `MUL_LTIME`, `DIV_LTIME` | `LTIME`/`LDATE`/… |
| Calendar arithmetic | `ADD_TOD_TIME`, `ADD_DT_TIME`, `SUB_DATE_DATE`, `SUB_TOD_TIME`, `SUB_TOD_TOD`, `SUB_DT_TIME`, `SUB_DT_DT`, `CONCAT_DATE_TOD`, `DT_TO_DATE`, `DT_TO_TOD` | `DATE`/`TOD`/`DT` |
| Type conversion | any `<T1>_TO_<T2>` where `T1` or `T2` is unsupported | unsupported type |

### Standard Function Blocks

Supported:

| Category | Function blocks |
|----------|-----------------|
| Timers | `TON`, `TOF`, `TP` |
| Counters | `CTU`, `CTD`, `CTUD` at `DINT` and `UDINT` counter widths |
| Bistables | `SR`, `RS` |
| Edge detection | `R_TRIG`, `F_TRIG` |

Unsupported: `CTU`, `CTD`, `CTUD` at `LINT` and `ULINT` counter widths.

User-defined functions and function blocks compile to ordinary bytecode and
are supported, subject to the type rules above.

## Loading

The host constructs a runtime from container bytes already in RAM (e.g. a
`bytes` or `bytearray` from flash, a file, or a network transfer).

- **REQ-PY-pyruntime-001** The runtime loads a standard `.iplc` container from a
  buffer. An invalid container (bad magic, truncated, unsupported version)
  raises a load error carrying V6002.
- **REQ-PY-pyruntime-002** A container whose code and data sections together
  exceed 16 KiB is rejected at load time. The debug/name section does not count
  against this limit.
- **REQ-PY-pyruntime-003** A container that declares more than one task is
  rejected at load time.
- **REQ-PY-pyruntime-004** A container that uses a data type, function, or
  function block listed as unsupported in
  [Supported Language Surface](#supported-language-surface), or an instruction
  operating on one, is rejected at load time with a defined error.

## Scan Execution

The host calls `step(now_us)` to run exactly one scan cycle
(INPUT_FREEZE → EXECUTE → OUTPUT_FLUSH). The runtime performs no scheduling:
the host decides when the task is due.

- **REQ-PY-pyruntime-005** `step(now_us)` executes one complete scan cycle and
  returns. It never blocks or sleeps.
- **REQ-PY-pyruntime-006** `now_us` is the sole time source. Timers and clock
  reads use the host-supplied value; the runtime never reads a system clock.
  Deterministic replay is therefore possible by replaying the same `now_us`
  sequence.
- **REQ-PY-pyruntime-007** The evaluation stack is limited to 1024 bytes.
  Exceeding it traps with the stack-overflow V-code.
- **REQ-PY-pyruntime-008** A VM trap (divide by zero, stack overflow, invalid
  instruction, …) raises a Python exception carrying the trap's V-code. After a
  trap the runtime is faulted: further `step` calls raise until the host
  creates a new runtime instance.

## Variable Peek and Poke

The host observes and modifies variables by name between scans.

- **REQ-PY-pyruntime-009** `peek(name)` returns the current value of the named
  variable; `poke(name, value)` sets it. Names come from the container's
  debug/name section; a container without that section, or an unknown name,
  raises an error.
- **REQ-PY-pyruntime-010** Values are converted between IEC types and Python
  types: `BOOL` ↔ `bool`; integer and bit-string types ↔ `int`; `TIME` ↔
  `int` in the container's slot encoding (see
  [Variable Value Rendering](https://github.com/ironplc/ironplc/blob/1f8550dbc4ef62daa3c81cacd20916fd3ca0f99d/specs/design/variable-value-rendering.md)).

Note: "no debug support" in this spec means no debugger protocol. The
debug/name *section* of the container is required for peek/poke.

## I/O Process Image

- **REQ-PY-pyruntime-011** The runtime exposes the input (%I) and output (%Q)
  process images as buffers. The host writes inputs before `step` and reads
  outputs after `step`; the runtime copies them at INPUT_FREEZE and
  OUTPUT_FLUSH per the execution model.

### Process image convention (proc_in / proc_out)

Containers from the current compiler carry no %I/%Q mapping: the header
image sizes are always zero and `AT` addresses are discarded during code
generation. The runtime therefore also supports a naming convention that
needs no compiler change:

- **REQ-PY-pyruntime-013** A program variable named `proc_in` or `proc_out`
  (any ARRAY or STRUCT type) is a process image. The runtime exposes its
  data-region bytes to the host as a raw byte array for read and write.
- **REQ-PY-pyruntime-014** The image's byte size is inferred from the array
  descriptors the program's bytecode uses with that variable. Each array
  element or structure field occupies one little-endian 8-byte slot, so
  field *k* is at byte offset `8k`.
- **REQ-PY-pyruntime-015** A host byte access outside the image's extent
  raises an error; the image never grants access beyond its own bytes.

The program picks the shape: an ARRAY for indexed access or a STRUCT for
named access. The host always sees the same raw bytes.

## Conformance

- **REQ-PY-pyruntime-012** The runtime passes the shared VM conformance test
  programs (see [VM Testing](https://github.com/ironplc/ironplc/blob/1f8550dbc4ef62daa3c81cacd20916fd3ca0f99d/specs/design/vm-testing.md)), excluding
  programs that use unsupported types, producing the same variable values as
  `ironplcvm`.

## Future Extensions

- A desktop simulator embedding MicroPython and this runtime for PLC
  application development, I/O simulation, and visualisation (separate spec).
- Multiple tasks, if the 16 KiB/single-task envelope proves too small.

