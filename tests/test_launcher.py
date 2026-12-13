import importlib.util
import json
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest.mock import Mock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from desktop_window import launch_bounds
spec = importlib.util.spec_from_file_location("comfy_launcher", pathlib.Path(__file__).resolve().parents[1] / "launcher.py")
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.temp.name)
        (self.root / "models" / "loras").mkdir(parents=True)
        (self.root / "models" / "vae").mkdir()
        self.original_config = dict(launcher.CONFIG)
        self.original_models = launcher.MODELS
        self.original_data = launcher.DATA
        launcher.CONFIG["comfy_root"] = str(self.root)
        launcher.DATA = self.root / "data"
        launcher.DATA.mkdir()
        launcher.MODELS = {"categories": ["loras", "vae"]}
        self.stopped = patch.object(launcher, "require_stopped")
        self.stopped.start()

    def tearDown(self):
        self.stopped.stop()
        launcher.CONFIG.clear()
        launcher.CONFIG.update(self.original_config)
        launcher.MODELS = self.original_models
        launcher.DATA = self.original_data
        self.temp.cleanup()

    def job(self):
        return {"id": "test", "title": "test", "log": []}

    def test_path_escape_rejected(self):
        for path in ("../outside", str(self.root / "outside"), "loras/../../outside"):
            with self.assertRaises(ValueError):
                launcher.contained(self.root / "models", path, must_exist=False)

    def test_scan_counts_only_models(self):
        (self.root / "models/loras/a.safetensors").write_bytes(b"x" * 15)
        (self.root / "models/vae/b.gguf").write_bytes(b"x" * 8)
        (self.root / "models/vae/readme.txt").write_text("ignore")
        result = launcher.scan_models()
        self.assertEqual(result, {"count": 2, "bytes": 23})
        self.assertEqual(launcher.MODELS["items"][0]["path"], "loras/a.safetensors")

    def test_directory_buttons_invoke_explorer_instead_of_shell_execute(self):
        (self.root / "output").mkdir()
        (self.root / "user/default/workflows").mkdir(parents=True)
        (self.root / "custom_nodes").mkdir()
        for kind in ("output", "workflows", "models", "nodes", "logs"):
            with self.subTest(kind=kind), patch.object(launcher, "desktop_account", return_value={"name": "PC/user", "available": True}), patch.object(launcher.subprocess, "Popen") as popen, patch.object(launcher.os, "startfile", side_effect=PermissionError("ShellExecute denied")):
                self.assertEqual(launcher.reveal({"kind": kind}), {"opened": True})
                command = popen.call_args.args[0]
                self.assertEqual(pathlib.Path(command[0]).name.lower(), "explorer.exe")
                self.assertTrue(pathlib.Path(command[1]).is_dir())

    def test_restricted_account_cannot_report_folder_opened(self):
        with patch.object(launcher, "desktop_account", return_value={"name": "PC/CodexSandboxOffline", "available": False}), patch.object(launcher.subprocess, "Popen") as popen:
            with self.assertRaisesRegex(ValueError, "受限账户"):
                launcher.reveal({"kind": "output"})
            popen.assert_not_called()

    def test_only_one_launcher_can_bind_to_a_port(self):
        server = launcher.LauncherHTTPServer(("127.0.0.1", 0), launcher.Handler)
        try:
            with self.assertRaises(OSError):
                launcher.LauncherHTTPServer(server.server_address, launcher.Handler)
        finally:
            server.server_close()

    def test_terminal_commands_require_launcher_token_and_origin(self):
        server = launcher.LauncherHTTPServer(("127.0.0.1", 0), launcher.Handler)
        old_port, old_url = launcher.PORT, launcher.URL
        launcher.PORT = server.server_port
        launcher.URL = f"http://127.0.0.1:{server.server_port}"
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with patch.object(launcher.TERMINAL, "execute", return_value={"accepted": True}) as execute:
                for token, origin in (("", launcher.URL), (launcher.TOKEN, "https://example.invalid")):
                    request = urllib.request.Request(launcher.URL + "/api/terminal/input", data=b'{"command":"Get-Location","session":"test"}',
                                                     headers={"Content-Type": "application/json", "X-Launcher-Token": token, "Origin": origin})
                    with self.assertRaises(urllib.error.HTTPError) as caught:
                        opener.open(request, timeout=3)
                    self.assertEqual(caught.exception.code, 403)
                execute.assert_not_called()
                request = urllib.request.Request(launcher.URL + "/api/terminal/input", data=b'{"command":"Get-Location","session":"test"}',
                                                 headers={"Content-Type": "application/json", "X-Launcher-Token": launcher.TOKEN, "Origin": launcher.URL})
                with opener.open(request, timeout=3) as response:
                    self.assertTrue(json.load(response)["accepted"])
                execute.assert_called_once_with("Get-Location", "test")
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=3)
            launcher.PORT, launcher.URL = old_port, old_url

    def test_import_preserves_source_and_refuses_collision(self):
        source = self.root / "source.gguf"
        source.write_bytes(b"test weights")
        result = launcher.import_model(self.job(), {"source": str(source), "category": "loras"})
        self.assertEqual(result["path"], "loras/source.gguf")
        self.assertTrue(source.is_file())
        self.assertEqual((self.root / "models/loras/source.gguf").read_bytes(), source.read_bytes())
        with self.assertRaises(ValueError):
            launcher.import_model(self.job(), {"source": str(source), "category": "loras"})
        self.assertEqual(list((self.root / "models/loras").glob("*.launcher-part")), [])

    def test_rename_rejects_escape_format_and_collision(self):
        (self.root / "models/loras/a.gguf").write_bytes(b"x")
        (self.root / "models/loras/b.gguf").write_bytes(b"y")
        for name in ("../evil.gguf", "a.exe", "b.gguf", "CON.gguf", "bad?.gguf"):
            with self.assertRaises(ValueError):
                launcher.rename_model({"path": "loras/a.gguf", "name": name})
        result = launcher.rename_model({"path": "loras/a.gguf", "name": "renamed.gguf"})
        self.assertEqual(result["path"], "loras/renamed.gguf")
        self.assertEqual((self.root / "models/loras/renamed.gguf").read_bytes(), b"x")

    def test_no_stop_for_external_process(self):
        with patch.object(launcher, "owned_process", return_value=None), patch.object(launcher, "configured_comfy_process", return_value=None):
            with self.assertRaisesRegex(ValueError, "无法安全识别"):
                launcher.stop_service(self.job())

    def test_already_running_service_does_not_open_another_browser(self):
        with patch.object(launcher, "get_local", return_value={"system": {}}), patch.object(launcher, "open_app") as opener:
            result = launcher.start_service(self.job())
            self.assertTrue(result["already_running"])
            self.assertEqual(result["url"], launcher.comfy_url())
            opener.assert_not_called()

    def test_launcher_opens_native_window_with_close_handler(self):
        with patch("desktop_host.subprocess.Popen") as popen:
            launcher.open_app("http://127.0.0.1:8190")
            command = popen.call_args.args[0]
            self.assertEqual(pathlib.Path(command[1]).name, "desktop_host.py")
            self.assertEqual(command[2:4], ["--url", "http://127.0.0.1:8190"])

    def test_window_bounds_fit_monitor_and_high_dpi(self):
        for area, dpi in [([0, 0, 1920, 1040], 96), ([0, 0, 3840, 2080], 144),
                          ([-1920, -200, 0, 840], 120), ([0, 0, 1280, 680], 96)]:
            with self.subTest(area=area, dpi=dpi):
                bounds = launch_bounds(area, dpi)
                self.assertEqual(bounds["width"] * 9, bounds["height"] * 16)
                self.assertGreaterEqual(bounds["x"], area[0])
                self.assertGreaterEqual(bounds["y"], area[1])
                self.assertLessEqual(bounds["x"] + bounds["width"], area[2])
                self.assertLessEqual(bounds["y"] + bounds["height"], area[3])
        self.assertEqual(launch_bounds([0, 0, 1920, 1040]), {"x": 240, "y": 115, "width": 1440, "height": 810})

    def test_stop_refused_when_queue_unavailable(self):
        with patch.object(launcher, "owned_process", return_value=object()), patch.object(launcher, "get_local", side_effect=OSError("timeout")), patch.dict(launcher.SERVICE, {"online": True}):
            with self.assertRaisesRegex(ValueError, "无法确认生成队列"):
                launcher.stop_service(self.job())

    def test_h3_environment_not_modified_by_default_pip(self):
        with patch.dict(launcher.CONFIG, {"profile": "h3"}):
            with self.assertRaisesRegex(ValueError, "切换到默认"):
                launcher.build_repair_plan(self.job())

    def test_expired_repair_plan_rejected_before_install(self):
        with self.assertRaisesRegex(ValueError, "方案已过期"):
            launcher.apply_repair(self.job(), "nonexistent")

    def test_refuse_stop_during_generation(self):
        with patch.object(launcher, "owned_process", return_value=object()), patch.object(launcher, "get_local", return_value={"queue_running": [1]}):
            with self.assertRaisesRegex(ValueError, "生成任务"):
                launcher.stop_service(self.job())

    def test_git_update_and_rollback_use_reviewed_commit(self):
        repo = self.root / "custom_nodes" / "test-node"
        repo.mkdir(parents=True)
        launcher.git(repo, "init", "-b", "main")
        launcher.git(repo, "config", "user.email", "launcher-test@example.invalid")
        launcher.git(repo, "config", "user.name", "Launcher Test")
        (repo / "node.py").write_text("version=1")
        launcher.git(repo, "add", "node.py")
        launcher.git(repo, "commit", "-m", "first")
        before = launcher.git(repo, "rev-parse", "HEAD").stdout.strip()
        (repo / "node.py").write_text("version=2")
        launcher.git(repo, "commit", "-am", "second")
        after = launcher.git(repo, "rev-parse", "HEAD").stdout.strip()
        launcher.git(repo, "reset", "--keep", before)
        launcher.NODE_CACHE["test-node"] = {"checked_at": launcher.time.time(), "ahead": 0, "behind": 1, "target": after}
        launcher.update_node(self.job(), "test-node")
        self.assertEqual((repo / "node.py").read_text(), "version=2")
        launcher.rollback_node(self.job(), "test-node")
        self.assertEqual((repo / "node.py").read_text(), "version=1")
        self.assertEqual(launcher.git(repo, "rev-parse", "HEAD").stdout.strip(), before)

    def test_run_forces_utf8_for_child_python_processes(self):
        result = launcher.run([sys.executable, "-c", "print('已安装-中文测试')"])
        self.assertEqual(result.stdout.strip(), "已安装-中文测试")

    def test_probe_skips_pip_options_and_inline_comments_without_mojibake(self):
        (self.root / "requirements.txt").write_text(
            "# header comment\n-r extra.txt\n--extra-index-url https://example.invalid/simple\npsutil # inline note\n",
            encoding="utf-8",
        )
        result = launcher.run([sys.executable, "-c", launcher.PROBE, str(self.root), "[]", ""])
        payload = next(
            json.loads(line[len("LAUNCHER_JSON="):])
            for line in result.stdout.splitlines()
            if line.startswith("LAUNCHER_JSON=")
        )
        self.assertEqual(len(payload["checks"]), 1)
        self.assertEqual(payload["checks"][0]["name"], "psutil")
        self.assertEqual(payload["checks"][0]["required"], "已安装")
        self.assertTrue(payload["checks"][0]["ok"])

    def test_negative_content_length_and_non_blocking_pick_model(self):
        server = launcher.LauncherHTTPServer(("127.0.0.1", 0), launcher.Handler)
        old_port, old_url = launcher.PORT, launcher.URL
        launcher.PORT = server.server_port
        launcher.URL = f"http://127.0.0.1:{server.server_port}"
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        gate = threading.Event()
        entered = threading.Event()

        def slow_pick():
            entered.set()
            gate.wait(timeout=3)
            return {"path": ""}

        try:
            # Negative Content-Length must be rejected cleanly with HTTP 400.
            bad_req = urllib.request.Request(
                launcher.URL + "/api/terminal/read",
                data=b"",
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "Content-Length": "-1",
                    "X-Launcher-Token": launcher.TOKEN,
                    "Origin": launcher.URL,
                },
            )
            with self.assertRaises(urllib.error.HTTPError) as caught:
                opener.open(bad_req, timeout=3)
            self.assertEqual(caught.exception.code, 400)

            # A blocking /api/pick-model must not freeze /api/terminal/read.
            with patch.object(launcher, "pick_model", side_effect=slow_pick):
                pick_result = {}

                def run_pick():
                    req = urllib.request.Request(
                        launcher.URL + "/api/pick-model",
                        data=b"{}",
                        headers={"Content-Type": "application/json", "X-Launcher-Token": launcher.TOKEN, "Origin": launcher.URL},
                    )
                    with opener.open(req, timeout=5) as resp:
                        pick_result["status"] = resp.status

                t = threading.Thread(target=run_pick)
                t.start()
                self.assertTrue(entered.wait(timeout=3))
                read_req = urllib.request.Request(
                    launcher.URL + "/api/terminal/read",
                    data=b"{}",
                    headers={"Content-Type": "application/json", "X-Launcher-Token": launcher.TOKEN, "Origin": launcher.URL},
                )
                with opener.open(read_req, timeout=2) as resp:
                    self.assertEqual(resp.status, 200)
                gate.set()
                t.join(timeout=3)
                self.assertEqual(pick_result.get("status"), 200)
        finally:
            gate.set()
            server.shutdown()
            server.server_close()
            worker.join(timeout=3)
            launcher.PORT, launcher.URL = old_port, old_url

    def test_update_config_rejects_gallery_port_and_rebinds_gallery_root(self):
        new_root = self.root / "new_comfy"
        (new_root / "models").mkdir(parents=True)
        (new_root / "output").mkdir()
        (new_root / "main.py").write_text("# entry", encoding="utf-8")
        old_gallery = launcher.OUTPUT_GALLERY
        mock_gallery = Mock()
        launcher.OUTPUT_GALLERY = mock_gallery
        try:
            with self.assertRaisesRegex(ValueError, str(launcher.GALLERY_PORT)):
                launcher.update_config({"comfy_root": str(new_root), "python": sys.executable, "comfy_port": launcher.GALLERY_PORT})
            launcher.update_config({"comfy_root": str(new_root), "python": sys.executable, "comfy_port": 8199})
            mock_gallery.set_root.assert_called_once_with((new_root / "output").resolve())
        finally:
            launcher.OUTPUT_GALLERY = old_gallery

    def test_comfy_logs_incremental_cursor_and_truncation_reset(self):
        logfile = launcher.DATA / "comfyui.log"
        logfile.write_text("line1\nline2\n", encoding="utf-8")
        first = launcher.read_comfy_logs()
        self.assertTrue(first["reset"])
        self.assertEqual(first["text"], "line1\nline2\n")
        second = launcher.read_comfy_logs(first["size"])
        self.assertFalse(second["reset"])
        self.assertEqual(second["text"], "")
        with logfile.open("a", encoding="utf-8") as stream:
            stream.write("line3\n")
        third = launcher.read_comfy_logs(second["size"])
        self.assertFalse(third["reset"])
        self.assertEqual(third["text"], "line3\n")
        # Truncating the log (e.g. ComfyUI restart) resets cleanly.
        logfile.write_text("fresh\n", encoding="utf-8")
        fourth = launcher.read_comfy_logs(third["size"])
        self.assertTrue(fourth["reset"])
        self.assertEqual(fourth["text"], "fresh\n")

    def test_quiet_access_paths_suppressed_on_200_only(self):
        handler = object.__new__(launcher.Handler)
        handler.address_string = lambda: "127.0.0.1"
        with patch.object(launcher.logging, "info") as info:
            handler.path = "/api/status"
            handler.log_message('"%s" %s %s', "GET /api/status HTTP/1.1", "200", "-")
            info.assert_not_called()
            handler.log_message('"%s" %s %s', "GET /api/status HTTP/1.1", "500", "-")
            info.assert_called_once()

    def test_clear_webview_cache_removes_cache_files(self):
        cache_file = launcher.DATA / "webview" / "EBWebView" / "Default" / "Cache" / "blob.bin"
        cache_file.parent.mkdir(parents=True)
        cache_file.write_bytes(b"0" * 1024)
        self.assertEqual(launcher.webview_cache_stats()["bytes"], 1024)
        cleared = launcher.clear_webview_cache()
        self.assertEqual(cleared["freed_bytes"], 1024)
        self.assertEqual(cleared["remaining_bytes"], 0)


if __name__ == "__main__":
    unittest.main()
