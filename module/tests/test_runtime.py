"""Tests for the ironplc MicroPython runtime (run with CPython unittest)."""

import os
import struct
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))
sys.path.insert(0, _HERE)

import builder  # noqa: E402
from builder import (  # noqa: E402
    ADD_I32,
    ADD_I64,
    MUL_I64,
    SUB_I64,
    DIV_I32,
    LOAD_FALSE,
    POP,
    RET,
    RET_VOID,
    builtin,
    call,
    fb_call,
    fb_load_instance,
    fb_load_param,
    fb_store_param,
    load_const,
    load_const_i64,
    load_var,
    store_var,
)
from ironplc import ContainerError, IronplcError, Runtime, Trap, UnsupportedError  # noqa: E402

_GOLDEN = os.path.join(_HERE, "fixtures", "steel_thread.iplc")
_GOLDEN_DEBUG = os.path.join(_HERE, "fixtures", "debug_source_file_table.iplc")

_INIT = (0, RET_VOID, 0, 0)


class GoldenContainerTest(unittest.TestCase):
    """The frozen steel-thread container (x := 10; y := x + 32) must produce
    the same values the Rust VM dumps: x=10, y=42."""

    def test_golden_when_one_scan_then_matches_rust_dump(self):
        with open(_GOLDEN, "rb") as f:
            rt = Runtime(f.read())
        rt.step(0)
        self.assertEqual(rt.peek("x"), 10)
        self.assertEqual(rt.peek("y"), 42)
        self.assertEqual(rt.scan_count, 1)

    def test_golden_when_extra_debug_tables_then_skipped_and_rejected_like_rust(self):
        # Same steel-thread bytecode plus SOURCE_FILE and LINE_MAP debug
        # sub-tables, which the parser must skip by size. The fixture
        # declares max_call_depth=0, which the Rust VM rejects with V9017;
        # this runtime must do the same.
        from ironplc import container as _container

        with open(_GOLDEN_DEBUG, "rb") as f:
            data = f.read()
        parsed = _container.parse(data)
        names = [entry[4] for entry in parsed.var_names]
        self.assertIn("x", names)
        self.assertIn("y", names)
        with self.assertRaises(Trap) as ctx:
            Runtime(data)
        self.assertEqual(ctx.exception.v_code, "V9017")


class PeekPokeTest(unittest.TestCase):
    def _runtime(self):
        # y := x + 1
        scan = load_var(0) + load_const(0) + ADD_I32 + store_var(1) + RET_VOID
        data = builder.build(
            [_INIT, (1, scan, 0, 0)],
            constants=[1],
            num_variables=2,
            debug_vars=[(0, 3, "x"), (1, 3, "y")],
        )
        return Runtime(data)

    def test_poke_when_value_set_then_scan_uses_it(self):
        rt = self._runtime()
        rt.poke("x", 41)
        rt.step(0)
        self.assertEqual(rt.peek("y"), 42)

    def test_poke_when_negative_then_sign_preserved(self):
        rt = self._runtime()
        rt.poke("x", -2)
        rt.step(0)
        self.assertEqual(rt.peek("y"), -1)

    def test_peek_when_unknown_name_then_raises(self):
        rt = self._runtime()
        self.assertRaises(IronplcError, rt.peek, "nope")


class CallTest(unittest.TestCase):
    def test_call_when_two_args_then_leftmost_in_lowest_slot(self):
        # y := sub(42, 10) where sub(a, b) = a - b  -> 32
        scan = (
            load_const(0)
            + load_const(1)
            + call(2, 1)
            + store_var(0)
            + RET_VOID
        )
        sub_body = load_var(1) + load_var(2) + b"\x24" + RET  # SUB_I32
        data = builder.build(
            [_INIT, (1, scan, 0, 0), (2, sub_body, 2, 2)],
            constants=[42, 10],
            num_variables=3,
            debug_vars=[(0, 3, "y")],
        )
        rt = Runtime(data)
        rt.step(0)
        self.assertEqual(rt.peek("y"), 32)


