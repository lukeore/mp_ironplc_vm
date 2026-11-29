"""Command-line simulator for the IronPLC MicroPython runtime.

Loads a .iplc container, runs it continuously with the host clock, and shows
the process image and variable values. The process image follows the
`proc_in` / `proc_out` convention: a program variable with one of those
names (any ARRAY or STRUCT type) is shown — and written — as raw bytes.
Each array element or structure field occupies one little-endian 8-byte
slot. Press q to quit.

Usage:
    python simulator.py <file.iplc> [--interval-ms N] [--scans N]

Keys:
    q          quit
    i          write proc_in bytes: prompts for "<offset> <hex bytes>"
                (e.g. "0 FF01A0" writes three bytes; scanning pauses)
    r          read a variable: prompts for "<name>" and shows its value
    w          write a variable: prompts for "<name> <value>"
                (value TRUE/FALSE or a number, 0x.. hex accepted)

--scans N runs exactly N scans non-interactively, prints the final state and
exits: useful for scripting and testing.
"""

import argparse
import os
import sys
import time

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "module")
)

from ironplc import IronplcError, Runtime, Trap  # noqa: E402


class _KeyPoller(object):
    """Non-blocking single-key reader for Windows and POSIX terminals."""

    # Whether cursor show/hide escapes may be written (set by the caller
    # once ANSI support is confirmed).
    ansi = False

    def __enter__(self):
        if os.name == "nt" or not sys.stdin.isatty():
            # No terminal mode to set: Windows reads keys through msvcrt, and
            # piped or redirected stdin (e.g. CI) has no termios settings.
            self._mode = None
        else:
            import termios
            import tty

            self._fd = sys.stdin.fileno()
            self._mode = termios.tcgetattr(self._fd)
            tty.setcbreak(self._fd)
        return self

    def __exit__(self, *exc):
        if self._mode is not None:
            import termios

            termios.tcsetattr(self._fd, termios.TCSADRAIN, self._mode)
            self._mode = None
        return False

    def poll(self):
        """Returns one pressed key, or None when none is pending."""
        if os.name == "nt":
            import msvcrt

            if msvcrt.kbhit():
                return msvcrt.getwch()
            return None
        import select

        ready, _, _ = select.select([sys.stdin], [], [], 0)
        if ready:
            return sys.stdin.read(1)
        return None

    def suspend(self):
        """Restores normal terminal mode for a blocking input() prompt."""
        self.__exit__()
        if self.ansi:
            sys.stdout.write("\x1b[?25h")  # show cursor while the user types
            sys.stdout.flush()

    def resume(self):
        if self.ansi:
            sys.stdout.write("\x1b[?25l")
            sys.stdout.flush()
        self.__enter__()


def _hex_dump(buf):
    # 16 bytes per row so lines fit a standard console without wrapping
    # (wrapped lines break in-place redrawing).
    if not buf:
        return ["(none)"]
    return [
        " ".join("%02X" % b for b in buf[i : i + 16]) for i in range(0, len(buf), 16)
    ]


def _image_line(rt, name):
    size = rt.image_size(name)
    if size is None:
        return "%-9s (not declared)" % name
    rows = _hex_dump(rt.image_read(name))
    pad = "\n" + " " * 22
    return "%-9s (%2d bytes): %s" % (name, size, pad.join(rows))


def _render(rt, path, uptime_us):
    lines = []
    lines.append(
        "IronPLC simulator - %s   scans: %d   uptime: %.1f s"
        % (os.path.basename(path), rt.scan_count, uptime_us / 1e6)
    )
    lines.append("")
    lines.append(_image_line(rt, "proc_in"))
    lines.append(_image_line(rt, "proc_out"))
    lines.append("")
    names = rt.names()
    if names:
        lines.append("Variables:")
        for name in names:
            try:
                lines.append("  %-24s = %s" % (name, rt.peek(name)))
            except IronplcError:
                lines.append("  %-24s = (unreadable)" % name)
    else:
        lines.append("Variables: (no debug names in container)")
    lines.append("")
    lines.append(
        "[i] write proc_in hex   [r] read variable   [w] write variable   [q] quit"
    )
    return "\n".join(lines)


def _parse_int(text):
    text = text.strip()
    return int(text, 16) if text.lower().startswith("0x") else int(text)


def _edit_input(rt, keys):
    keys.suspend()
    try:
        raw = input("\nwrite proc_in <offset> <hex bytes>: ")
        parts = raw.split()
        if len(parts) != 2:
            print("expected an offset and hex bytes, e.g.: 0 FF01A0")
            return
        offset = _parse_int(parts[0])
        try:
            data = bytes.fromhex(parts[1])
        except ValueError:
            print("not a hex byte string")
            return
        rt.image_write("proc_in", data, offset)
    except ValueError:
        print("not a number")
    except IronplcError as exc:
        print(str(exc))
    finally:
        keys.resume()


def _read_variable(rt, keys):
    keys.suspend()
    try:
        name = input("\nread variable <name>: ").strip()
        try:
            print("%s = %s" % (name, rt.peek(name)))
        except IronplcError as exc:
            print(str(exc))
        input("(Enter to continue)")
    finally:
        keys.resume()


def _write_variable(rt, keys):
    keys.suspend()
    try:
        raw = input("\nwrite variable <name> <value>: ")
        parts = raw.split()
        if len(parts) != 2:
            print("expected a name and a value, e.g.: start_button TRUE")
            return
        name, text = parts
        lowered = text.lower()
        if lowered in ("true", "false"):
            value = lowered == "true"
        else:
            value = _parse_int(text)
        rt.poke(name, value)
    except ValueError:
        print("not a number")
    except IronplcError as exc:
        print(str(exc))
    finally:
        keys.resume()


