"""Run after `zig build`: python3 -B docs/bench/test_quit.py."""
import fcntl
import os
from pathlib import Path
import pty
import select
import signal
import shlex
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest

from bench import REPO_ROOT, base_env, find


class QuitTest(unittest.TestCase):
    def test_quit_during_running_task(self):
        cases = (("fetch", b"f"), ("stubborn_fetch", b"f"), ("add", b"a"), ("real_add", b"a"), ("startup", b""),
                 ("scopes", b"R"), ("status", b""),
                 ("title", b"c\x07"), ("description", b"c\t\x07"),
                 ("both", b"c\x07\t\x07"), ("ai_diff", b"c\x07"),
                 ("pr", b"4\x07\r"), ("pr_log", b"4\x07\r"))
        for operation, key in cases:
            with self.subTest(operation=operation), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                repo = root / "repo"
                subprocess.run([find("git"), "init", "-q", str(repo)], check=True)
                subprocess.run([find("git"), "-C", str(repo), "-c", "user.name=Test",
                                "-c", "user.email=test@example.com", "commit", "-qm",
                                "initial", "--allow-empty"], check=True)
                (repo / "pending.txt").write_text("pending\n")
                if operation in ("title", "description", "both", "ai_diff"):
                    subprocess.run([find("git"), "-C", str(repo), "add", "pending.txt"], check=True)
                shim = root / "git"
                marker = root / "started"
                armed = root / "armed"
                if operation == "real_add":
                    (repo / ".gitattributes").write_text("pending.txt filter=slow\n")
                    subprocess.run([find("git"), "-C", str(repo), "config", "filter.slow.clean",
                                    f"echo $PPID > {shlex.quote(str(marker))}; sleep 60; cat"], check=True)
                shim.write_text(
                    "#!/usr/bin/env python3\n"
                    "import os, signal, sys, time\n"
                    f"if {({'startup': 'log', 'stubborn_fetch': 'fetch', 'status': 'unused'}.get(operation, operation))!r} in sys.argv[1:]"
                    f" or ({operation == 'startup'!r} and 'status' in sys.argv)"
                    f" or ({operation == 'ai_diff'!r} and sys.argv[-1] == '--no-ext-diff' and '--cached' in sys.argv)"
                    f" or ({operation == 'scopes'!r} and os.path.exists({str(armed)!r}) and any(a in sys.argv for a in ('status', 'branch')))"
                    f" or ({operation == 'status'!r} and os.path.exists({str(armed)!r}) and ('status' in sys.argv or any('%(upstream:' in a for a in sys.argv)))"
                    f" or ({operation == 'pr_log'!r} and '--format=- %s%n%b' in sys.argv):\n"
                    f"    if {operation == 'stubborn_fetch'!r}: signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                    f"    print(os.getpid(), file=open({str(marker)!r}, 'a'))\n"
                    "    time.sleep(60)\n"
                    f"os.execv({find('git')!r}, ['git'] + sys.argv[1:])\n"
                )
                shim.chmod(0o755)
                ai = root / "ai.py"
                ai.write_text("import os, signal, time\n"
                              "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                              f"print(os.getpid(), file=open({str(marker)!r}, 'a'))\n"
                              "time.sleep(60)\n")
                config = root / "config.ini"
                config.write_text(f"ai_command = {shlex.quote(sys.executable)} {shlex.quote(str(ai))}\n"
                                  "refresh_interval_secs = 1\nfetch_interval_secs = 0\n"
                                  "external_change_interval_secs = 0\n")
                env = base_env()
                env.update(PATH=tmp + os.pathsep + env["PATH"], XDG_CONFIG_HOME=tmp,
                           ZIGGITY_CONFIG=str(config))
                master, slave = pty.openpty()
                fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))

                def setup():
                    os.setsid()
                    fcntl.ioctl(0, termios.TIOCSCTTY, 0)

                proc = subprocess.Popen(
                    [str(Path(REPO_ROOT) / "zig-out/bin/ziggity")], cwd=repo,
                    stdin=slave, stdout=slave, stderr=slave, env=env, preexec_fn=setup,
                )
                os.close(slave)
                output = bytearray()

                def pump_until(condition, seconds):
                    deadline = time.monotonic() + seconds
                    while not condition() and time.monotonic() < deadline:
                        if select.select([master], [], [], 0.02)[0]:
                            try:
                                data = os.read(master, 65536)
                            except OSError:
                                time.sleep(0.02)
                                continue
                            output.extend(data)
                            if b"\x1b[c" in data:
                                os.write(master, b"\x1b[?62;c")
                    self.assertTrue(condition(), f"{operation}: condition timed out")

                try:
                    if operation != "startup":
                        pump_until(lambda: b"pending.txt" in output, 10)
                        armed.touch()
                        os.write(master, key)
                    pump_until(lambda: marker.exists() and len(marker.read_text().splitlines()) >=
                               (2 if operation in ("startup", "both") else 1), 5)
                    if operation in ("title", "description", "both", "ai_diff", "pr", "pr_log"):
                        os.write(master, b"\x1b")
                        escaped = time.monotonic() + 0.1
                        pump_until(lambda: time.monotonic() >= escaped, 0.5)
                    os.write(master, b"q")
                    pump_until(lambda: proc.poll() is not None, 2)
                    self.assertEqual(proc.returncode, 0)
                    self.assertFalse((repo / ".git/index.lock").exists())
                    for pid in marker.read_text().splitlines():
                        with self.assertRaises(ProcessLookupError):
                            os.kill(int(pid), 0)
                finally:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait()
                    os.close(master)


if __name__ == "__main__":
    unittest.main()