class BuiltinTest(unittest.TestCase):
    def test_builtins_when_limit_sel_mux_then_match_rust_pop_order(self):
        # a := LIMIT(0, 15, 10); b := SEL(TRUE, 5, 7); c := MUX(1, 10, 20, 30)
        scan = (
            load_const(0) + load_const(1) + load_const(2)
            + builtin(0x0346) + store_var(0)
            + load_const(3) + load_const(4) + load_const(5)
            + builtin(0x0347) + store_var(1)
            + load_const(3) + load_const(6) + load_const(7) + load_const(8)
            + builtin(0x0403) + store_var(2)
            + RET_VOID
        )
        data = builder.build(
            [_INIT, (1, scan, 0, 0)],
            constants=[0, 15, 10, 1, 5, 7, 10, 20, 30],
            num_variables=3,
            debug_vars=[(0, 3, "a"), (1, 3, "b"), (2, 3, "c")],
        )
        rt = Runtime(data)
        rt.step(0)
        self.assertEqual(rt.peek("a"), 10)  # 15 clamped to MX=10
        self.assertEqual(rt.peek("b"), 7)  # G=1 selects IN1
        self.assertEqual(rt.peek("c"), 20)  # K=1 selects second input


class TimerTest(unittest.TestCase):
    def _runtime(self):
        # TON instance at data offset 0; IN read from var1 each scan.
        scan = (
            fb_load_instance(0)
            + load_var(1) + fb_store_param(0)
            + load_const(0) + fb_store_param(1)  # PT = 100 ms
            + fb_call(0x0010)
            + fb_load_param(2) + store_var(2)  # Q
            + fb_load_param(3) + store_var(3)  # ET
            + POP
            + RET_VOID
        )
        init = LOAD_FALSE + store_var(0) + RET_VOID  # instance offset 0
        data = builder.build(
            [(0, init, 0, 0), (1, scan, 0, 0)],
            constants=[100],
            num_variables=4,
            data_region_bytes=48,
            debug_vars=[(1, 0, "IN"), (2, 0, "Q"), (3, 17, "ET")],
        )
        return Runtime(data)

    def test_ton_when_pt_elapses_then_q_true(self):
        rt = self._runtime()
        rt.poke("IN", True)
        rt.step(0)
        self.assertFalse(rt.peek("Q"))
        self.assertEqual(rt.peek("ET"), 0)
        rt.step(50_000)
        self.assertFalse(rt.peek("Q"))
        self.assertEqual(rt.peek("ET"), 50)
        rt.step(100_000)
        self.assertTrue(rt.peek("Q"))
        self.assertEqual(rt.peek("ET"), 100)

    def test_ton_when_in_drops_then_resets(self):
        rt = self._runtime()
        rt.poke("IN", True)
        rt.step(0)
        rt.step(100_000)
        self.assertTrue(rt.peek("Q"))
        rt.poke("IN", False)
        rt.step(150_000)
        self.assertFalse(rt.peek("Q"))
        self.assertEqual(rt.peek("ET"), 0)


class CounterTest(unittest.TestCase):
    def test_ctu_when_rising_edges_then_counts_to_pv(self):
        # CTU_DINT instance at offset 0; CU read from var1; PV = 2.
        scan = (
            fb_load_instance(0)
            + load_var(1) + fb_store_param(0)  # CU
            + load_const(0) + fb_store_param(2)  # PV
            + fb_call(0x0020)
            + fb_load_param(3) + store_var(2)  # Q
            + fb_load_param(4) + store_var(3)  # CV
            + POP
            + RET_VOID
        )
        init = LOAD_FALSE + store_var(0) + RET_VOID
        data = builder.build(
            [(0, init, 0, 0), (1, scan, 0, 0)],
            constants=[2],
            num_variables=4,
            data_region_bytes=48,
            debug_vars=[(1, 0, "CU"), (2, 0, "Q"), (3, 3, "CV")],
        )
        rt = Runtime(data)
        rt.poke("CU", True)
        rt.step(0)
        self.assertEqual(rt.peek("CV"), 1)
        self.assertFalse(rt.peek("Q"))
        rt.step(0)  # CU held high: no new edge
        self.assertEqual(rt.peek("CV"), 1)
        rt.poke("CU", False)
        rt.step(0)
        rt.poke("CU", True)
        rt.step(0)
        self.assertEqual(rt.peek("CV"), 2)
        self.assertTrue(rt.peek("Q"))


