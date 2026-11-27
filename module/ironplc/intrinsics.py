"""Native implementations of the standard function blocks.

Each intrinsic operates directly on its instance's bytes in the data region:
consecutive 8-byte little-endian fields, field i at instance_start + 8*i.
Algorithms mirror compiler/vm/src/intrinsic.rs so results match the Rust VM.
"""

import struct

from .errors import Trap

# FB_CALL type ids (compiler/container/src/fb_type.rs).
TON = 0x0010
TOF = 0x0011
TP = 0x0012
CTU_DINT = 0x0020
CTD_DINT = 0x0021
CTUD_DINT = 0x0022
CTU_UDINT = 0x0023
CTD_UDINT = 0x0024
CTUD_UDINT = 0x0025
CTU_LINT = 0x0026
CTD_LINT = 0x0027
CTUD_LINT = 0x0028
CTU_ULINT = 0x0029
CTD_ULINT = 0x002A
CTUD_ULINT = 0x002B
SR = 0x0030
RS = 0x0031
R_TRIG = 0x0040
F_TRIG = 0x0041

# type_id -> field count; only the widths the pyruntime supports.
SUPPORTED = {
    TON: 6,
    TOF: 6,
    TP: 6,
    CTU_DINT: 6,
    CTD_DINT: 6,
    CTUD_DINT: 10,
    CTU_UDINT: 6,
    CTD_UDINT: 6,
    CTUD_UDINT: 10,
    SR: 3,
    RS: 3,
    R_TRIG: 3,
    F_TRIG: 3,
}

# 64-bit counter widths: present in the instruction set, outside the
# supported surface. Named so the loader can reject them specifically.
UNSUPPORTED_64BIT = (
    CTU_LINT,
    CTD_LINT,
    CTUD_LINT,
    CTU_ULINT,
    CTD_ULINT,
    CTUD_ULINT,
)

_I32_MIN = -0x80000000
_I32_MAX = 0x7FFFFFFF
_U32_MAX = 0xFFFFFFFF


def _check(data, start, num_fields):
    if start + num_fields * 8 > len(data):
        raise Trap("V9008", "data region out of bounds at %d" % start)


def _read_i32(data, start, field):
    (v,) = struct.unpack_from("<i", data, start + field * 8)
    return v


def _write_i32(data, start, field, value):
    # Sign-extended across the 8-byte field, as Slot::from_i32 stores it.
    struct.pack_into("<q", data, start + field * 8, value)


def _read_u32(data, start, field):
    (v,) = struct.unpack_from("<I", data, start + field * 8)
    return v


def _write_u32(data, start, field, value):
    struct.pack_into("<Q", data, start + field * 8, value)


def _read_i64(data, start, field):
    (v,) = struct.unpack_from("<q", data, start + field * 8)
    return v


def _write_i64(data, start, field, value):
    struct.pack_into("<q", data, start + field * 8, value)


def _read_bool(data, start, field):
    return _read_i32(data, start, field) != 0


# Timer fields: IN=0, PT=1, Q=2, ET=3, START_TIME=4 (hidden, i64 us),
# RUNNING=5 (hidden). PT/ET are i32 milliseconds; cycle time is i64 us.


def _timer_et(data, start, cycle_us, pt):
    start_time = _read_i64(data, start, 4)
    elapsed_ms = (cycle_us - start_time) // 1000
    if elapsed_ms > pt:
        elapsed_ms = pt
    return elapsed_ms


def ton(data, start, cycle_us):
    in_val = _read_bool(data, start, 0)
    pt = _read_i32(data, start, 1)
    running = _read_bool(data, start, 5)
    if in_val:
        if not running:
            _write_i64(data, start, 4, cycle_us)
            _write_i32(data, start, 5, 1)
            _write_i32(data, start, 3, 0)
            _write_i32(data, start, 2, 0)
        else:
            et = _timer_et(data, start, cycle_us, pt)
            _write_i32(data, start, 3, et)
            if et >= pt:
                _write_i32(data, start, 2, 1)
    else:
        _write_i32(data, start, 2, 0)
        _write_i32(data, start, 3, 0)
        _write_i32(data, start, 5, 0)


def tof(data, start, cycle_us):
    in_val = _read_bool(data, start, 0)
    pt = _read_i32(data, start, 1)
    running = _read_bool(data, start, 5)
    if in_val:
        _write_i32(data, start, 2, 1)
        _write_i32(data, start, 3, 0)
        _write_i32(data, start, 5, 0)
    elif not running:
        _write_i64(data, start, 4, cycle_us)
        _write_i32(data, start, 5, 1)
        _write_i32(data, start, 3, 0)
        _write_i32(data, start, 2, 1)
    else:
        et = _timer_et(data, start, cycle_us, pt)
        _write_i32(data, start, 3, et)
        if et >= pt:
            _write_i32(data, start, 2, 0)


