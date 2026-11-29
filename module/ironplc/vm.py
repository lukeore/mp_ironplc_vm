"""The IronPLC bytecode virtual machine.

Executes the supported subset of the IronPLC instruction set
(specs/design/bytecode-instruction-set.md) with the semantics of the Rust VM
(compiler/vm/src/vm.rs). Containers that use anything outside the supported
language surface (floats, 64-bit integer types, strings, 64-bit counters,
method calls) are rejected at load time.

Value model: a variable slot and an operand-stack entry are 64-bit values,
held here as Python ints in [0, 2**64). 32-bit values occupy the low bits,
signed values sign-extended exactly as the Rust VM's Slot does.
"""

import struct

from . import container as _container
from . import intrinsics as _intrinsics
from .errors import IronplcError, Trap, UnsupportedError

_M64 = 0xFFFFFFFFFFFFFFFF
_NULL_REF = _M64

# --- Opcode byte values (compiler/container/src/opcode.rs) ---
LOAD_CONST_I32 = 0x00
LOAD_CONST_I64 = 0x01
LOAD_FALSE = 0x04
LOAD_TRUE = 0x05
LOAD_VAR_I32 = 0x0C
LOAD_VAR_F64 = 0x0F
STORE_VAR_I32 = 0x10
STORE_VAR_F64 = 0x13
LOAD_INDIRECT = 0x14
STORE_INDIRECT = 0x18
TRUNC_I8 = 0x1C
TRUNC_U8 = 0x1D
TRUNC_I16 = 0x1E
TRUNC_U16 = 0x1F
ADD_I32 = 0x20
ADD_I64 = 0x21
SUB_I32 = 0x24
SUB_I64 = 0x25
MUL_I32 = 0x28
MUL_I64 = 0x29
NEG_I32 = 0x2C
DIV_I32 = 0x30
DIV_U32 = 0x34
MOD_I32 = 0x38
MOD_U32 = 0x3C
EQ_I32 = 0x40
NE_I32 = 0x44
LT_I32 = 0x48
LE_I32 = 0x4C
GT_I32 = 0x50
GE_I32 = 0x54
LT_U32 = 0x58
LE_U32 = 0x5C
GT_U32 = 0x60
GE_U32 = 0x64
BIT_AND_32 = 0x68
BIT_OR_32 = 0x6C
BIT_XOR_32 = 0x70
BIT_NOT_32 = 0x74
BOOL_AND = 0x78
BOOL_OR = 0x79
BOOL_XOR = 0x7A
BOOL_NOT = 0x7B
JMP = 0x7C
JMP_IF_NOT = 0x80
CALL = 0x84
RET = 0x88
RET_VOID = 0x8C
POP = 0x90
DUP = 0x91
SWAP = 0x92
BUILTIN = 0x94
FB_LOAD_INSTANCE = 0x98
FB_STORE_PARAM = 0x9C
FB_LOAD_PARAM = 0xA0
FB_CALL = 0xA4
LOAD_ARRAY = 0xA8
STORE_ARRAY = 0xAC
COPY_REGION = 0xAD
COPY_REGION_DEREF = 0xAE
LOAD_ARRAY_DEREF = 0xB0
STORE_ARRAY_DEREF = 0xB4
CMP_BR_I32 = 0xF4

# Operand byte counts for every assigned opcode, so the load-time scan can
# walk bodies instruction by instruction (unsupported opcodes included).
_SIZES = {
    0x00: 2, 0x01: 2, 0x02: 2, 0x03: 2,  # LOAD_CONST_*
    0x04: 0, 0x05: 0,                    # LOAD_FALSE / LOAD_TRUE
    0x08: 2,                             # LOAD_CONST_STR
    0x0C: 2, 0x0D: 2, 0x0E: 2, 0x0F: 2,  # LOAD_VAR_*
    0x10: 2, 0x11: 2, 0x12: 2, 0x13: 2,  # STORE_VAR_*
    0x14: 0, 0x18: 0,                    # LOAD/STORE_INDIRECT
    0x1C: 0, 0x1D: 0, 0x1E: 0, 0x1F: 0,  # TRUNC_*
    0x20: 0, 0x21: 0, 0x22: 0, 0x23: 0,  # ADD_*
    0x24: 0, 0x25: 0, 0x26: 0, 0x27: 0,  # SUB_*
    0x28: 0, 0x29: 0, 0x2A: 0, 0x2B: 0,  # MUL_*
    0x2C: 0, 0x2D: 0, 0x2E: 0, 0x2F: 0,  # NEG_*
    0x30: 0, 0x31: 0, 0x32: 0, 0x33: 0,  # DIV_S
    0x34: 0, 0x35: 0,                    # DIV_U
    0x38: 0, 0x39: 0,                    # MOD_S
    0x3C: 0, 0x3D: 0,                    # MOD_U
    0x40: 0, 0x41: 0, 0x42: 0, 0x43: 0,  # EQ
    0x44: 0, 0x45: 0, 0x46: 0, 0x47: 0,  # NE
    0x48: 0, 0x49: 0, 0x4A: 0, 0x4B: 0,  # LT_S
    0x4C: 0, 0x4D: 0, 0x4E: 0, 0x4F: 0,  # LE_S
    0x50: 0, 0x51: 0, 0x52: 0, 0x53: 0,  # GT_S
    0x54: 0, 0x55: 0, 0x56: 0, 0x57: 0,  # GE_S
    0x58: 0, 0x59: 0, 0x5C: 0, 0x5D: 0,  # LT_U / LE_U
    0x60: 0, 0x61: 0, 0x64: 0, 0x65: 0,  # GT_U / GE_U
    0x68: 0, 0x69: 0, 0x6C: 0, 0x6D: 0,  # BIT_AND / BIT_OR
    0x70: 0, 0x71: 0, 0x74: 0, 0x75: 0,  # BIT_XOR / BIT_NOT
    0x78: 0, 0x79: 0, 0x7A: 0, 0x7B: 0,  # BOOL_*
    0x7C: 2, 0x80: 2,                    # JMP / JMP_IF_NOT
    0x84: 4, 0x88: 0, 0x8C: 0,           # CALL / RET / RET_VOID
    0x90: 0, 0x91: 0, 0x92: 0,           # POP / DUP / SWAP
    0x94: 2,                             # BUILTIN
    0x98: 2, 0x9C: 1, 0xA0: 1, 0xA4: 2,  # FB_*
    0xA8: 4, 0xAC: 4, 0xAD: 6, 0xAE: 6,  # arrays / COPY_REGION
    0xB0: 4, 0xB4: 4,                    # *_ARRAY_DEREF
    0xB8: 7, 0xBC: 4, 0xC0: 4, 0xC4: 4,  # STR_INIT/LOAD/STORE/LEN
    0xC8: 8, 0xCC: 8, 0xD0: 8, 0xD4: 4,  # FIND/REPLACE/INSERT/DELETE
    0xD8: 4, 0xDC: 4, 0xE0: 4, 0xE4: 8,  # LEFT/RIGHT/MID/CONCAT
    0xE8: 4, 0xEC: 4, 0xED: 4, 0xF0: 4, 0xF1: 4,  # string arrays
    0xF4: 7, 0xF5: 7,                    # CMP_BR
    0xF8: 7,                             # METHOD_CALL
}

