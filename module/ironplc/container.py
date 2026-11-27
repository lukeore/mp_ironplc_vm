"""Parser for the IronPLC bytecode container format (.iplc), format version 4.

Reads the 256-byte header, task table, type section, constant pool, code
section and the debug section's VAR_NAME sub-table. All multi-byte values are
little-endian. Layouts follow specs/design/bytecode-container-format.md and
the task table in specs/design/61131-task-support.md.

The content hash is not verified: BLAKE3 is not available on MicroPython
targets, and the Rust reader accepts an absent (all-zero) hash unchecked.
"""

import struct

from .errors import ContainerError

MAGIC = 0x49504C43  # "IPLC"
FORMAT_VERSION = 4

FLAG_HAS_SYSTEM_UPTIME = 0x01
FLAG_HAS_DEBUG_SECTION = 0x02
FLAG_HAS_TYPE_SECTION = 0x04

GLOBAL_SCOPE = 0xFFFF

# Constant pool entry types.
CONST_I32 = 0
CONST_U32 = 1
CONST_I64 = 2
CONST_U64 = 3
CONST_F32 = 4
CONST_F64 = 5
CONST_STR = 6
CONST_WSTR = 7

# Debug section sub-table tags.
TAG_VAR_NAME = 2


class Container(object):
    """A parsed .iplc container; plain attributes, no behavior."""

    def __init__(self):
        self.flags = 0
        self.max_stack_depth = 0
        self.max_call_depth = 0
        self.num_variables = 0
        self.data_region_bytes = 0
        self.input_image_bytes = 0
        self.output_image_bytes = 0
        self.memory_image_bytes = 0
        self.code_section_size = 0
        self.const_section_size = 0
        self.shared_globals_size = 0
        # (task_id, priority, task_type, flags, interval_us, single_var,
        #  watchdog_us, input_image_offset, output_image_offset)
        self.tasks = []
        # (instance_id, task_id, entry_function_id, var_table_offset,
        #  var_table_count, fb_instance_offset, fb_instance_count,
        #  init_function_id)
        self.programs = []
        # desc_index -> (element_type, total_elements, element_extra,
        #                element_stride)
        self.array_descriptors = []
        # type_id -> (function_id, var_offset, num_fields)
        self.user_fbs = {}
        # index -> (const_type, value) where value is a signed int for
        # integer types, float for F32/F64, bytes for strings
        self.constants = []
        # function_id -> (code_bytes, num_locals, num_params)
        self.functions = {}
        # (var_index, function_id, var_section, iec_type_tag, name) from the
        # debug VAR_NAME sub-table; empty when there is no debug section
        self.var_names = []


def _need(data, offset, count, what):
    if offset + count > len(data):
        raise ContainerError("container truncated reading %s" % what)


def parse(data):
    """Parses container bytes into a Container.

    Raises ContainerError for a malformed container (bad magic, wrong
    version, truncated sections).
    """
    data = bytes(data)
    _need(data, 0, 256, "header")

    magic, version = struct.unpack_from("<IH", data, 0)
    if magic != MAGIC:
        raise ContainerError("bad magic 0x%08X" % magic)
    if version != FORMAT_VERSION:
        raise ContainerError("unsupported format version %d" % version)

    c = Container()
    c.flags = data[7]

    (
        type_off,
        type_size,
        task_off,
        task_size,
        const_off,
        const_size,
        code_off,
        code_size,
        debug_off,
        debug_size,
    ) = struct.unpack_from("<IIIIIIIIII", data, 152)
    (
        c.max_stack_depth,
        c.max_call_depth,
        c.num_variables,
        c.data_region_bytes,
        _num_temp_bufs,
        _max_temp_buf_bytes,
        num_functions,
        _num_fb_types,
        c.input_image_bytes,
        c.output_image_bytes,
        c.memory_image_bytes,
    ) = struct.unpack_from("<HHHIHIHHHHH", data, 192)
    c.code_section_size = code_size
    c.const_section_size = const_size

    if task_size:
        _parse_task_table(c, data, task_off, task_size)
    if (c.flags & FLAG_HAS_TYPE_SECTION) and type_size:
        _parse_type_section(c, data, type_off, type_size)
    if const_size:
        _parse_constant_pool(c, data, const_off, const_size)
    _parse_code_section(c, data, code_off, code_size, num_functions)
    if (c.flags & FLAG_HAS_DEBUG_SECTION) and debug_size:
        _parse_debug_section(c, data, debug_off, debug_size)
    return c


