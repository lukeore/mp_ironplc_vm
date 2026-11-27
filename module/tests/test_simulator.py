"""Tests for the command-line simulator."""

import io
import os
import sys
import unittest
from contextlib import redirect_stdout

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.join(_HERE, "..", "..", "simulator"))

import builder  # noqa: E402
import simulator  # noqa: E402
from builder import RET_VOID  # noqa: E402
from ironplc import Runtime  # noqa: E402

_GOLDEN = os.path.join(_HERE, "fixtures", "steel_thread.iplc")


class BoundedRunTest(unittest.TestCase):
    def test_main_when_scans_given_then_prints_state_and_exits_zero(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = simulator.main([_GOLDEN, "--scans", "2"])
        self.assertEqual(code, 0)
        self.assertIn("scans: 2", out.getvalue())
        self.assertIn("x", out.getvalue())
        self.assertIn("= 42", out.getvalue())

    def test_main_when_missing_file_then_exit_2(self):
        self.assertEqual(simulator.main(["no_such_file.iplc", "--scans", "1"]), 2)


class InteractiveTest(unittest.TestCase):
    def _runtime(self, **kwargs):
        return Runtime(
            builder.build([(0, RET_VOID, 0, 0), (1, RET_VOID, 0, 0)], **kwargs)
        )

    def test_interactive_when_q_pressed_then_returns(self):
        rt = self._runtime()
        original = simulator._KeyPoller.poll
        simulator._KeyPoller.poll = lambda self: "q"
        try:
            with redirect_stdout(io.StringIO()):
                simulator._run_interactive(rt, "test.iplc", 1)
        finally:
            simulator._KeyPoller.poll = original
        self.assertGreaterEqual(rt.scan_count, 1)

    def test_edit_input_when_offset_and_hex_then_bytes_set(self):
        rt = Runtime(builder.build_proc_image())

        class FakeKeys(object):
            def suspend(self):
                pass

            def resume(self):
                pass

        simulator.input = lambda prompt="": "1 ABCD"
        try:
            simulator._edit_input(rt, FakeKeys())
        finally:
            del simulator.input
        self.assertEqual(rt.image_read("proc_in", 1, 2), b"\xab\xcd")

    def test_edit_input_when_bad_hex_then_message_not_exception(self):
        rt = Runtime(builder.build_proc_image())

        class FakeKeys(object):
            def suspend(self):
                pass

            def resume(self):
                pass

        simulator.input = lambda prompt="": "0 ZZ"
        try:
            out = io.StringIO()
            with redirect_stdout(out):
                simulator._edit_input(rt, FakeKeys())
        finally:
            del simulator.input
        self.assertIn("hex", out.getvalue())

    def test_edit_input_when_no_image_then_message_not_exception(self):
        rt = self._runtime()

        class FakeKeys(object):
            def suspend(self):
                pass

            def resume(self):
                pass

        simulator.input = lambda prompt="": "0 FF"
        try:
            out = io.StringIO()
            with redirect_stdout(out):
                simulator._edit_input(rt, FakeKeys())
        finally:
            del simulator.input
        self.assertIn("no process image", out.getvalue())

    def test_render_when_proc_image_then_hex_shown(self):
        rt = Runtime(builder.build_proc_image())
        rt.image_write("proc_in", b"\xff")
        text = simulator._render(rt, "test.iplc", 0)
        self.assertIn("proc_in", text)
        self.assertIn("FF", text)
        self.assertIn("proc_out", text)

    def test_frame_when_text_then_overwrites_in_place_without_clear(self):
        frame = simulator._frame("a\nbb")
        self.assertEqual(frame, "\x1b[Ha\x1b[K\nbb\x1b[K\n\x1b[J")
        self.assertNotIn("\x1b[2J", frame)  # no per-frame clear: no flicker


class _FakeKeys(object):
    def suspend(self):
        pass

    def resume(self):
        pass


class ReadWriteVariableTest(unittest.TestCase):
    def _runtime(self):
        return Runtime(
            builder.build(
                [(0, RET_VOID, 0, 0), (1, RET_VOID, 0, 0)],
                num_variables=2,
                debug_vars=[(0, 3, "x"), (1, 0, "flag")],
            )
        )

    def _with_input(self, answers, fn, *args):
        answers = iter(answers)
        simulator.input = lambda prompt="": next(answers)
        try:
            out = io.StringIO()
            with redirect_stdout(out):
                fn(*args)
            return out.getvalue()
        finally:
            del simulator.input

    def test_write_when_number_then_variable_set(self):
        rt = self._runtime()
        self._with_input(["x 42"], simulator._write_variable, rt, _FakeKeys())
        self.assertEqual(rt.peek("x"), 42)

    def test_write_when_true_then_bool_set(self):
        rt = self._runtime()
        self._with_input(["flag TRUE"], simulator._write_variable, rt, _FakeKeys())
        self.assertIs(rt.peek("flag"), True)

    def test_write_when_unknown_name_then_message_not_exception(self):
        rt = self._runtime()
        out = self._with_input(
            ["nope 1"], simulator._write_variable, rt, _FakeKeys()
        )
        self.assertIn("unknown variable", out)

    def test_read_when_name_given_then_prints_value(self):
        rt = self._runtime()
        rt.poke("x", 7)
        out = self._with_input(["x", ""], simulator._read_variable, rt, _FakeKeys())
        self.assertIn("x = 7", out)


if __name__ == "__main__":
    unittest.main()
