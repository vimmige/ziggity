"""Run after zig build: python3 tests/terminal_recovery.py."""
import fcntl
import os
from pathlib import Path
import pty
import resource
import select
import signal
import struct
import subprocess
import termios
import time

root = Path(__file__).resolve().parents[1]
master, slave = pty.openpty()
fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 30, 120, 0, 0))
original = termios.tcgetattr(slave)


def setup():
    os.setsid()
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


process = subprocess.Popen([root / 'zig-out/bin/ziggity'], cwd=root,
                           stdin=slave, stdout=slave, stderr=slave,
                           preexec_fn=setup)
output = bytearray()
try:
    deadline = time.monotonic() + 10
    while b'\x1b[?1004h' not in output and time.monotonic() < deadline:
        if select.select([master], [], [], 0.1)[0]:
            output.extend(os.read(master, 65536))
    assert b'\x1b[?1004h' in output, 'TUI did not start'
    os.write(master, b'\x1b[?62;c')
    time.sleep(0.2)
    process.send_signal(signal.SIGSEGV)
    deadline = time.monotonic() + 10
    while process.poll() is None and time.monotonic() < deadline:
        if select.select([master], [], [], 0.1)[0]:
            output.extend(os.read(master, 65536))
    assert process.poll() is not None, 'crash handler hung'
    while select.select([master], [], [], 0)[0]:
        output.extend(os.read(master, 65536))
    assert process.returncode != 0, 'forced crash unexpectedly succeeded'
    assert termios.tcgetattr(slave) == original, 'crash left terminal in raw mode'
    assert b'\x1b[?1002;1003;1004;1006;1016l' in output, 'crash left mouse reporting enabled'
    assert b'\x1b[?1049l' in output, 'crash left alternate screen enabled'
    print('Crash restores terminal settings and disables mouse reporting')
finally:
    if process.poll() is None:
        process.kill()
    process.wait()
    os.close(master)
    os.close(slave)