class TrapTest(unittest.TestCase):
    def test_divide_by_zero_when_trapped_then_faulted_and_latched(self):
        scan = load_const(0) + load_const(1) + DIV_I32 + POP + RET_VOID
        data = builder.build(
            [_INIT, (1, scan, 0, 0)], constants=[1, 0], num_variables=0
        )
        rt = Runtime(data)
        with self.assertRaises(Trap) as ctx:
            rt.step(0)
        self.assertEqual(ctx.exception.v_code, "V4001")
        self.assertTrue(rt.faulted)
        self.assertRaises(Trap, rt.step, 0)


class IndexArithmeticTest(unittest.TestCase):
    """LOAD_CONST_I64 and ADD/SUB/MUL_I64, which the compiler uses to build
    array indices (lower bound, field offset inside a structure)."""

    def _run(self, consts, body):
        rt = Runtime(
            builder.build(
                [_INIT, (1, body + store_var(0) + RET_VOID, 0, 0)],
                constants=consts,
                num_variables=1,
            )
        )
        rt.step(0)
        return rt._vars[0]

    def test_add_sub_mul_i64_then_values(self):
        # (5 - 1 + 16) * 3 = 60, with an I32 operand mixed in as the compiler does
        consts = [5, (2, 1), (2, 16), (2, 3)]
        body = (
            load_const(0) + load_const_i64(1) + SUB_I64
            + load_const_i64(2) + ADD_I64
            + load_const_i64(3) + MUL_I64
        )
        self.assertEqual(self._run(consts, body), 60)

    def test_i64_when_overflow_then_wraps_at_64_bits(self):
        consts = [(2, 0x7FFFFFFFFFFFFFFF), (2, 1)]
        body = load_const_i64(0) + load_const_i64(1) + ADD_I64
        self.assertEqual(self._run(consts, body), 0x8000000000000000)

    def test_load_const_i64_when_i32_constant_then_traps(self):
        with self.assertRaises(Trap) as cm:
            self._run([5], load_const_i64(0))
        self.assertEqual(cm.exception.v_code, "V9004")

    def test_struct_array_index_compiled_by_ironplcc(self):
        # struct_array_index.st: arr[2] := 7; arr[i] := 9 (i = 3); total := 16
        with open(os.path.join(_HERE, "fixtures", "struct_array_index.iplc"), "rb") as f:
            rt = Runtime(f.read())
        rt.step(0)
        img = rt.image_read("proc_out")
        slots = [struct.unpack_from("<q", img, 8 * k)[0] for k in range(5)]
        self.assertEqual(slots, [16, 0, 7, 9, 0])


class LoadRejectionTest(unittest.TestCase):
    def _build(self, scan=RET_VOID, **kwargs):
        return builder.build([_INIT, (1, scan, 0, 0)], **kwargs)

    def test_bad_magic_then_container_error(self):
        data = bytearray(self._build())
        data[0] = 0
        self.assertRaises(ContainerError, Runtime, bytes(data))

    def test_wrong_version_then_container_error(self):
        data = bytearray(self._build())
        data[4] = 3
        self.assertRaises(ContainerError, Runtime, bytes(data))

    def test_float_opcode_then_unsupported(self):
        self.assertRaises(
            UnsupportedError, Runtime, self._build(scan=b"\x22" + RET_VOID)
        )

    def test_i64_opcode_then_unsupported(self):
        # DIV_I64: 64-bit arithmetic beyond the index ops stays rejected.
        self.assertRaises(
            UnsupportedError, Runtime, self._build(scan=b"\x31" + RET_VOID)
        )

    def test_string_opcode_then_unsupported(self):
        self.assertRaises(
            UnsupportedError,
            Runtime,
            self._build(scan=b"\xc4\x00\x00\x00\x00" + RET_VOID),
        )

    def test_lint_counter_then_unsupported(self):
        self.assertRaises(
            UnsupportedError, Runtime, self._build(scan=fb_call(0x0026) + RET_VOID)
        )

    def test_unsupported_builtin_then_rejected(self):
        # SQRT_F32 is a float builtin.
        self.assertRaises(
            UnsupportedError, Runtime, self._build(scan=builtin(0x035E) + RET_VOID)
        )

    def test_two_tasks_then_unsupported(self):
        self.assertRaises(
            UnsupportedError, Runtime, self._build(num_tasks=2)
        )

    def test_real_variable_then_unsupported(self):
        self.assertRaises(
            UnsupportedError,
            Runtime,
            self._build(num_variables=1, debug_vars=[(0, 9, "r")]),
        )

    def test_oversized_program_then_unsupported(self):
        big = RET_VOID * (16 * 1024 + 1)
        self.assertRaises(UnsupportedError, Runtime, self._build(scan=big))

    def test_oversized_stack_then_unsupported(self):
        self.assertRaises(
            UnsupportedError, Runtime, self._build(max_stack_depth=129)
        )