# Opcodes rejected at load: floats, 64-bit integer operations, strings, and
# the OOP METHOD_CALL extension. LOAD_CONST_I64 and ADD/SUB/MUL_I64 are
# accepted: the compiler builds array indices with them (the lower bound and a
# field offset inside a structure), even for 32-bit programs. 64-bit variables
# are still rejected by their type tag.
_UNSUPPORTED_OPS = set(
    [
        0x02, 0x03, 0x08,
        0x22, 0x23, 0x26, 0x27, 0x2A, 0x2B,
        0x2D, 0x2E, 0x2F, 0x31, 0x32, 0x33, 0x35, 0x39, 0x3D,
        0x41, 0x42, 0x43, 0x45, 0x46, 0x47, 0x49, 0x4A, 0x4B,
        0x4D, 0x4E, 0x4F, 0x51, 0x52, 0x53, 0x55, 0x56, 0x57,
        0x59, 0x5D, 0x61, 0x65, 0x69, 0x6D, 0x71, 0x75,
        0xB8, 0xBC, 0xC0, 0xC4, 0xC8, 0xCC, 0xD0, 0xD4,
        0xD8, 0xDC, 0xE0, 0xE4, 0xE8, 0xEC, 0xED, 0xF0, 0xF1,
        0xF5, 0xF8,
    ]
)

# Supported BUILTIN ids (compiler/container/src/builtin.rs); MUX_I32 ids
# 0x0402..0x0410 are added below.
_SUPPORTED_BUILTINS = set(
    [
        0x0340,  # EXPT_I32
        0x0343, 0x0344, 0x0345, 0x0346, 0x0347,  # ABS/MIN/MAX/LIMIT/SEL _I32
        0x0348, 0x034A, 0x034C, 0x034E,  # SHL/SHR/ROL/ROR _I32
        0x0350, 0x0351, 0x0352, 0x0353,  # ROL/ROR _U8/_U16
        0x0366, 0x0367, 0x0368,  # MIN/MAX/LIMIT _U32
        0x0391, 0x0392, 0x0393,  # BCD_TO_INT_8/16/32
        0x0395, 0x0396, 0x0397,  # INT_TO_BCD_8/16/32
        0x0399,  # CONV_I32_TO_BOOL
        0x03A7,  # EXPT_U32
        0x03AB,  # CHECK_SUBSCRIPT_U32
    ]
)
for _n in range(2, 17):
    _SUPPORTED_BUILTINS.add(0x0400 + _n)

# Debug VAR_NAME iec_type_tag values for the unsupported data types.
_UNSUPPORTED_TYPE_TAGS = set([4, 8, 9, 10, 14, 15, 16, 18, 19, 20, 21, 22, 23, 24])
_TAG_NAMES = {
    4: "LINT", 8: "ULINT", 9: "REAL", 10: "LREAL", 14: "LWORD",
    15: "STRING", 16: "WSTRING", 18: "LTIME", 19: "DATE", 20: "LDATE",
    21: "TIME_OF_DAY", 22: "LTOD", 23: "DATE_AND_TIME", 24: "LDT",
}

_PROGRAM_LIMIT_BYTES = 16 * 1024
_STACK_LIMIT_SLOTS = 1024 // 8

# Names of the process-image convention variables: an aggregate (ARRAY or
# STRUCT) with one of these names is exposed to the host as raw bytes.
_IMAGE_NAMES = ("proc_in", "proc_out")

_CMP_EQ, _CMP_NE, _CMP_LT, _CMP_LE, _CMP_GT, _CMP_GE = 0, 1, 2, 3, 4, 5


def _s32(x):
    x &= 0xFFFFFFFF
    return x - 0x100000000 if x & 0x80000000 else x


