"""Builds minimal .iplc containers for runtime tests.

Mirrors the container layout in specs/design/bytecode-container-format.md:
header, task table, optional type section, constant pool, code section,
optional debug section. Only what the tests need.
"""

import struct

MAGIC = 0x49504C43
FORMAT_VERSION = 4

FLAG_HAS_SYSTEM_UPTIME = 0x01
FLAG_HAS_DEBUG_SECTION = 0x02
FLAG_HAS_TYPE_SECTION = 0x04


# --- Bytecode assembly helpers ---

def load_const(idx):
    return struct.pack("<BH", 0x00, idx)


def load_const_i64(idx):
    return struct.pack("<BH", 0x01, idx)


def load_var(idx):
    return struct.pack("<BH", 0x0C, idx)


def store_var(idx):
    return struct.pack("<BH", 0x10, idx)


def fb_load_instance(idx):
    return struct.pack("<BH", 0x98, idx)


def fb_store_param(field):
    return struct.pack("<BB", 0x9C, field)


def fb_load_param(field):
    return struct.pack("<BB", 0xA0, field)


def fb_call(type_id):
    return struct.pack("<BH", 0xA4, type_id)


def call(fid, var_offset):
    return struct.pack("<BHH", 0x84, fid, var_offset)


def builtin(bid):
    return struct.pack("<BH", 0x94, bid)


def load_array(var, desc):
    return struct.pack("<BHH", 0xA8, var, desc)


def store_array(var, desc):
    return struct.pack("<BHH", 0xAC, var, desc)


LOAD_TRUE = b"\x05"
LOAD_FALSE = b"\x04"
ADD_I32 = b"\x20"
ADD_I64 = b"\x21"
SUB_I64 = b"\x25"
MUL_I64 = b"\x29"
DIV_I32 = b"\x30"
MOD_I32 = b"\x38"
POP = b"\x90"
RET = b"\x88"
RET_VOID = b"\x8c"


def build(
    functions,
    constants=(),
    num_variables=0,
    data_region_bytes=0,
    debug_vars=(),
    num_tasks=1,
    entry_fid=1,
    init_fid=0,
    max_stack_depth=16,
    max_call_depth=4,
    input_image_bytes=0,
    output_image_bytes=0,
    arrays=(),
    system_uptime=False,
):
    """Builds container bytes.

    functions: list of (fid, bytecode, num_locals, num_params)
    constants: list of i32 values, or (2, value) for an I64 constant
    debug_vars: list of (var_index, iec_type_tag, name)
    arrays: list of (element_type, total_elements, element_extra, stride)
    system_uptime: sets FLAG_HAS_SYSTEM_UPTIME (slots 0/1 are uptime vars)
    """
    task = bytearray()
    task += struct.pack("<HHH", num_tasks, 1, 0)
    for t in range(num_tasks):
        task += struct.pack("<HHBB", t, 0, 0, 1)
        task += struct.pack("<Q", 0)  # interval_us
        task += struct.pack("<H", 0xFFFF)  # single_var
        task += struct.pack("<Q", 0)  # watchdog_us
        task += struct.pack("<HH", 0, 0)  # image offsets
        task += b"\x00" * 4
    task += struct.pack(
        "<8H", 0, 0, entry_fid, 0, num_variables, 0, 0, init_fid
    )

    pool = bytearray(struct.pack("<H", len(constants)))
    for v in constants:
        if isinstance(v, tuple):  # (2, value): an I64 constant
            pool += struct.pack("<BBH", v[0], 0, 8)
            pool += struct.pack("<q", v[1])
        else:
            pool += struct.pack("<BBH", 0, 0, 4)
            pool += struct.pack("<i", v)

    type_section = bytearray()
    if arrays:
        type_section += struct.pack("<H", 0)  # no FB type descriptors
        type_section += struct.pack("<H", len(arrays))
        for element_type, total, extra, stride in arrays:
            type_section += struct.pack("<BBIHI", element_type, 0, total, extra, stride)
        type_section += struct.pack("<H", 0)  # no user FB descriptors

    directory = bytearray()
    bodies = bytearray()
    for fid, code, num_locals, num_params in functions:
        directory += struct.pack(
            "<HIIHHH", fid, len(bodies), len(code), max_stack_depth, num_locals,
            num_params,
        )
        bodies += code
    code_section = bytes(directory) + bytes(bodies)

    debug = bytearray()
    flags = 0
    if system_uptime:
        flags |= FLAG_HAS_SYSTEM_UPTIME
    if arrays:
        flags |= FLAG_HAS_TYPE_SECTION
    if debug_vars:
        flags |= FLAG_HAS_DEBUG_SECTION
        payload = bytearray(struct.pack("<H", len(debug_vars)))
        for var_index, tag, name in debug_vars:
            nm = name.encode("utf-8")
            payload += struct.pack("<HHBBB", var_index, 0xFFFF, 0, tag, len(nm))
            payload += nm
            payload += b"\x00"  # empty type name
        debug += struct.pack("<H", 1)
        debug += struct.pack("<HHI", 2, 0, len(payload))
        debug += payload

    task_off = 256
    type_off = task_off + len(task) if type_section else 0
    const_off = task_off + len(task) + len(type_section)
    code_off = const_off + len(pool)
    debug_off = code_off + len(code_section) if debug else 0

    header = bytearray(256)
    struct.pack_into("<IHBB", header, 0, MAGIC, FORMAT_VERSION, 0, flags)
    struct.pack_into(
        "<10I",
        header,
        152,
        type_off,
        len(type_section),
        task_off,
        len(task),
        const_off,
        len(pool),
        code_off,
        len(code_section),
        debug_off,
        len(debug) if debug else 0,
    )
    struct.pack_into(
        "<HHHIHIHHHHH",
        header,
        192,
        max_stack_depth,
        max_call_depth,
        num_variables,
        data_region_bytes,
        0,  # num_temp_bufs
        0,  # max_temp_buf_bytes
        len(functions),
        0,  # num_fb_types
        input_image_bytes,
        output_image_bytes,
        0,  # memory_image_bytes
    )
    return bytes(header) + bytes(task) + bytes(type_section) + bytes(pool) + code_section + bytes(debug)


def build_proc_image(elements=4):
    """Container with proc_in/proc_out arrays of `elements` 8-byte slots and
    a scan computing proc_out[0] := proc_in[0] + 1."""
    size = elements * 8
    init = (
        load_const(0) + store_var(0)  # proc_in at data offset 0
        + load_const(1) + store_var(1)  # proc_out at data offset `size`
        + RET_VOID
    )
    scan = (
        LOAD_FALSE  # index 0
        + load_array(0, 0)
        + load_const(2) + ADD_I32
        + LOAD_FALSE  # index 0
        + store_array(1, 0)
        + RET_VOID
    )
    return build(
        [(0, init, 0, 0), (1, scan, 0, 0)],
        constants=[0, size, 1],
        num_variables=2,
        data_region_bytes=2 * size,
        debug_vars=[(0, 26, "proc_in"), (1, 26, "proc_out")],
        arrays=[(10, elements, 0, 8)],
    )
