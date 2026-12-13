"""Native launcher window: closing is confirmed before any service is stopped."""
import argparse
import ctypes
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import psutil

BASE = Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
DATA = BASE / "data"
TITLE = "Comfy / 霓虹赛博启动器"
CLOSING_TITLE = "正在安全停止服务，请稍候… — " + TITLE
CLOSE_TITLE = "关闭启动器？"
CLOSE_MESSAGE = (
    "关闭后将停止 ComfyUI 工作台、PowerShell 终端和手机图片预览，并退出启动器。\n\n"
    "正在生成的任务和执行中的命令会中断。请先保存工作流。\n\n确定关闭吗？"
)
PAGES = {"home", "editor", "terminal", "gallery", "models", "nodes", "gpu", "environment"}


def read_json(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def launcher_address(url):
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "http"
        or parsed.hostname != "127.0.0.1"
        or not parsed.port
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.path not in ("", "/")
        or parsed.fragment not in PAGES | {""}
    ):
        raise ValueError("桌面窗口仅支持本机启动器地址。")
    return f"http://127.0.0.1:{parsed.port}", parsed.fragment or "home"


class LauncherClient:
    def __init__(self, origin):
        self.origin = origin
        self.instance = ""
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def bootstrap(self):
        with self.opener.open(self.origin + "/api/bootstrap", timeout=5) as response:
            data = json.load(response)
        if data.get("version") != "1.0.0" or not data.get("instance") or not data.get("token"):
            raise ValueError("启动器后台需要更新，请重新打开启动器。")
        self.instance = data["instance"]
        return data

    def shutdown(self):
        data = self.bootstrap()
        request = urllib.request.Request(
            self.origin + "/api/shutdown",
            data=b'{"confirmed":true}',
            headers={
                "Content-Type": "application/json",
                "Origin": self.origin,
                "X-Launcher-Token": data["token"],
            },
        )
        try:
            with self.opener.open(request, timeout=45) as response:
                result = json.load(response)
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                payload = json.loads(raw.decode("utf-8", errors="replace"))
                error = payload.get("error") if isinstance(payload, dict) else None
            except ValueError:
                error = None
            raise ValueError(error or f"关闭失败（HTTP {exc.code}），请重试。") from None
        if result.get("phase") != "closed" or result.get("instance") != self.instance:
            raise ValueError("尚未确认工作台和终端已结束，请重试。")


class CloseController:
    """One native confirmation, shared by X, Alt+F4 and the system close menu."""

    def __init__(self, confirm, shutdown, show_error, on_status=None):
        self.confirm, self.shutdown, self.show_error = confirm, shutdown, show_error
        self.on_status = on_status
        self.allowed = threading.Event()
        self.lock = threading.Lock()

    def on_closing(self):
        if self.allowed.is_set():
            return True
        if not self.lock.acquire(blocking=False):
            return False
        try:
            if not self.confirm(CLOSE_TITLE, CLOSE_MESSAGE):
                return False
            if self.on_status:
                try:
                    self.on_status(True)
                except Exception:
                    pass
            self.shutdown()
            self.allowed.set()
            return True
        except Exception as exc:
            logging.exception("Could not close launcher")
            if self.on_status:
                try:
                    self.on_status(False)
                except Exception:
                    pass
            try:
                self.show_error("未能关闭启动器", str(exc) + "\n\n窗口已保留，请稍后重试。")
            except Exception:
                logging.exception("Could not display exit error")
            return False
        finally:
            self.lock.release()


def enable_image_context_menus(native_window, on_ready=None):
    """Restore native image actions without changing ComfyUI's JS menus."""
    control = native_window.webview

    def configure(sender=None, event=None):
        if event is not None and not event.IsSuccess:
            return
        core = control.CoreWebView2
        if core is None:
            return
        # pywebview disables these in non-debug windows. Keep normal image
        # actions available, while leaving all other engine settings intact.
        core.Settings.AreDefaultContextMenusEnabled = True
        if on_ready:
            on_ready()

    # The engine may initialize before or after before_show. In the latter
    # case our handler runs after pywebview applies its default settings.
    control.CoreWebView2InitializationCompleted += configure
    configure()
    return configure


def reload_desktop(origin, data=DATA):
    """Rebuild only the desktop window; keep backend and generation alive."""
    data = Path(data)
    record = read_json(data / "desktop-host.json", {})
    if not record:
        return
    process = psutil.Process(record["pid"])
    if (
        abs(process.create_time() - record["created"]) >= .01
        or str(Path(__file__).resolve()) not in process.cmdline()
        or record.get("origin") != origin
    ):
        raise ValueError("桌面窗口进程已变化，已取消界面重载。")
    client = LauncherClient(origin)
    client.bootstrap()
    with client.opener.open(origin + "/api/exit-state", timeout=5) as response:
        state = json.load(response)
    if state.get("phase") != "running" or state.get("instance") != client.instance:
        raise ValueError("启动器正在关闭，暂时不能重载界面。")
    try:
        # Existing windows already recognize this close notification. It only
        # closes their UI, and never invokes the backend's shutdown endpoint.
        write_json(data / "exit-state.json", {**state, "phase": "closed", "desktop_reload": True})
        deadline = time.monotonic() + 15
        while process.is_running() and time.monotonic() < deadline:
            time.sleep(.1)
        if process.is_running():
            raise ValueError("原桌面窗口尚未退出，已保留后台，请稍后重试。")
    finally:
        write_json(data / "exit-state.json", state)


