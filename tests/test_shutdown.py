import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import urllib.error
import urllib.request

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop_host import CloseController, LauncherClient, enable_image_context_menus, launcher_address, reload_desktop
from output_gallery import Gallery
from terminal_session import TerminalSession

spec = importlib.util.spec_from_file_location("shutdown_launcher_test", Path(__file__).resolve().parents[1] / "launcher.py")
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class NativeCloseTests(unittest.TestCase):
    def test_image_context_menus_are_enabled_on_an_initialized_engine(self):
        settings = SimpleNamespace(AreDefaultContextMenusEnabled=False, AreDevToolsEnabled=False)
        control = SimpleNamespace(CoreWebView2=SimpleNamespace(Settings=settings),
                                  CoreWebView2InitializationCompleted=EventHook())
        ready = Mock()
        enable_image_context_menus(SimpleNamespace(webview=control), ready)
        self.assertTrue(settings.AreDefaultContextMenusEnabled)
        self.assertFalse(settings.AreDevToolsEnabled)
        ready.assert_called_once()

    def test_delayed_engine_initialization_overrides_vendor_context_menu_default(self):
        event = EventHook()
        settings = SimpleNamespace(AreDefaultContextMenusEnabled=True, AreDevToolsEnabled=False)
        control = SimpleNamespace(CoreWebView2=None, CoreWebView2InitializationCompleted=event)
        event.callbacks.append(lambda *_: setattr(settings, "AreDefaultContextMenusEnabled", False))
        ready = Mock()
        enable_image_context_menus(SimpleNamespace(webview=control), ready)
        ready.assert_not_called()
        control.CoreWebView2 = SimpleNamespace(Settings=settings)
        for callback in event.callbacks:
            callback(control, SimpleNamespace(IsSuccess=True))
        self.assertTrue(settings.AreDefaultContextMenusEnabled)
        self.assertFalse(settings.AreDevToolsEnabled)
        ready.assert_called_once()

    def test_desktop_reload_only_notifies_window_without_shutting_down_backend(self):
        import desktop_host
        with tempfile.TemporaryDirectory() as temporary:
            data = Path(temporary)
            state = {"phase": "running", "instance": "test-instance"}
            (data / "desktop-host.json").write_text(json.dumps({"pid": 1234, "created": 100,
                                                                 "origin": "http://127.0.0.1:8190"}))
            process = Mock()
            process.create_time.return_value = 100
            process.cmdline.return_value = [sys.executable, str(Path(desktop_host.__file__).resolve())]
            process.is_running.return_value = False
            client = Mock(instance="test-instance")
            client.opener.open.return_value = io.BytesIO(json.dumps(state).encode())
            with patch.object(desktop_host.psutil, "Process", return_value=process), patch.object(desktop_host, "LauncherClient", return_value=client):
                reload_desktop("http://127.0.0.1:8190", data)
            client.shutdown.assert_not_called()
            process.terminate.assert_not_called()
            self.assertEqual(json.loads((data / "exit-state.json").read_text()), state)

    def test_cancel_keeps_window_and_all_services_running(self):
        shutdown, error = Mock(), Mock()
        controller = CloseController(Mock(return_value=False), shutdown, error)
        self.assertFalse(controller.on_closing())
        shutdown.assert_not_called()
        error.assert_not_called()
        self.assertFalse(controller.allowed.is_set())

    def test_confirmation_stops_services_before_allowing_window_close(self):
        confirm, shutdown = Mock(return_value=True), Mock()
        controller = CloseController(confirm, shutdown, Mock())
        self.assertTrue(controller.on_closing())
        self.assertTrue(controller.allowed.is_set())
        self.assertTrue(controller.on_closing())
        confirm.assert_called_once()
        shutdown.assert_called_once()

    def test_cleanup_failure_keeps_the_window_available_for_retry(self):
        shutdown, error = Mock(side_effect=ValueError("busy")), Mock()
        controller = CloseController(Mock(return_value=True), shutdown, error)
        with self.assertLogs(level="ERROR"):
            self.assertFalse(controller.on_closing())
        self.assertFalse(controller.allowed.is_set())
        error.assert_called_once()
        shutdown.side_effect = None
        self.assertTrue(controller.on_closing())

    def test_close_controller_notifies_status_and_client_handles_non_json_http_error(self):
        statuses = []
        controller = CloseController(Mock(return_value=True), Mock(side_effect=ValueError("fail")), Mock(), statuses.append)
        with self.assertLogs(level="ERROR"):
            self.assertFalse(controller.on_closing())
        self.assertEqual(statuses, [True, False])

        client = LauncherClient("http://127.0.0.1:8190")
        client.bootstrap = Mock(return_value={"token": "t", "instance": "i"})
        http_err = urllib.error.HTTPError("http://127.0.0.1:8190/api/shutdown", 502, "Bad Gateway", {}, io.BytesIO(b"<html>502</html>"))
        client.opener = Mock()
        client.opener.open.side_effect = http_err
        with self.assertRaisesRegex(ValueError, "HTTP 502"):
            client.shutdown()

    def test_address_must_be_the_local_launcher(self):
        self.assertEqual(launcher_address("http://127.0.0.1:8190/#terminal"), ("http://127.0.0.1:8190", "terminal"))
        for url in ("https://example.org/", "file:///C:/Windows", "http://192.168.1.10:8190/",
                    "http://127.0.0.1:8190/api/shutdown", "http://127.0.0.1:8190/#unknown"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                launcher_address(url)


class EventHook:
    def __init__(self):
        self.callbacks = []

    def __iadd__(self, callback):
        self.callbacks.append(callback)
        return self


class ShutdownTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.original = {name: getattr(launcher, name) for name in ("DATA", "TERMINAL", "OUTPUT_GALLERY", "OWNED", "SERVICE", "PORT", "URL")}
        launcher.DATA = self.root
        launcher.TERMINAL = Mock(session="session")
        launcher.OUTPUT_GALLERY = Mock()
        launcher.OWNED = None
        launcher.SERVICE = {"online": False}
        launcher.JOBS.clear()
        launcher.EXIT_STATE["phase"] = "running"
        launcher.STOP_EVENT.clear()

    def tearDown(self):
        for name, value in self.original.items():
            setattr(launcher, name, value)
        launcher.JOBS.clear()
        launcher.EXIT_STATE["phase"] = "running"
        launcher.STOP_EVENT.clear()
        self.temp.cleanup()

    def test_explicit_confirmation_is_required(self):
        with patch.object(launcher, "owned_process") as owned:
            for body in ({}, {"confirmed": False}, {"confirmed": "true"}):
                with self.assertRaisesRegex(ValueError, "先确认"):
                    launcher.shutdown_launcher(body)
            owned.assert_not_called()
        launcher.TERMINAL.stop.assert_not_called()
        launcher.OUTPUT_GALLERY.close.assert_not_called()

    def test_unrecognized_live_comfy_process_is_never_terminated(self):
        with patch.object(launcher, "owned_process", return_value=None), patch.object(launcher, "configured_comfy_process", return_value=None), patch.object(launcher, "get_local", return_value={"system": {}}), patch.object(launcher, "terminate_comfy") as terminate:
            with self.assertRaisesRegex(ValueError, "无法安全识别"):
                launcher.shutdown_launcher({"confirmed": True})
            terminate.assert_not_called()
        launcher.TERMINAL.stop.assert_not_called()
        self.assertEqual(launcher.EXIT_STATE["phase"], "running")

    def test_stopping_comfy_and_readonly_jobs_do_not_block_exit(self):
        launcher.JOBS["scan"] = {"title": "扫描模型目录", "status": "running"}
        launcher.JOBS["stop"] = {"title": "停止 ComfyUI", "status": "running"}

        def finish_stop():
            launcher.time.sleep(0.05)
            launcher.JOBS["stop"]["status"] = "success"

        t = threading.Thread(target=finish_stop)
        t.start()
        try:
            with patch.object(launcher, "owned_process", return_value=None), patch.object(launcher, "configured_comfy_process", return_value=None), patch.object(launcher, "get_local", side_effect=OSError("offline")):
                result = launcher.shutdown_launcher({"confirmed": True})
            self.assertEqual(result["phase"], "closed")
        finally:
            t.join(timeout=2)

    def test_package_or_file_mutations_must_finish_before_exit(self):
        launcher.JOBS["repair"] = {"title": "修复运行环境", "status": "running"}
        with self.assertRaisesRegex(ValueError, "完成后再关闭"):
            launcher.shutdown_launcher({"confirmed": True})
        launcher.TERMINAL.stop.assert_not_called()
        self.assertEqual(launcher.EXIT_STATE["phase"], "running")

    def test_stopping_comfy_and_readonly_jobs_do_not_block_exit(self):
        launcher.JOBS["scan"] = {"title": "扫描模型目录", "status": "running"}
        launcher.JOBS["stop"] = {"title": "停止 ComfyUI", "status": "running"}

        def finish_stop():
            launcher.time.sleep(0.05)
            launcher.JOBS["stop"]["status"] = "success"

        t = threading.Thread(target=finish_stop)
        t.start()
        try:
            with patch.object(launcher, "owned_process", return_value=None), patch.object(launcher, "configured_comfy_process", return_value=None), patch.object(launcher, "get_local", side_effect=OSError("offline")):
                result = launcher.shutdown_launcher({"confirmed": True})
            self.assertEqual(result["phase"], "closed")
        finally:
            t.join(timeout=2)

    def test_confirmed_exit_can_cancel_startup_and_is_idempotent(self):
        launcher.JOBS["start"] = {"title": "启动 ComfyUI", "status": "running"}
        process = Mock()
        with patch.object(launcher, "owned_process", return_value=process), patch.object(launcher, "terminate_comfy") as terminate:
            first = launcher.shutdown_launcher({"confirmed": True})
            second = launcher.shutdown_launcher({"confirmed": True})
            self.assertEqual(first, second)
            terminate.assert_called_once_with(process)
        launcher.TERMINAL.stop.assert_called_once_with("session")
        launcher.OUTPUT_GALLERY.close.assert_called_once()
        self.assertEqual(first["phase"], "closed")
        self.assertTrue(launcher.STOP_EVENT.is_set())

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell integration")
    def test_confirmed_http_exit_releases_process_terminal_and_lan_listener(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        terminal = TerminalSession()
        output = self.root / "output"
        output.mkdir()
        gallery = Gallery(output, self.root / "gallery", port=0)
        server = launcher.LauncherHTTPServer(("127.0.0.1", 0), launcher.Handler)
        launcher.PORT = server.server_port
        launcher.URL = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            process = psutil.Process(child.pid)
            launcher.OWNED = {"pid": child.pid, "created": process.create_time(), "command": process.cmdline()}
            terminal.start(self.root, sys.executable)
            terminal_pid = terminal.process.pid
            with patch("output_gallery.networks", return_value=[{"address": "127.0.0.1", "network": "127.0.0.0/8", "name": "test"}]):
                gallery.set_enabled(True, "127.0.0.1")
            listener = gallery.lan_server
            launcher.TERMINAL, launcher.OUTPUT_GALLERY = terminal, gallery
            # A running generation is intentionally stopped only after confirmation.
            launcher.SERVICE = {"online": True, "queue_running": 1, "queue_pending": 1}
            for token, origin, body, status in (("", launcher.URL, b'', 403),
                                               (launcher.TOKEN, "https://example.invalid", b'', 403),
                                               (launcher.TOKEN, launcher.URL, b'{}', 400)):
                request = urllib.request.Request(launcher.URL + "/api/shutdown", data=body,
                                                  headers={"Origin": origin, "X-Launcher-Token": token})
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    opener.open(request, timeout=5)
                self.assertEqual(caught.exception.code, status)
                self.assertIsNone(child.poll())
                self.assertTrue(psutil.pid_exists(terminal_pid))
            # Reloading a page does not request shutdown.
            with opener.open(launcher.URL + "/", timeout=5) as response:
                self.assertEqual(response.status, 200)
            self.assertIsNone(child.poll())
            request = urllib.request.Request(launcher.URL + "/api/shutdown", data=b'{"confirmed":true}',
                                             headers={"Origin": launcher.URL, "X-Launcher-Token": launcher.TOKEN})
            with opener.open(request, timeout=20) as response:
                self.assertEqual(json.load(response)["phase"], "closed")
            child.wait(timeout=3)
            self.assertFalse(terminal.snapshot()["running"])
            self.assertFalse(psutil.pid_exists(terminal_pid))
            self.assertIsNone(gallery.lan_server)
            self.assertEqual(listener.socket.fileno(), -1)
            self.assertTrue(json.loads(gallery.settings_path.read_text())["enabled"])
            thread.join(timeout=3)
            self.assertFalse(thread.is_alive())
            self.assertEqual(json.loads((self.root / "exit-state.json").read_text())["phase"], "closed")
        finally:
            server.shutdown()
            server.server_close()
            terminal.stop(terminal.session)
            gallery.close()
            if child.poll() is None:
                child.kill()
                child.wait(timeout=3)


if __name__ == "__main__":
    unittest.main()