def _parse_task_table(c, data, off, size):
    _need(data, off, 6, "task table header")
    num_tasks, num_programs, c.shared_globals_size = struct.unpack_from(
        "<HHH", data, off
    )
    at = off + 6
    _need(data, at, num_tasks * 32 + num_programs * 16, "task table")
    for _ in range(num_tasks):
        task_id, priority, task_type, flags = struct.unpack_from("<HHBB", data, at)
        (interval_us,) = struct.unpack_from("<Q", data, at + 6)
        (single_var,) = struct.unpack_from("<H", data, at + 14)
        (watchdog_us,) = struct.unpack_from("<Q", data, at + 16)
        in_img, out_img = struct.unpack_from("<HH", data, at + 24)
        c.tasks.append(
            (
                task_id,
                priority,
                task_type,
                flags,
                interval_us,
                single_var,
                watchdog_us,
                in_img,
                out_img,
            )
        )
        at += 32
    for _ in range(num_programs):
        c.programs.append(struct.unpack_from("<HHHHHHHH", data, at))
        at += 16


def _parse_type_section(c, data, off, size):
    end = off + size
    _need(data, off, 2, "type section")
    (num_fb_types,) = struct.unpack_from("<H", data, off)
    at = off + 2
    # FB type descriptors exist for the (planned) verifier; skip over them.
    for _ in range(num_fb_types):
        _need(data, at, 4, "fb type descriptor")
        num_fields = data[at + 2]
        at += 4 + num_fields * 4
    _need(data, at, 2, "array descriptor count")
    (num_arrays,) = struct.unpack_from("<H", data, at)
    at += 2
    for _ in range(num_arrays):
        _need(data, at, 12, "array descriptor")
        element_type = data[at]
        total_elements, element_extra, element_stride = struct.unpack_from(
            "<IHI", data, at + 2
        )
        c.array_descriptors.append(
            (element_type, total_elements, element_extra, element_stride)
        )
        at += 12
    _need(data, at, 2, "user fb descriptor count")
    (num_user,) = struct.unpack_from("<H", data, at)
    at += 2
    for _ in range(num_user):
        _need(data, at, 8, "user fb descriptor")
        type_id, function_id, var_offset = struct.unpack_from("<HHH", data, at)
        num_fields = data[at + 6]
        c.user_fbs[type_id] = (function_id, var_offset, num_fields)
        at += 8
    if at > end:
        raise ContainerError("type section overruns its directory size")


def _parse_constant_pool(c, data, off, size):
    _need(data, off, 2, "constant pool")
    (count,) = struct.unpack_from("<H", data, off)
    at = off + 2
    for _ in range(count):
        _need(data, at, 4, "constant entry")
        const_type = data[at]
        (value_size,) = struct.unpack_from("<H", data, at + 2)
        at += 4
        _need(data, at, value_size, "constant value")
        raw = data[at : at + value_size]
        at += value_size
        if const_type == CONST_I32:
            (value,) = struct.unpack_from("<i", raw, 0)
        elif const_type == CONST_U32:
            (value,) = struct.unpack_from("<I", raw, 0)
        elif const_type == CONST_I64:
            (value,) = struct.unpack_from("<q", raw, 0)
        elif const_type == CONST_U64:
            (value,) = struct.unpack_from("<Q", raw, 0)
        elif const_type == CONST_F32:
            (value,) = struct.unpack_from("<f", raw, 0)
        elif const_type == CONST_F64:
            (value,) = struct.unpack_from("<d", raw, 0)
        else:
            value = raw
        c.constants.append((const_type, value))


def _parse_code_section(c, data, off, size, num_functions):
    directory_size = 16 * num_functions
    _need(data, off, directory_size, "function directory")
    bodies_start = off + directory_size
    for i in range(num_functions):
        fid, code_offset, code_length, _max_stack, num_locals, num_params = (
            struct.unpack_from("<HIIHHH", data, off + 16 * i)
        )
        start = bodies_start + code_offset
        _need(data, start, code_length, "function body")
        c.functions[fid] = (data[start : start + code_length], num_locals, num_params)


def _parse_debug_section(c, data, off, size):
    # A malformed debug section is silently discarded (non-fatal), matching
    # the container spec's forward-compatibility rule.
    try:
        end = off + size
        (count,) = struct.unpack_from("<H", data, off)
        at = off + 2
        payload = at + 8 * count
        seen = {}
        for _ in range(count):
            tag, _reserved, sub_size = struct.unpack_from("<HHI", data, at)
            if tag in seen or payload + sub_size > end:
                return
            seen[tag] = (payload, sub_size)
            payload += sub_size
            at += 8
        if TAG_VAR_NAME in seen:
            var_off, _sub_size = seen[TAG_VAR_NAME]
            (n,) = struct.unpack_from("<H", data, var_off)
            at = var_off + 2
            names = []
            for _ in range(n):
                var_index, function_id = struct.unpack_from("<HH", data, at)
                var_section = data[at + 4]
                iec_type_tag = data[at + 5]
                name_len = data[at + 6]
                name = data[at + 7 : at + 7 + name_len].decode("utf-8")
                at += 7 + name_len
                type_name_len = data[at]
                at += 1 + type_name_len
                names.append((var_index, function_id, var_section, iec_type_tag, name))
            c.var_names = names
    except Exception:
        c.var_names = []