def open_desktop(url, data=DATA):
    origin, _ = launcher_address(url)
    data = Path(data)
    write_json(data / "desktop-open.json", {"url": url, "nonce": uuid.uuid4().hex})
    record = read_json(data / "desktop-host.json", {})
    try:
        process = psutil.Process(record["pid"])
        command = process.cmdline()
        if (
            abs(process.create_time() - record["created"]) < .01
            and str(Path(__file__).resolve()) in command
            and record.get("origin") == origin
        ):
            return
    except (psutil.Error, KeyError, TypeError):
        pass
    executable = Path(sys.executable).with_name("pythonw.exe")
    if not executable.is_file():
        executable = Path(sys.executable)
    subprocess.Popen(
        [str(executable), str(Path(__file__).resolve()), "--url", url, "--data", str(data)],
        cwd=BASE.parent,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def run_window(url, data=DATA):
    from ctypes import wintypes

    origin, _ = launcher_address(url)
    data = Path(data)
    data.mkdir(parents=True, exist_ok=True)
    client = LauncherClient(origin)
    client.bootstrap()
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    mutex = kernel.CreateMutexW(None, False, "Local\\ComfyLauncherDesktop-" + str(urllib.parse.urlsplit(origin).port))
    if not mutex:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error() == 183:
        write_json(data / "desktop-open.json", {"url": url, "nonce": uuid.uuid4().hex})
        kernel.CloseHandle(mutex)
        return
    stop = threading.Event()
    host_record_lock = threading.Lock()
    native_handle = [0]

    def update_host_record(updates):
        with host_record_lock:
            current = read_json(data / "desktop-host.json", {})
            if current.get("pid") == os.getpid():
                current.update(updates)
                write_json(data / "desktop-host.json", current)

    try:
        # Desktop dependencies are isolated from the ComfyUI environment.
        sys.path.insert(0, str(BASE / "vendor" / "desktop"))
        import webview
        from desktop_window import _AppWindows

        webview.settings["ALLOW_DOWNLOADS"] = True
        window = webview.create_window(
            TITLE, url, width=1440, height=810, min_size=(480, 270),
            background_color="#0b0e12", text_select=True, confirm_close=False,
        )

        def show_error(title, message):
            ctypes.windll.user32.MessageBoxW(None, message, title, 16)

        def on_closing_status(closing):
            window.set_title(CLOSING_TITLE if closing else TITLE)

        controller = CloseController(window.create_confirmation_dialog, client.shutdown, show_error, on_closing_status)
        window.events.closing += controller.on_closing
        window.events.closed += stop.set

        def before_show():
            handle = int(window.native.Handle.ToInt64())
            native_handle[0] = handle
            with host_record_lock:
                record = {"pid": os.getpid(), "created": psutil.Process().create_time(), "origin": origin, "window": handle}
                write_json(data / "desktop-host.json", record)

            def context_menus_ready():
                update_host_record({"image_context_menus": True})

            enable_image_context_menus(window.native, context_menus_ready)
            try:
                with _AppWindows() as app:
                    write_json(data / "desktop-window.json", app.fit(handle, os.getpid()))
            except (OSError, AttributeError):
                logging.exception("Could not fit native launcher window")

        window.events.before_show += before_show

        def loaded():
            update_host_record({"page_loaded": True, "url": window.get_current_url(), "renderer": "edgechromium"})

        window.events.loaded += loaded

        def watch_requests():
            previous = read_json(data / "desktop-open.json", {}).get("nonce")
            while not stop.wait(.3):
                state = read_json(data / "exit-state.json", {})
                if state.get("instance") == client.instance and state.get("phase") == "closed":
                    # Avoid racing with an active native on_closing handler on the UI thread.
                    if controller.lock.locked():
                        continue
                    controller.allowed.set()
                    window.destroy()
                    return
                request = read_json(data / "desktop-open.json", {})
                if request.get("nonce") and request["nonce"] != previous:
                    previous = request["nonce"]
                    try:
                        requested_origin, page = launcher_address(request["url"])
                        if requested_origin == origin:
                            client.bootstrap()
                            window.run_js("window.location.hash=" + json.dumps(page))
                            window.restore()
                            window.show()
                            if native_handle[0]:
                                with _AppWindows() as app:
                                    app.bring_to_front(native_handle[0])
                    except Exception:
                        logging.exception("Could not show existing launcher window")

        webview.start(
            watch_requests, gui="edgechromium", private_mode=False,
            storage_path=str(data / "webview"), icon=str(BASE / "static" / "launcher.ico"),
        )
    finally:
        stop.set()
        with host_record_lock:
            record = read_json(data / "desktop-host.json", {})
            if record.get("pid") == os.getpid():
                (data / "desktop-host.json").unlink(missing_ok=True)
        kernel.CloseHandle(mutex)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--reload-window", action="store_true")
    args = parser.parse_args()
    args.data.mkdir(parents=True, exist_ok=True)
    log_handler = RotatingFileHandler(args.data / "desktop-host.log", maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8")
    logging.basicConfig(handlers=[log_handler], level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        if args.reload_window:
            reload_desktop(launcher_address(args.url)[0], args.data)
        run_window(args.url, args.data)
    except Exception as exc:
        logging.exception("Could not open launcher window")
        ctypes.windll.user32.MessageBoxW(None, "启动器窗口无法打开：\n" + str(exc), "ComfyUI 启动器", 16)


if __name__ == "__main__":
    main()