class ProcessImageTest(unittest.TestCase):
    """proc_in/proc_out convention: raw byte access to the aggregates'
    data-region storage; scan is proc_out[0] := proc_in[0] + 1."""

    def test_image_when_proc_arrays_then_sizes_inferred(self):
        rt = Runtime(builder.build_proc_image(elements=4))
        self.assertEqual(rt.image_size("proc_in"), 32)
        self.assertEqual(rt.image_size("proc_out"), 32)

    def test_image_write_when_scan_runs_then_out_updated(self):
        rt = Runtime(builder.build_proc_image())
        rt.image_write("proc_in", b"\x05")
        rt.step(0)
        self.assertEqual(rt.image_read("proc_out", 0, 1), b"\x06")
        self.assertEqual(len(rt.image_read("proc_out")), 32)

    def test_image_write_when_multiple_bytes_then_all_written(self):
        rt = Runtime(builder.build_proc_image())
        rt.image_write("proc_in", b"\xaa\xbb\xcc", 8)
        self.assertEqual(rt.image_read("proc_in", 8, 3), b"\xaa\xbb\xcc")

    def test_image_write_when_out_of_range_then_error(self):
        rt = Runtime(builder.build_proc_image())
        self.assertRaises(IronplcError, rt.image_write, "proc_in", b"\x00", 32)
        self.assertRaises(IronplcError, rt.image_read, "proc_in", 0, 33)

    def test_image_when_absent_then_none_and_access_raises(self):
        with open(_GOLDEN, "rb") as f:
            rt = Runtime(f.read())
        self.assertIsNone(rt.image_size("proc_in"))
        self.assertRaises(IronplcError, rt.image_read, "proc_in")


class SystemUptimeTest(unittest.TestCase):
    """Containers from ironplcc carry hidden uptime variables in slots 0/1;
    the LTIME one must not trip the unsupported-type load rejection."""

    _UPTIME_VARS = [
        (0, 17, "__SYSTEM_UP_TIME"),
        (1, 18, "__SYSTEM_UP_LTIME"),
    ]

    def _runtime(self):
        # count := count + 1; doubled := count * 2 (vars 2 and 3)
        trunc_i16 = b"\x1e"
        mul = b"\x28"
        scan = (
            load_var(2) + load_const(0) + ADD_I32 + trunc_i16 + store_var(2)
            + load_var(2) + load_const(1) + mul + trunc_i16 + store_var(3)
            + RET_VOID
        )
        data = builder.build(
            [_INIT, (1, scan, 0, 0)],
            constants=[1, 2],
            num_variables=4,
            system_uptime=True,
            debug_vars=self._UPTIME_VARS
            + [(2, 2, "count"), (3, 2, "doubled")],
        )
        return Runtime(data)

    def test_load_when_hidden_ltime_uptime_var_then_accepted(self):
        rt = self._runtime()
        rt.step(5_000_000)
        self.assertEqual(rt.peek("__SYSTEM_UP_TIME"), 5000)
        self.assertEqual(rt.peek("count"), 1)
        rt.step(6_000_000)
        self.assertEqual(rt.peek("count"), 2)
        self.assertEqual(rt.peek("doubled"), 4)

    def test_load_when_user_ltime_var_then_still_rejected(self):
        data = builder.build(
            [_INIT, (1, RET_VOID, 0, 0)],
            num_variables=3,
            system_uptime=True,
            debug_vars=self._UPTIME_VARS + [(2, 18, "t")],
        )
        self.assertRaises(UnsupportedError, Runtime, data)


if __name__ == "__main__":
    unittest.main()
