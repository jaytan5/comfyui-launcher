import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from terminal_session import TerminalSession


class OutputTests(unittest.TestCase):
    def test_cursor_recovers_after_truncation_and_session_change(self):
        terminal = TerminalSession()
        terminal.MAX_OUTPUT = 8
        terminal.session = "first"
        terminal._append("012345")
        first = terminal.snapshot()
        terminal._append("6789")
        delta = terminal.snapshot(first["cursor"], first["session"])
        self.assertEqual(delta["text"], "6789")
        self.assertFalse(delta["reset"])
        self.assertEqual(terminal.snapshot(0, "first")["text"], "23456789")
        self.assertTrue(terminal.snapshot(0, "first")["reset"])
        self.assertTrue(terminal.snapshot(10, "old")["reset"])


@unittest.skipUnless(os.name == "nt", "Requires Windows PowerShell")
class PowerShellTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        (self.root / "nested").mkdir()
        self.terminal = TerminalSession()
        self.terminal.start(self.root, sys.executable)
        self.wait_ready()

    def tearDown(self):
        self.terminal.stop(self.terminal.session)
        self.folder.cleanup()

    def wait_ready(self):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            state = self.terminal.snapshot()
            if not state["running"]:
                self.fail(state["text"])
            if not state["busy"]:
                return state
            time.sleep(.05)
        self.fail("PowerShell did not become ready: " + self.terminal.snapshot()["text"])

    def test_chinese_multiline_variables_and_directory_survive_commands(self):
        self.terminal.execute("$demo = 42\nWrite-Output '中文实时输出'\nSet-Location nested", self.terminal.session)
        first = self.wait_ready()
        self.assertIn("中文实时输出", first["text"])
        self.assertEqual(Path(first["cwd"]), self.root / "nested")
        self.terminal.execute("Write-Output ($demo + 1)", self.terminal.session)
        state = self.wait_ready()
        self.assertIn("\n43\n", state["text"])
        self.assertNotIn("CLIXML", state["text"])
        self.assertNotIn("__COMFY_TERMINAL_", state["text"])
        self.terminal.execute("(Get-Command python).Source", self.terminal.session)
        self.assertIn(str(Path(sys.executable)), self.wait_ready()["text"])

    def test_busy_and_stale_inputs_rejected_close_ends_command(self):
        self.terminal.execute("Start-Sleep -Seconds 60", self.terminal.session)
        with self.assertRaisesRegex(ValueError, "当前命令"):
            self.terminal.execute("Get-Location", self.terminal.session)
        with self.assertRaisesRegex(ValueError, "已关闭"):
            self.terminal.execute("Get-Location", "stale-session")
        closed = self.terminal.stop(self.terminal.session)
        self.assertFalse(closed["running"])
        self.terminal.start(self.root)
        self.assertTrue(self.wait_ready()["running"])

    def test_errors_are_visible_and_session_can_continue(self):
        self.terminal.execute("throw '可见的错误信息'", self.terminal.session)
        self.assertIn("可见的错误信息", self.wait_ready()["text"])
        self.terminal.execute("Write-Output 'recovered'", self.terminal.session)
        self.assertIn("recovered", self.wait_ready()["text"])

    def test_interrupt_stops_child_command_and_preserves_session_state(self):
        self.terminal.execute("$keepVar = 'alive-after-interrupt'", self.terminal.session)
        self.wait_ready()
        self.terminal.execute(f'& "{sys.executable}" -c "import time; time.sleep(30)"', self.terminal.session)
        deadline = time.monotonic() + 5
        interrupted = None
        while time.monotonic() < deadline:
            try:
                interrupted = self.terminal.interrupt(self.terminal.session)
                break
            except ValueError:
                time.sleep(0.1)
        self.assertIsNotNone(interrupted)
        self.assertGreaterEqual(interrupted["interrupted"], 1)
        self.wait_ready()
        self.terminal.execute("Write-Output $keepVar", self.terminal.session)
        self.assertIn("alive-after-interrupt", self.wait_ready()["text"])


if __name__ == "__main__":
    unittest.main()