def _run_bounded(rt, path, scans, interval_ms):
    uptime_us = 0
    for _ in range(scans):
        rt.step(uptime_us)
        uptime_us += interval_ms * 1000
    print(_render(rt, path, uptime_us))


def _enable_vt():
    """Tries to enable ANSI escape processing; returns True when ANSI
    output can actually be used.

    On the classic Windows console the escape codes print literally unless
    VT processing is enabled, so the result is verified by re-reading the
    console mode rather than assumed. When this returns False the caller
    falls back to Windows console API drawing.
    """
    if os.name != "nt":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        # 0x0004 = ENABLE_VIRTUAL_TERMINAL_PROCESSING
        kernel32.SetConsoleMode(handle, mode.value | 0x0004)
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        return bool(mode.value & 0x0004)
    except Exception:
        return False


class _WinConsole(object):
    """In-place redraw via the Windows console API, for consoles where ANSI
    escapes are unavailable. Homes the cursor with SetConsoleCursorPosition
    and pads every line to the console width so each frame fully overwrites
    the previous one."""

    def __init__(self):
        import ctypes

        self._ctypes = ctypes
        self._k32 = ctypes.windll.kernel32
        self._h = self._k32.GetStdHandle(-11)
        self._prev_rows = 0

    def draw(self, text):
        """Draws the frame in place; returns False when there is no console
        (e.g. redirected output) so the caller can fall back to printing."""
        ctypes = self._ctypes
        # CONSOLE_SCREEN_BUFFER_INFO as 11 SHORTs: dwSize.X/Y, cursor X/Y,
        # attributes, srWindow Left/Top/Right/Bottom, max size X/Y.
        info = (ctypes.c_short * 11)()
        if not self._k32.GetConsoleScreenBufferInfo(self._h, info):
            return False
        width = max(int(info[0]), 20)
        top = max(int(info[6]), 0)
        # COORD {X=0, Y=top} passed by value: low word X, high word Y.
        if not self._k32.SetConsoleCursorPosition(
            self._h, ctypes.c_ulong((top << 16) & 0xFFFF0000)
        ):
            return False
        lines = [line[: width - 1].ljust(width - 1) for line in text.split("\n")]
        rows = len(lines)
        # Blank any extra rows a taller previous frame left behind.
        lines += [" " * (width - 1)] * max(self._prev_rows - rows, 0)
        self._prev_rows = rows
        # No trailing newline: a frame as tall as the window must not scroll.
        sys.stdout.write("\n".join(lines))
        sys.stdout.flush()
        return True


def _frame(text):
    """Wraps rendered text so it overwrites the previous frame in place.

    Homes the cursor, erases to end-of-line after every line (so shorter
    lines fully replace longer ones), and erases everything below the frame
    — no clear-screen per frame, so the terminal neither scrolls nor
    flickers.
    """
    lines = text.split("\n")
    return "\x1b[H" + "".join(line + "\x1b[K\n" for line in lines) + "\x1b[J"


def _run_interactive(rt, path, interval_ms):
    interval_s = interval_ms / 1000.0
    t0 = time.monotonic()
    next_scan = 0.0
    ansi = _enable_vt()
    win = None
    if not ansi:
        try:
            win = _WinConsole()
        except Exception:
            win = None
    if ansi:
        # Clear once, then hide the cursor while frames overdraw in place.
        sys.stdout.write("\x1b[2J\x1b[H\x1b[?25l")
    try:
        with _KeyPoller() as keys:
            keys.ansi = ansi
            while True:
                now = time.monotonic() - t0
                if now >= next_scan:
                    rt.step(int(now * 1e6))
                    next_scan += interval_s
                text = _render(rt, path, int(now * 1e6))
                if ansi:
                    sys.stdout.write(_frame(text))
                    sys.stdout.flush()
                elif win is None or not win.draw(text):
                    sys.stdout.write(text + "\n")
                    sys.stdout.flush()
                key = keys.poll()
                if key in ("q", "Q"):
                    return
                if key in ("i", "I"):
                    _edit_input(rt, keys)
                if key in ("r", "R"):
                    _read_variable(rt, keys)
                if key in ("w", "W"):
                    _write_variable(rt, keys)
                remaining = next_scan - (time.monotonic() - t0)
                if remaining > 0:
                    time.sleep(min(remaining, interval_s))
    finally:
        if ansi:
            sys.stdout.write("\x1b[?25h")
        sys.stdout.write("\n")
        sys.stdout.flush()


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Run an IronPLC bytecode container with live process-image "
        "and variable display."
    )
    parser.add_argument("file", help="path to the bytecode container (.iplc)")
    parser.add_argument(
        "--interval-ms",
        type=int,
        default=100,
        help="scan interval in milliseconds (default 100)",
    )
    parser.add_argument(
        "--scans",
        type=int,
        default=None,
        help="run exactly N scans non-interactively, print state and exit",
    )
    args = parser.parse_args(argv)

    try:
        with open(args.file, "rb") as f:
            program = f.read()
    except OSError as exc:
        print("V6001 - unable to open %s: %s" % (args.file, exc), file=sys.stderr)
        return 2

    try:
        rt = Runtime(program)
        if args.scans is not None:
            _run_bounded(rt, args.file, args.scans, args.interval_ms)
        else:
            _run_interactive(rt, args.file, args.interval_ms)
    except Trap as trap:
        print("Error: %s" % trap, file=sys.stderr)
        return 1
    except IronplcError as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
