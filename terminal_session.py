"""A local, persistent PowerShell command session with bounded output."""
import base64
import codecs
import json
import os
from pathlib import Path
import subprocess
import threading
import uuid

import psutil


class TerminalSession:
    MAX_OUTPUT = 200_000

    def __init__(self):
        self.lock = threading.RLock()
        self.process = None
        self.session = ""
        self.output = ""
        self.offset = 0
        self.cwd = ""
        self.busy = False
        self.closing = False

    def _append(self, text):
        text = text.replace("\r", "")
        self.offset += len(text)
        self.output = (self.output + text)[-self.MAX_OUTPUT:]

    def snapshot(self, cursor=0, session=""):
        with self.lock:
            start = self.offset - len(self.output)
            reset = session != self.session or cursor < start or cursor > self.offset
            cursor = start if reset else max(start, cursor)
            return {
                "session": self.session,
                "running": self.process is not None and self.process.poll() is None,
                "busy": self.busy,
                "closing": self.closing,
                "cwd": self.cwd,
                "pid": self.process.pid if self.process and self.process.poll() is None else None,
                "text": self.output[cursor - start:],
                "cursor": self.offset,
                "reset": reset,
            }

    def start(self, cwd, python=None):
        with self.lock:
            if self.closing:
                raise ValueError("终端正在关闭，请稍候。")
            if self.process and self.process.poll() is None:
                return self.snapshot()
            executable = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
            if not executable.is_file():
                raise ValueError("未找到 Windows PowerShell。")
            session = uuid.uuid4().hex
            marker = "__COMFY_TERMINAL_" + session + "__"
            # Read JSON lines ourselves: multiline commands stay one request and
            # dot-sourcing preserves variables and the working directory.
            script = r'''
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
$ProgressPreference = 'SilentlyContinue'
function global:__ComfyLauncherReady_SESSION {
    $info = @{cwd = (Get-Location).Path} | ConvertTo-Json -Compress
    [Console]::Write([char]30 + 'MARKER' + $info + [char]31)
}
__ComfyLauncherReady_SESSION
while ($null -ne ($__comfyLine_SESSION = [Console]::ReadLine())) {
    try {
        $__comfyReq_SESSION = ConvertFrom-Json -InputObject $__comfyLine_SESSION -ErrorAction Stop
        . ([ScriptBlock]::Create([string]$__comfyReq_SESSION.command)) | Out-Default
    } catch {
        $_ | Out-String | ForEach-Object { [Console]::WriteLine($_) }
    }
    $ErrorActionPreference = 'Continue'
    __ComfyLauncherReady_SESSION
}
'''.replace("MARKER", marker).replace("SESSION", session[:12])
            command = [
                str(executable), "-NoLogo", "-NoProfile", "-NonInteractive", "-OutputFormat", "Text",
                "-EncodedCommand", base64.b64encode(script.encode("utf-16-le")).decode("ascii"),
            ]
            env = os.environ.copy()
            env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
            if python:
                env["PATH"] = str(Path(python).resolve().parent) + os.pathsep + env.get("PATH", "")
            process = subprocess.Popen(
                command, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self.session, self.process = session, process
            self.cwd, self.busy, self.offset = str(cwd), True, 0
            self.output = "Windows PowerShell\n命令会话已开启。输入命令后按 Enter 执行。\n"
            self.offset = len(self.output)
            threading.Thread(target=self._read, args=(process, session, marker), daemon=True).start()
            return self.snapshot()

    def _read(self, process, session, marker):
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        pending, prefix = "", "\x1e" + marker
        try:
            for raw in iter(lambda: os.read(process.stdout.fileno(), 4096), b""):
                pending += decoder.decode(raw)
                with self.lock:
                    if session != self.session:
                        return
                    while pending:
                        start = pending.find(prefix)
                        if start < 0:
                            keep = min(len(pending), len(prefix) - 1)
                            self._append(pending[:-keep] if keep else pending)
                            pending = pending[-keep:] if keep else ""
                            break
                        self._append(pending[:start])
                        pending = pending[start:]
                        end = pending.find("\x1f", len(prefix))
                        if end < 0:
                            break
                        try:
                            self.cwd = json.loads(pending[len(prefix):end])["cwd"]
                            self.busy = False
                        except (ValueError, KeyError):
                            self._append(pending[:end + 1])
                        pending = pending[end + 1:]
        finally:
            process.wait()
            process.stdout.close()
            if process.stdin:
                process.stdin.close()
            with self.lock:
                if session == self.session:
                    self._append(pending + decoder.decode(b"", final=True))
                    self.busy = False
                    self._append(f"\n[终端会话已结束 · 返回码 {process.returncode}]\n")

    def execute(self, command, session):
        if not isinstance(command, str) or not command.strip() or len(command) > 16000 or "\x00" in command:
            raise ValueError("请输入有效命令（最多 16000 字符）。")
        with self.lock:
            if session != self.session or not self.process or self.process.poll() is not None or self.closing:
                raise ValueError("终端会话已关闭，请重新开启。")
            if self.busy:
                raise ValueError("请等待当前命令执行完成，或中断当前命令 / 关闭终端。")
            self.busy = True
            self._append(f"PS {self.cwd}> {command}\n")
            try:
                payload = json.dumps({"command": command}, ensure_ascii=False) + "\n"
                self.process.stdin.write(payload.encode("utf-8"))
                self.process.stdin.flush()
            except (OSError, ValueError):
                self.busy = False
                raise ValueError("终端输入连接已关闭，请重新开启。") from None
            return {"accepted": True, "session": self.session}

    def interrupt(self, session):
        """Terminate running child processes of the current command while keeping the PowerShell session alive."""
        with self.lock:
            if session != self.session or not self.process or self.process.poll() is not None or self.closing:
                raise ValueError("终端会话已关闭。")
            if not self.busy:
                return {"interrupted": 0, "session": self.session}
            pid = self.process.pid
        terminated = 0
        try:
            parent = psutil.Process(pid)
            descendants = parent.children(recursive=True)
            for child in reversed(descendants):
                try:
                    child.terminate()
                    terminated += 1
                except psutil.NoSuchProcess:
                    pass
            if descendants:
                _, alive = psutil.wait_procs(descendants, timeout=2)
                for child in alive:
                    try:
                        child.kill()
                    except psutil.NoSuchProcess:
                        pass
        except psutil.NoSuchProcess:
            pass
        if terminated == 0:
            raise ValueError("当前是 PowerShell 内置命令，无法单独中断子进程；请点击「关闭终端」结束当前会话。")
        with self.lock:
            if session == self.session:
                self._append(f"\n[已中断 {terminated} 个子进程]\n")
        return {"interrupted": terminated, "session": self.session}

    def stop(self, session):
        with self.lock:
            if session != self.session:
                raise ValueError("终端会话已更新，请刷新后重试。")
            process = self.process
            if not process or process.poll() is not None:
                return self.snapshot()
            self.closing = True
        try:
            # This process tree belongs exclusively to the command session.
            # The launcher's ComfyUI service is a separate process tree.
            try:
                parent = psutil.Process(process.pid)
                descendants = parent.children(recursive=True)
                for child in reversed(descendants):
                    try:
                        child.terminate()
                    except psutil.NoSuchProcess:
                        pass
                try:
                    parent.terminate()
                except psutil.NoSuchProcess:
                    pass
                _, alive = psutil.wait_procs([parent, *descendants], timeout=3)
                for child in alive:
                    try:
                        child.kill()
                    except psutil.NoSuchProcess:
                        pass
            except psutil.NoSuchProcess:
                pass
            process.wait(timeout=5)
        finally:
            with self.lock:
                self.closing = False
        return self.snapshot()