def tp(data, start, cycle_us):
    in_val = _read_bool(data, start, 0)
    pt = _read_i32(data, start, 1)
    running = _read_bool(data, start, 5)
    if running:
        et = _timer_et(data, start, cycle_us, pt)
        _write_i32(data, start, 3, et)
        if et >= pt:
            _write_i32(data, start, 2, 0)
            _write_i32(data, start, 5, 0)
    elif in_val:
        _write_i64(data, start, 4, cycle_us)
        _write_i32(data, start, 5, 1)
        _write_i32(data, start, 3, 0)
        _write_i32(data, start, 2, 1)


def sr(data, start):
    s1 = _read_bool(data, start, 0)
    r = _read_bool(data, start, 1)
    q1 = _read_bool(data, start, 2)
    _write_i32(data, start, 2, 1 if (s1 or (not r and q1)) else 0)


def rs(data, start):
    s = _read_bool(data, start, 0)
    r1 = _read_bool(data, start, 1)
    q1 = _read_bool(data, start, 2)
    _write_i32(data, start, 2, 1 if (not r1 and (s or q1)) else 0)


def r_trig(data, start):
    clk = _read_bool(data, start, 0)
    m = _read_bool(data, start, 2)
    _write_i32(data, start, 1, 1 if (clk and not m) else 0)
    _write_i32(data, start, 2, 1 if clk else 0)


def f_trig(data, start):
    clk = _read_bool(data, start, 0)
    m = _read_bool(data, start, 2)
    _write_i32(data, start, 1, 1 if (not clk and m) else 0)
    _write_i32(data, start, 2, 1 if clk else 0)


# Counters saturate at their type's bounds (IEC counts only within range).
# Signed (DINT) counters: fields read/written sign-extended; unsigned
# (UDINT): zero-extended.


def _counter_io(signed):
    if signed:
        return _read_i32, _write_i32, _I32_MIN, _I32_MAX
    return _read_u32, _write_u32, 0, _U32_MAX


def ctu(data, start, signed):
    read, write, lo, hi = _counter_io(signed)
    cu = _read_bool(data, start, 0)
    r = _read_bool(data, start, 1)
    pv = read(data, start, 2)
    prev_cu = _read_bool(data, start, 5)
    cv = read(data, start, 4)
    if r:
        cv = 0
    elif cu and not prev_cu:
        cv = min(cv + 1, hi)
    write(data, start, 4, cv)
    _write_i32(data, start, 3, 1 if cv >= pv else 0)
    _write_i32(data, start, 5, 1 if cu else 0)


def ctd(data, start, signed):
    read, write, lo, hi = _counter_io(signed)
    cd = _read_bool(data, start, 0)
    ld = _read_bool(data, start, 1)
    pv = read(data, start, 2)
    prev_cd = _read_bool(data, start, 5)
    cv = read(data, start, 4)
    if ld:
        cv = pv
    elif cd and not prev_cd:
        cv = max(cv - 1, lo)
    write(data, start, 4, cv)
    _write_i32(data, start, 3, 1 if cv <= 0 else 0)
    _write_i32(data, start, 5, 1 if cd else 0)


def ctud(data, start, signed):
    read, write, lo, hi = _counter_io(signed)
    cu = _read_bool(data, start, 0)
    cd = _read_bool(data, start, 1)
    r = _read_bool(data, start, 2)
    ld = _read_bool(data, start, 3)
    pv = read(data, start, 4)
    prev_cu = _read_bool(data, start, 8)
    prev_cd = _read_bool(data, start, 9)
    cv = read(data, start, 7)
    if r:
        cv = 0
    elif ld:
        cv = pv
    else:
        if cu and not prev_cu:
            cv = min(cv + 1, hi)
        if cd and not prev_cd:
            cv = max(cv - 1, lo)
    write(data, start, 7, cv)
    _write_i32(data, start, 5, 1 if cv >= pv else 0)
    _write_i32(data, start, 6, 1 if cv <= 0 else 0)
    _write_i32(data, start, 8, 1 if cu else 0)
    _write_i32(data, start, 9, 1 if cd else 0)


def call(type_id, data, start, cycle_us):
    """Runs one scan of the intrinsic FB `type_id` over its instance bytes.

    Returns True when `type_id` is a supported intrinsic, False when it is
    not an intrinsic at all (a user FB id). Raises Trap for traps.
    """
    num_fields = SUPPORTED.get(type_id)
    if num_fields is None:
        return False
    _check(data, start, num_fields)
    if type_id == TON:
        ton(data, start, cycle_us)
    elif type_id == TOF:
        tof(data, start, cycle_us)
    elif type_id == TP:
        tp(data, start, cycle_us)
    elif type_id == CTU_DINT:
        ctu(data, start, True)
    elif type_id == CTU_UDINT:
        ctu(data, start, False)
    elif type_id == CTD_DINT:
        ctd(data, start, True)
    elif type_id == CTD_UDINT:
        ctd(data, start, False)
    elif type_id == CTUD_DINT:
        ctud(data, start, True)
    elif type_id == CTUD_UDINT:
        ctud(data, start, False)
    elif type_id == SR:
        sr(data, start)
    elif type_id == RS:
        rs(data, start)
    elif type_id == R_TRIG:
        r_trig(data, start)
    elif type_id == F_TRIG:
        f_trig(data, start)
    return True