def _s64(x):
    x &= _M64
    return x - 0x10000000000000000 if x & 0x8000000000000000 else x


def _from_i32(v):
    # v is an i32-range Python int; & sign-extends two's complement to 64.
    return v & _M64


def _div_trunc(a, b):
    q = abs(a) // abs(b)
    return q if (a < 0) == (b < 0) else -q


def _rem_trunc(a, b):
    r = abs(a) % abs(b)
    return r if a >= 0 else -r


def _bcd_to_int(v, digits):
    result = 0
    for i in range(digits):
        nib = (v >> (4 * (digits - 1 - i))) & 0xF
        if nib > 9:
            nib = 0
        result = result * 10 + nib
    return result


def _int_to_bcd(v, digits):
    v %= 10 ** digits
    result = 0
    for i in range(digits):
        result |= (v % 10) << (4 * i)
        v //= 10
    return result


def _rot(v, n, width, left):
    mask = (1 << width) - 1
    v &= mask
    r = n % width
    if not left:
        r = (width - r) % width
    return ((v << r) | (v >> ((width - r) % width))) & mask


class Runtime(object):
    """Loads a .iplc container from RAM and executes it one scan at a time.

    The host owns timing: `step(now_us)` runs exactly one scan cycle using
    the supplied monotonic time (microseconds) as the sole time source.
    """

    def __init__(self, program):
        c = _container.parse(program)
        self._c = c
        self._validate(c)
        self._vars = [0] * c.num_variables
        self._data = bytearray(c.data_region_bytes)
        self.inputs = bytearray(c.input_image_bytes)
        self.outputs = bytearray(c.output_image_bytes)
        self._stack_cap = c.max_stack_depth
        self._scan_count = 0
        self._faulted = None
        self._names = {}
        for vi, fid, _section, tag, name in c.var_names:
            cur = self._names.get(name)
            if cur is None or (
                fid == _container.GLOBAL_SCOPE and cur[2] != _container.GLOBAL_SCOPE
            ):
                self._names[name] = (vi, tag, fid)
        # Program-instance scopes, in task-table order.
        self._scopes = []
        for prog in c.programs:
            self._scopes.append((c.shared_globals_size, prog[3], prog[4]))
        # Run each instance's init function once, at uptime 0.
        try:
            for prog, scope in zip(c.programs, self._scopes):
                self._execute(prog[7], scope, 0)
        except Trap as trap:
            self._faulted = trap
            raise
        # Resolve the proc_in/proc_out process images: the variable's slot
        # (set by init) holds the aggregate's data-region offset, and the
        # byte size was inferred from descriptor use during validation.
        self._images = {}
        for name in _IMAGE_NAMES:
            ent = self._names.get(name)
            if ent is None:
                continue
            size = self._var_agg_bytes.get(ent[0])
            if not size:
                continue
            offset = self._vars[ent[0]] & 0xFFFFFFFF
            if offset + size <= len(self._data):
                self._images[name] = (offset, size)

    @property
    def scan_count(self):
        return self._scan_count

    @property
    def faulted(self):
        return self._faulted is not None

    def step(self, now_us):
        """Runs one scan cycle at host time `now_us` (microseconds)."""
        if self._faulted is not None:
            raise Trap(self._faulted.v_code, "runtime is faulted; create a new Runtime")
        c = self._c
        if c.flags & _container.FLAG_HAS_SYSTEM_UPTIME:
            ms = now_us // 1000
            self._vars[0] = _from_i32(_s32(ms))
            self._vars[1] = ms & _M64
        try:
            for prog, scope in zip(c.programs, self._scopes):
                self._execute(prog[2], scope, now_us)
        except Trap as trap:
            self._faulted = trap
            raise
        self._scan_count += 1

    def names(self):
        """Returns the peekable variable names, sorted."""
        return sorted(self._names.keys())

    def image_size(self, name):
        """Byte size of the `proc_in`/`proc_out` image, or None if absent."""
        img = self._images.get(name)
        return img[1] if img else None

    def image_read(self, name, offset=0, length=None):
        """Returns `length` raw bytes of the named image from `offset`.

        With no `length`, reads to the end of the image. Each array element
        or structure field of the image occupies one little-endian 8-byte
        slot.
        """
        base, size = self._image(name)
        if length is None:
            length = size - offset
        if offset < 0 or length < 0 or offset + length > size:
            raise IronplcError(
                "read of %d bytes at %d outside '%s' (%d bytes)"
                % (length, offset, name, size)
            )
        return bytes(self._data[base + offset : base + offset + length])

    def image_write(self, name, data, offset=0):
        """Writes raw bytes into the named image at `offset`."""
        base, size = self._image(name)
        if offset < 0 or offset + len(data) > size:
            raise IronplcError(
                "write of %d bytes at %d outside '%s' (%d bytes)"
                % (len(data), offset, name, size)
            )
        self._data[base + offset : base + offset + len(data)] = bytes(data)

    def _image(self, name):
        img = self._images.get(name)
        if img is None:
            raise IronplcError("no process image '%s' in this program" % name)
        return img

    def peek(self, name):
        """Returns the value of the named variable as a Python value."""
        vi, tag, _fid = self._lookup(name)
        slot = self._vars[vi]
        if tag == 0:
            return (slot & 0xFFFFFFFF) != 0
        if tag == 1:  # SINT
            v = slot & 0xFF
            return v - 0x100 if v & 0x80 else v
        if tag == 2:  # INT
            v = slot & 0xFFFF
            return v - 0x10000 if v & 0x8000 else v
        if tag in (3, 17, 255):  # DINT, TIME (ms), OTHER (enum ordinal)
            return _s32(slot)
        if tag in (5, 11):  # USINT, BYTE
            return slot & 0xFF
        if tag in (6, 12):  # UINT, WORD
            return slot & 0xFFFF
        if tag in (7, 13):  # UDINT, DWORD
            return slot & 0xFFFFFFFF
        if tag in (25, 26, 27):
            raise IronplcError("'%s' is an aggregate; peek reads scalars only" % name)
        raise IronplcError("'%s' has unsupported type tag %d" % (name, tag))

    def poke(self, name, value):
        """Sets the named variable from a Python value."""
        vi, tag, _fid = self._lookup(name)
        if tag == 0:
            self._vars[vi] = 1 if value else 0
            return
        if tag in (25, 26, 27):
            raise IronplcError("'%s' is an aggregate; poke writes scalars only" % name)
        if tag in (1, 2, 3, 17, 255):  # signed and enum: wrap to i32 slot
            self._vars[vi] = _from_i32(_s32(int(value)))
        elif tag in (5, 11):
            self._vars[vi] = int(value) & 0xFF
        elif tag in (6, 12):
            self._vars[vi] = int(value) & 0xFFFF
        elif tag in (7, 13):
            self._vars[vi] = _from_i32(_s32(int(value) & 0xFFFFFFFF))
        else:
            raise IronplcError("'%s' has unsupported type tag %d" % (name, tag))

    def _lookup(self, name):
        ent = self._names.get(name)
        if ent is None:
            raise IronplcError("unknown variable '%s'" % name)
        if ent[0] >= len(self._vars):
            raise Trap("V9005", "invalid variable index %d" % ent[0])
        return ent

    # --- Load-time validation ---

    def _validate(self, c):
        if c.max_call_depth == 0:
            raise Trap("V9017", "container declares zero max call depth")
        if (c.flags & _container.FLAG_HAS_SYSTEM_UPTIME) and c.num_variables < 2:
            raise Trap("V9019", "system uptime flag needs variable slots 0 and 1")
        if c.code_section_size + c.const_section_size > _PROGRAM_LIMIT_BYTES:
            raise UnsupportedError(
                "program is %d bytes; the limit is %d"
                % (c.code_section_size + c.const_section_size, _PROGRAM_LIMIT_BYTES)
            )
        if c.max_stack_depth > _STACK_LIMIT_SLOTS:
            raise UnsupportedError(
                "program needs %d stack slots; the limit is %d"
                % (c.max_stack_depth, _STACK_LIMIT_SLOTS)
            )
        if len(c.tasks) != 1:
            raise UnsupportedError("only one task is supported; found %d" % len(c.tasks))
        if c.tasks[0][2] == 1:
            raise UnsupportedError("event tasks are not supported")
        for _vi, _fid, _section, tag, name in c.var_names:
            if (c.flags & _container.FLAG_HAS_SYSTEM_UPTIME) and _vi < 2:
                # Slots 0 and 1 are the compiler's hidden uptime variables
                # (__SYSTEM_UP_TIME / __SYSTEM_UP_LTIME). The runtime writes
                # them itself, so the LTIME one does not make the program
                # use an unsupported type.
                continue
            if tag in _UNSUPPORTED_TYPE_TAGS:
                raise UnsupportedError(
                    "variable '%s' has unsupported type %s"
                    % (name, _TAG_NAMES.get(tag, str(tag)))
                )
        # var index -> aggregate byte size, inferred from the array
        # descriptors the bytecode uses with that variable (elements x
        # stride). Used to size the proc_in/proc_out process images.
        self._var_agg_bytes = {}
        for fid in c.functions:
            self._scan_body(c, fid)

    def _scan_body(self, c, fid):
        code = c.functions[fid][0]
        descs = c.array_descriptors
        agg_bytes = self._var_agg_bytes
        n = len(code)
        pc = 0
        while pc < n:
            op = code[pc]
            size = _SIZES.get(op)
            if size is None:
                raise UnsupportedError(
                    "function %d: unknown opcode 0x%02X at %d" % (fid, op, pc)
                )
            if op in _UNSUPPORTED_OPS:
                raise UnsupportedError(
                    "function %d: unsupported instruction 0x%02X at %d" % (fid, op, pc)
                )
            if pc + 1 + size > n:
                raise UnsupportedError(
                    "function %d: truncated instruction at %d" % (fid, pc)
                )
            if op == BUILTIN:
                (bid,) = struct.unpack_from("<H", code, pc + 1)
                if bid not in _SUPPORTED_BUILTINS:
                    raise UnsupportedError(
                        "function %d: unsupported builtin 0x%04X at %d" % (fid, bid, pc)
                    )
            elif op == FB_CALL:
                (tid,) = struct.unpack_from("<H", code, pc + 1)
                if tid in _intrinsics.UNSUPPORTED_64BIT:
                    raise UnsupportedError(
                        "function %d: unsupported 64-bit counter 0x%04X at %d"
                        % (fid, tid, pc)
                    )
            elif op in (LOAD_ARRAY, STORE_ARRAY, COPY_REGION):
                vi, di = struct.unpack_from("<HH", code, pc + 1)
                if di < len(descs):
                    nbytes = descs[di][1] * descs[di][3]
                    if nbytes > agg_bytes.get(vi, 0):
                        agg_bytes[vi] = nbytes
            pc += 1 + size

    # --- Interpreter ---

    def _execute(self, entry_fid, entry_scope, uptime_us):
        c = self._c
        funcs = c.functions
        consts = c.constants
        descs = c.array_descriptors
        vars_ = self._vars
        nvars = len(vars_)
        data = self._data
        ndata = len(data)
        stack = []
        cap = self._stack_cap
        max_frames = c.max_call_depth
        # Frame: [function_id, pc, scope, fb_return]; scope is
        # (shared_globals_size, instance_offset, instance_count).
        frames = [[entry_fid, 0, entry_scope, None]]
        eshared, eoff, ecnt = entry_scope

        def check_scope(scope, idx):
            if idx < scope[0] or (idx >= scope[1] and idx - scope[1] < scope[2]):
                return
            raise Trap("V9005", "variable index %d outside scope" % idx)

        def check_entry_scope(idx):
            if idx < eshared or (idx >= eoff and idx - eoff < ecnt):
                return
            raise Trap("V9005", "variable index %d outside scope" % idx)

        def push(v):
            if len(stack) >= cap:
                raise Trap("V9001", "operand stack overflow")
            stack.append(v)

        def pop():
            if not stack:
                raise Trap("V9002", "operand stack underflow")
            return stack.pop()

        def peek():
            if not stack:
                raise Trap("V9002", "operand stack underflow")
            return stack[-1]

        def const_i32(idx):
            if idx >= len(consts) or consts[idx][0] != _container.CONST_I32:
                raise Trap("V9004", "invalid constant index %d" % idx)
            return consts[idx][1]

        def const_i64(idx):
            if idx >= len(consts) or consts[idx][0] not in (
                _container.CONST_I64,
                _container.CONST_U64,
            ):
                raise Trap("V9004", "invalid constant index %d" % idx)
            return consts[idx][1]

        def load_var(idx):
            if idx >= nvars:
                raise Trap("V9005", "invalid variable index %d" % idx)
            return vars_[idx]

        def store_var(idx, v):
            if idx >= nvars:
                raise Trap("V9005", "invalid variable index %d" % idx)
            vars_[idx] = v

        def deref(ref):
            if ref == _NULL_REF:
                raise Trap("V4004", "null reference dereference")
            if ref > 0xFFFF:
                raise Trap("V9005", "slot is not a variable reference")
            check_entry_scope(ref)
            return ref

        def array_bounds(desc_index, index_i64, vi):
            if desc_index >= len(descs):
                raise Trap("V9005", "invalid array descriptor %d" % desc_index)
            total = descs[desc_index][1]
            if index_i64 < 0 or index_i64 >= total:
                raise Trap(
                    "V4005",
                    "index %d out of bounds for var %d (%d elements)"
                    % (index_i64, vi, total),
                )
            return index_i64

        def data_slot_read(offset):
            if offset + 8 > ndata:
                raise Trap("V9008", "data region out of bounds at %d" % offset)
            (v,) = struct.unpack_from("<Q", data, offset)
            return v

        def data_slot_write(offset, v):
            if offset + 8 > ndata:
                raise Trap("V9008", "data region out of bounds at %d" % offset)
            struct.pack_into("<Q", data, offset, v)

        def frame_return():
            fr = frames.pop()
            fbr = fr[3]
            if fbr is not None:
                start, voff, nfields = fbr
                for i in range(nfields):
                    data_slot_write(start + i * 8, load_var(voff + i))

        while frames:
            fr = frames[-1]
            fid = fr[0]
            pc = fr[1]
            scope = fr[2]
            f = funcs.get(fid)
            if f is None:
                raise Trap("V9006", "invalid function id %d" % fid)
            code = f[0]
            n = len(code)
            switch_frame = False
            while not switch_frame:
                if pc < 0 or pc >= n:
                    # Fell off the end: treated as RET_VOID (ADR-0044).
                    frame_return()
                    break
                op = code[pc]
                pc += 1

                if op == LOAD_CONST_I32:
                    if pc + 2 > n:
                        raise Trap("V9011", "bytecode ended mid-instruction")
                    idx = code[pc] | (code[pc + 1] << 8)
                    pc += 2
                    push(_from_i32(const_i32(idx)))
                elif op == LOAD_CONST_I64:
                    if pc + 2 > n:
                        raise Trap("V9011", "bytecode ended mid-instruction")
                    idx = code[pc] | (code[pc + 1] << 8)
                    pc += 2
                    push(const_i64(idx) & _M64)
                elif LOAD_VAR_I32 <= op <= LOAD_VAR_F64:
                    if pc + 2 > n:
                        raise Trap("V9011", "bytecode ended mid-instruction")
                    idx = code[pc] | (code[pc + 1] << 8)
                    pc += 2
                    check_scope(scope, idx)
                    push(load_var(idx))
                elif STORE_VAR_I32 <= op <= STORE_VAR_F64:
                    if pc + 2 > n:
                        raise Trap("V9011", "bytecode ended mid-instruction")
                    idx = code[pc] | (code[pc + 1] << 8)
                    pc += 2
                    check_scope(scope, idx)
                    store_var(idx, pop())
                elif op == LOAD_TRUE:
                    push(1)
                elif op == LOAD_FALSE:
                    push(0)
                elif op == ADD_I32:
                    b = _s32(pop())
                    a = _s32(pop())
                    push(_from_i32(_s32(a + b)))
                elif op == SUB_I32:
                    b = _s32(pop())
                    a = _s32(pop())
                    push(_from_i32(_s32(a - b)))
                elif op == MUL_I32:
                    b = _s32(pop())
                    a = _s32(pop())
                    push(_from_i32(_s32(a * b)))
                elif op == ADD_I64 or op == SUB_I64 or op == MUL_I64:
                    b = _s64(pop())
                    a = _s64(pop())
                    if op == ADD_I64:
                        r = a + b
                    elif op == SUB_I64:
                        r = a - b
                    else:
                        r = a * b
                    push(r & _M64)                 # wraps at 64 bits, as the Rust VM
                elif op == NEG_I32:
                    push(_from_i32(_s32(-_s32(pop()))))
                elif op == DIV_I32 or op == MOD_I32:
                    b = _s32(pop())
                    a = _s32(pop())
                    if b == 0:
                        raise Trap("V4001", "divide by zero")
                    r = _div_trunc(a, b) if op == DIV_I32 else _rem_trunc(a, b)
                    push(_from_i32(_s32(r)))
                elif op == DIV_U32 or op == MOD_U32:
                    b = pop() & 0xFFFFFFFF
                    a = pop() & 0xFFFFFFFF
                    if b == 0:
                        raise Trap("V4001", "divide by zero")
                    r = a // b if op == DIV_U32 else a % b
                    push(_from_i32(_s32(r)))
                elif EQ_I32 <= op <= GE_I32 and (op & 3) == 0:
                    b = _s32(pop())
                    a = _s32(pop())
                    if op == EQ_I32:
                        t = a == b
                    elif op == NE_I32:
                        t = a != b
                    elif op == LT_I32:
                        t = a < b
                    elif op == LE_I32:
                        t = a <= b
                    elif op == GT_I32:
                        t = a > b
                    else:
                        t = a >= b
                    push(1 if t else 0)
                elif op in (LT_U32, LE_U32, GT_U32, GE_U32):
                    b = pop() & 0xFFFFFFFF
                    a = pop() & 0xFFFFFFFF
                    if op == LT_U32:
                        t = a < b
                    elif op == LE_U32:
                        t = a <= b
                    elif op == GT_U32:
                        t = a > b
                    else:
                        t = a >= b
                    push(1 if t else 0)
                elif op == BIT_AND_32 or op == BIT_OR_32 or op == BIT_XOR_32:
                    b = _s32(pop())
                    a = _s32(pop())
                    if op == BIT_AND_32:
                        r = a & b
                    elif op == BIT_OR_32:
                        r = a | b
                    else:
                        r = a ^ b
                    push(_from_i32(r))
                elif op == BIT_NOT_32:
                    push(_from_i32(~_s32(pop())))
                elif op == BOOL_AND or op == BOOL_OR or op == BOOL_XOR:
                    b = (pop() & 0xFFFFFFFF) != 0
                    a = (pop() & 0xFFFFFFFF) != 0
                    if op == BOOL_AND:
                        t = a and b
                    elif op == BOOL_OR:
                        t = a or b
                    else:
                        t = a != b
                    push(1 if t else 0)
                elif op == BOOL_NOT:
                    push(1 if (pop() & 0xFFFFFFFF) == 0 else 0)
                elif op == TRUNC_I8 or op == TRUNC_U8 or op == TRUNC_I16 or op == TRUNC_U16:
                    a = pop()
                    if op == TRUNC_I8:
                        v = a & 0xFF
                        v = v - 0x100 if v & 0x80 else v
                    elif op == TRUNC_U8:
                        v = a & 0xFF
                    elif op == TRUNC_I16:
                        v = a & 0xFFFF
                        v = v - 0x10000 if v & 0x8000 else v
                    else:
                        v = a & 0xFFFF
                    push(_from_i32(v))
                elif op == JMP:
                    if pc + 2 > n:
                        raise Trap("V9011", "bytecode ended mid-instruction")
                    off = code[pc] | (code[pc + 1] << 8)
                    pc += 2
                    if off >= 0x8000:
                        off -= 0x10000
                    pc += off
                elif op == JMP_IF_NOT:
                    if pc + 2 > n:
                        raise Trap("V9011", "bytecode ended mid-instruction")
                    off = code[pc] | (code[pc + 1] << 8)
                    pc += 2
                    if off >= 0x8000:
                        off -= 0x10000
                    if (pop() & 0xFFFFFFFF) == 0:
                        pc += off
                elif op == CMP_BR_I32:
                    if pc + 7 > n:
                        raise Trap("V9011", "bytecode ended mid-instruction")
                    cmp_op = code[pc]
                    vi = code[pc + 1] | (code[pc + 2] << 8)
                    ci = code[pc + 3] | (code[pc + 4] << 8)
                    off = code[pc + 5] | (code[pc + 6] << 8)
                    pc += 7
                    if off >= 0x8000:
                        off -= 0x10000
                    check_scope(scope, vi)
                    cur = _s32(load_var(vi))
                    cnst = const_i32(ci)
                    if cmp_op == _CMP_EQ:
                        t = cur == cnst
                    elif cmp_op == _CMP_NE:
                        t = cur != cnst
                    elif cmp_op == _CMP_LT:
                        t = cur < cnst
                    elif cmp_op == _CMP_LE:
                        t = cur <= cnst
                    elif cmp_op == _CMP_GT:
                        t = cur > cnst
                    elif cmp_op == _CMP_GE:
                        t = cur >= cnst
                    else:
                        raise Trap("V9013", "invalid comparison op %d" % cmp_op)
                    if t:
                        pc += off
                elif op == POP:
                    pop()
                elif op == DUP:
                    push(peek())
                elif op == SWAP:
                    if len(stack) < 2:
                        raise Trap("V9002", "operand stack underflow")
                    stack[-1], stack[-2] = stack[-2], stack[-1]
                elif op == BUILTIN:
                    if pc + 2 > n:
                        raise Trap("V9011", "bytecode ended mid-instruction")
                    bid = code[pc] | (code[pc + 1] << 8)
                    pc += 2
                    self._builtin(bid, stack, push, pop)
                elif op == CALL:
                    if pc + 4 > n:
                        raise Trap("V9011", "bytecode ended mid-instruction")
                    callee = code[pc] | (code[pc + 1] << 8)
                    var_off = code[pc + 2] | (code[pc + 3] << 8)
                    pc += 4
                    cf = funcs.get(callee)
                    if cf is None:
                        raise Trap("V9006", "invalid function id %d" % callee)
                    num_locals = cf[1]
                    num_params = cf[2]
                    for i in range(num_params - 1, -1, -1):
                        store_var(var_off + i, pop())
                    if len(frames) >= max_frames:
                        raise Trap("V9012", "call stack overflow")
                    fr[1] = pc
                    frames.append(
                        [callee, 0, (scope[0], var_off, num_locals), None]
                    )
                    switch_frame = True
                elif op == RET or op == RET_VOID:
                    frame_return()
                    switch_frame = True
                elif op == LOAD_INDIRECT:
                    push(load_var(deref(pop())))
                elif op == STORE_INDIRECT:
                    target = deref(pop())
                    store_var(target, pop())
                elif op == FB_LOAD_INSTANCE:
                    if pc + 2 > n:
                        raise Trap("V9011", "bytecode ended mid-instruction")
                    idx = code[pc] | (code[pc + 1] << 8)
                    pc += 2
                    check_scope(scope, idx)
                    push(load_var(idx))
                elif op == FB_STORE_PARAM:
                    if pc + 1 > n:
                        raise Trap("V9011", "bytecode ended mid-instruction")
                    field = code[pc]
                    pc += 1
                    value = pop()
                    data_slot_write((peek() & 0xFFFFFFFF) + field * 8, value)
                elif op == FB_LOAD_PARAM:
                    if pc + 1 > n:
                        raise Trap("V9011", "bytecode ended mid-instruction")
                    field = code[pc]
                    pc += 1
                    push(data_slot_read((peek() & 0xFFFFFFFF) + field * 8))
                elif op == FB_CALL:
                    if pc + 2 > n:
                        raise Trap("V9011", "bytecode ended mid-instruction")
                    tid = code[pc] | (code[pc + 1] << 8)
                    pc += 2
                    start = peek() & 0xFFFFFFFF
                    if not _intrinsics.call(tid, data, start, uptime_us):
                        user = c.user_fbs.get(tid)
                        if user is None:
                            raise Trap("V9010", "invalid FB type id 0x%04X" % tid)
                        body_fid, var_off, nfields = user
                        bf = funcs.get(body_fid)
                        if bf is None:
                            raise Trap("V9006", "invalid function id %d" % body_fid)
                        for i in range(nfields):
                            store_var(var_off + i, data_slot_read(start + i * 8))
                        if len(frames) >= max_frames:
                            raise Trap("V9012", "call stack overflow")
                        fr[1] = pc
                        frames.append(
                            [
                                body_fid,
                                0,
                                (scope[0], var_off, bf[1]),
                                (start, var_off, nfields),
                            ]
                        )
                        switch_frame = True
                elif op == LOAD_ARRAY or op == STORE_ARRAY:
                    if pc + 4 > n:
                        raise Trap("V9011", "bytecode ended mid-instruction")
                    vi = code[pc] | (code[pc + 1] << 8)
                    di = code[pc + 2] | (code[pc + 3] << 8)
                    pc += 4
                    index = array_bounds(di, _s64(pop()), vi)
                    check_scope(scope, vi)
                    offset = (load_var(vi) & 0xFFFFFFFF) + index * 8
                    if op == LOAD_ARRAY:
                        push(data_slot_read(offset))
                    else:
                        data_slot_write(offset, pop())
                elif op == LOAD_ARRAY_DEREF or op == STORE_ARRAY_DEREF:
                    if pc + 4 > n:
                        raise Trap("V9011", "bytecode ended mid-instruction")
                    ri = code[pc] | (code[pc + 1] << 8)
                    di = code[pc + 2] | (code[pc + 3] << 8)
                    pc += 4
                    index_i64 = _s64(pop())
                    value = pop() if op == STORE_ARRAY_DEREF else None
                    check_scope(scope, ri)
                    target = deref(load_var(ri))
                    index = array_bounds(di, index_i64, target)
                    offset = (load_var(target) & 0xFFFFFFFF) + index * 8
                    if op == LOAD_ARRAY_DEREF:
                        push(data_slot_read(offset))
                    else:
                        data_slot_write(offset, value)
                elif op == COPY_REGION or op == COPY_REGION_DEREF:
                    if pc + 6 > n:
                        raise Trap("V9011", "bytecode ended mid-instruction")
                    vi = code[pc] | (code[pc + 1] << 8)
                    dd = code[pc + 2] | (code[pc + 3] << 8)
                    sd = code[pc + 4] | (code[pc + 5] << 8)
                    pc += 6
                    src_off = pop() & 0xFFFFFFFF
                    if dd >= len(descs) or sd >= len(descs):
                        raise Trap("V9005", "invalid array descriptor for copy")
                    dst_bytes = descs[dd][1] * descs[dd][3]
                    src_bytes = descs[sd][1] * descs[sd][3]
                    if dst_bytes != src_bytes:
                        raise Trap(
                            "V9018",
                            "region copy size mismatch (%d vs %d)"
                            % (dst_bytes, src_bytes),
                        )
                    if op == COPY_REGION:
                        check_scope(scope, vi)
                        dst_off = load_var(vi) & 0xFFFFFFFF
                    else:
                        check_scope(scope, vi)
                        dst_off = load_var(deref(load_var(vi))) & 0xFFFFFFFF
                    if dst_off + dst_bytes > ndata or src_off + dst_bytes > ndata:
                        raise Trap("V9008", "data region out of bounds in copy")
                    data[dst_off : dst_off + dst_bytes] = bytes(
                        data[src_off : src_off + dst_bytes]
                    )
                else:
                    raise Trap("V9003", "invalid instruction 0x%02X" % op)

                if not switch_frame:
                    fr[1] = pc

    # --- BUILTIN dispatch (supported subset) ---

    def _builtin(self, bid, stack, push, pop):
        if 0x0402 <= bid <= 0x0410:  # MUX_I32, n inputs
            num = bid - 0x0400
            if len(stack) < num + 1:
                raise Trap("V9002", "operand stack underflow")
            k = _s32(stack[-1 - num])
            idx = min(max(k, 0), num - 1)
            selected = _s32(stack[-1 - (num - 1 - idx)])
            del stack[-(num + 1) :]
            push(_from_i32(selected))
        elif bid == 0x0343:  # ABS_I32
            push(_from_i32(_s32(abs(_s32(pop())))))
        elif bid == 0x0344 or bid == 0x0345:  # MIN_I32 / MAX_I32
            b = _s32(pop())
            a = _s32(pop())
            push(_from_i32(min(a, b) if bid == 0x0344 else max(a, b)))
        elif bid == 0x0346:  # LIMIT_I32: pops MX, IN, MN
            mx = _s32(pop())
            v = _s32(pop())
            mn = _s32(pop())
            push(_from_i32(min(max(v, mn), mx)))
        elif bid == 0x0347:  # SEL_I32: pops IN1, IN0, G
            in1 = _s32(pop())
            in0 = _s32(pop())
            g = _s32(pop())
            push(_from_i32(in0 if g == 0 else in1))
        elif bid == 0x0348:  # SHL_I32 (shift count masked to 5 bits)
            sh = _s32(pop()) & 31
            a = _s32(pop())
            push(_from_i32(_s32(a << sh)))
        elif bid == 0x034A:  # SHR_I32 (logical)
            sh = _s32(pop()) & 31
            a = pop() & 0xFFFFFFFF
            push(_from_i32(_s32(a >> sh)))
        elif bid == 0x034C or bid == 0x034E:  # ROL_I32 / ROR_I32
            sh = _s32(pop())
            a = pop()
            push(_from_i32(_s32(_rot(a, sh, 32, bid == 0x034C))))
        elif bid in (0x0350, 0x0351, 0x0352, 0x0353):  # ROL/ROR _U8/_U16
            sh = _s32(pop())
            a = pop()
            width = 8 if bid in (0x0350, 0x0352) else 16
            left = bid in (0x0350, 0x0351)
            push(_from_i32(_rot(a, sh, width, left)))
        elif bid == 0x0366 or bid == 0x0367:  # MIN_U32 / MAX_U32
            b = pop() & 0xFFFFFFFF
            a = pop() & 0xFFFFFFFF
            r = min(a, b) if bid == 0x0366 else max(a, b)
            push(_from_i32(_s32(r)))
        elif bid == 0x0368:  # LIMIT_U32
            mx = pop() & 0xFFFFFFFF
            v = pop() & 0xFFFFFFFF
            mn = pop() & 0xFFFFFFFF
            push(_from_i32(_s32(min(max(v, mn), mx))))
        elif bid == 0x0340:  # EXPT_I32
            b = _s32(pop())
            a = _s32(pop())
            if b < 0:
                raise Trap("V4002", "negative exponent")
            push(_from_i32(_s32(pow(a, b, 0x100000000))))
        elif bid == 0x03A7:  # EXPT_U32
            b = pop() & 0xFFFFFFFF
            a = pop() & 0xFFFFFFFF
            push(_from_i32(_s32(pow(a, b, 0x100000000))))
        elif bid in (0x0391, 0x0392, 0x0393):  # BCD_TO_INT_8/16/32
            digits = {0x0391: 2, 0x0392: 4, 0x0393: 8}[bid]
            a = pop() & ((1 << (digits * 4)) - 1)
            push(_from_i32(_s32(_bcd_to_int(a, digits))))
        elif bid in (0x0395, 0x0396, 0x0397):  # INT_TO_BCD_8/16/32
            digits = {0x0395: 2, 0x0396: 4, 0x0397: 8}[bid]
            a = pop() & ((1 << (digits * 4)) - 1)
            push(_from_i32(_s32(_int_to_bcd(a, digits))))
        elif bid == 0x0399:  # CONV_I32_TO_BOOL
            push(1 if (pop() & 0xFFFFFFFF) != 0 else 0)
        elif bid == 0x03AB:  # CHECK_SUBSCRIPT_U32
            v = pop() & 0xFFFFFFFF
            if v > 0x7FFFFFFF:
                raise Trap("V4007", "subscript %d outside DINT range" % v)
            push(v)
        else:
            raise Trap("V9007", "invalid builtin id 0x%04X" % bid)
