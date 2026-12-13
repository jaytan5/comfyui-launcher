"""Read-only LAN file previews, hosted by the ComfyUI launcher."""
import argparse
import ctypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import ipaddress
import json
import logging
from logging.handlers import RotatingFileHandler
import mimetypes
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import threading
import time
import urllib.parse
import urllib.request
import uuid
import webbrowser

import psutil

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
ASSETS = BASE / "static" / "gallery"
EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif"}
MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".avif": "image/avif",
}


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def networks():
    results = []
    stats = psutil.net_if_stats()
    for name, addresses in psutil.net_if_addrs().items():
        if name not in stats or not stats[name].isup:
            continue
        for address in addresses:
            if address.family != socket.AF_INET or not address.netmask:
                continue
            interface = ipaddress.ip_interface(f"{address.address}/{address.netmask}")
            if interface.ip.is_loopback or interface.ip.is_link_local or not interface.ip.is_private:
                continue
            results.append({"name": name, "address": address.address, "network": str(interface.network)})
    results.sort(key=lambda item: (not item["address"].startswith("192.168."), item["name"]))
    return results


def _parse_notify_buffer(raw_bytes):
    """Extract changed relative paths from a Windows FILE_NOTIFY_INFORMATION buffer."""
    paths = []
    offset = 0
    total = len(raw_bytes)
    while offset + 12 <= total:
        next_offset = int.from_bytes(raw_bytes[offset:offset + 4], "little")
        name_len = int.from_bytes(raw_bytes[offset + 8:offset + 12], "little")
        name_end = offset + 12 + name_len
        if name_end > total:
            break
        try:
            rel = raw_bytes[offset + 12:name_end].decode("utf-16-le", errors="ignore").replace("\\", "/")
            if rel:
                paths.append(rel)
        except ValueError:
            pass
        if next_offset == 0:
            break
        offset += next_offset
    return paths


class Gallery:
    def __init__(self, root, data=DATA, port=8191, launcher_port=8190):
        self.root = Path(root).resolve()
        self.data = Path(data)
        self.data.mkdir(parents=True, exist_ok=True)
        self.port = port
        self.launcher_port = launcher_port
        self.settings_path = self.data / "gallery-settings.json"
        saved = read_json(self.settings_path, {})
        self.settings = {"enabled": saved.get("enabled") is True, "host": str(saved.get("host", ""))}
        self.admin_token = secrets.token_urlsafe(32)
        self.lock = threading.RLock()
        self.scan_lock = threading.Lock()
        self.entries, self.lookup, self.folders = [], {}, []
        # Map relative POSIX path -> (mtime_ns, size, item_dict) for fast incremental updates.
        self._by_rel = {}
        self._dirty_paths = set()
        self._full_rescan_needed = True
        self.scanned = 0
        self.generation, self.index_generation = 0, -1
        self.watching = False
        self.watch_stop, self.watch_ready = threading.Event(), threading.Event()
        self.watch_thread, self.watch_handle, self.watch_kernel = None, None, None
        self.lan_server = None
        self.host, self.network, self.error = "", None, ""
        self.save()

    def save(self):
        with self.lock:
            write_json(self.settings_path, self.settings)

    def admin(self):
        with self.lock:
            return {
                "app": "comfy-output-gallery",
                "enabled": self.lan_server is not None,
                "host": self.host or self.settings["host"],
                "port": self.port,
                "url": f"http://{self.host}:{self.port}/" if self.host else "",
                "token": self.admin_token,
                "networks": networks(),
                "root": str(self.root),
                "error": self.error,
                "refresh_seconds": 3,
                "watching": self.watching,
                "image_cache": False,
                "access_code_required": False,
            }

    def set_root(self, new_root):
        """Hot-switch the shared output directory without restarting the launcher."""
        resolved = Path(new_root).resolve()
        with self.lock:
            if resolved == self.root:
                return
        was_watching = self.watch_thread is not None
        self._stop_watcher()
        with self.scan_lock:
            with self.lock:
                self.root = resolved
                self.entries, self.lookup, self.folders = [], {}, []
                self._by_rel.clear()
                self._dirty_paths.clear()
                self._full_rescan_needed = True
                self.scanned = 0
                self.generation += 1
                self.index_generation = -1
        if was_watching and self.root.is_dir():
            self.start_watching()

    def set_enabled(self, enabled, host=None, persist=True):
        with self.lock:
            if self.lan_server and enabled and (not host or host == self.host):
                return self.admin()
            if self.lan_server:
                self.lan_server.shutdown()
                self.lan_server.server_close()
                self.lan_server = None
            self.host, self.network, self.error = "", None, ""
            if persist:
                self.settings["enabled"] = False
                self.save()
            if enabled:
                options = networks()
                selected = next((item for item in options if item["address"] == host), None)
                if not selected:
                    raise ValueError("请选择当前已连接的局域网地址。")
                try:
                    server = GalleryServer((selected["address"], self.port), self, admin=False)
                except OSError as exc:
                    self.error = "预览端口无法开启，请检查地址或端口占用。"
                    raise ValueError(self.error) from exc
                self.host, self.network = selected["address"], ipaddress.ip_network(selected["network"])
                self.lan_server = server
                self.settings.update(enabled=True, host=self.host)
                threading.Thread(target=server.serve_forever, daemon=True).start()
            if persist:
                self.save()
            return self.admin()

    def invalidate(self, changed_paths=None):
        with self.lock:
            self.generation += 1
            if not changed_paths:
                self._full_rescan_needed = True
            elif not self._full_rescan_needed:
                if len(self._dirty_paths) + len(changed_paths) > 512:
                    self._full_rescan_needed = True
                    self._dirty_paths.clear()
                else:
                    self._dirty_paths.update(changed_paths)

    def _stop_watcher(self):
        self.watch_stop.set()
        if self.watch_kernel and self.watch_handle:
            try:
                self.watch_kernel.CancelIoEx(self.watch_handle, None)
            except OSError:
                pass
        if self.watch_thread:
            self.watch_thread.join(timeout=2)
        self.watch_handle = None
        self.watching = False

    def start_watching(self):
        if os.name != "nt" or not self.root.is_dir():
            return self.watching
        if self.watch_thread and self.watch_thread.is_alive():
            return self.watching
        self.watch_stop = threading.Event()
        self.watch_ready = threading.Event()
        self.watch_thread = threading.Thread(target=self._watch_windows, daemon=True)
        self.watch_thread.start()
        self.watch_ready.wait(1)
        return self.watching

    def _watch_windows(self):
        from ctypes import wintypes

        class Overlapped(ctypes.Structure):
            _fields_ = [
                ("Internal", ctypes.c_size_t),
                ("InternalHigh", ctypes.c_size_t),
                ("Offset", wintypes.DWORD),
                ("OffsetHigh", wintypes.DWORD),
                ("hEvent", wintypes.HANDLE),
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        ]
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        kernel.CreateEventW.restype = wintypes.HANDLE
        kernel.ReadDirectoryChangesW.argtypes = [
            wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, wintypes.BOOL,
            wintypes.DWORD, wintypes.LPVOID, ctypes.POINTER(Overlapped), wintypes.LPVOID,
        ]
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.GetOverlappedResult.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(Overlapped), ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
        ]
        kernel.CancelIoEx.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
        kernel.ResetEvent.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]

        while not self.watch_stop.is_set():
            handle = kernel.CreateFileW(str(self.root), 1, 7, None, 3, 0x02000000 | 0x40000000, None)
            event = None
            try:
                if handle == ctypes.c_void_p(-1).value:
                    self.watch_ready.set()
                    return
                event = kernel.CreateEventW(None, True, False, None)
                if not event:
                    self.watch_ready.set()
                    return
                self.watch_kernel, self.watch_handle = kernel, handle
                buffer = (ctypes.c_char * 65536)()
                while not self.watch_stop.is_set():
                    operation = Overlapped(hEvent=event)
                    if not kernel.ReadDirectoryChangesW(
                        handle, buffer, ctypes.sizeof(buffer), True, 0x1B, None, ctypes.byref(operation), None
                    ):
                        break
                    self.watching = True
                    self.watch_ready.set()
                    while not self.watch_stop.is_set():
                        result = kernel.WaitForSingleObject(event, 1000)
                        if result == 0:
                            break
                        if result != 258:
                            return
                    if self.watch_stop.is_set():
                        kernel.CancelIoEx(handle, ctypes.byref(operation))
                        transferred = wintypes.DWORD()
                        kernel.GetOverlappedResult(handle, ctypes.byref(operation), ctypes.byref(transferred), True)
                        return
                    transferred = wintypes.DWORD()
                    if not kernel.GetOverlappedResult(handle, ctypes.byref(operation), ctypes.byref(transferred), False):
                        self.invalidate()
                        break
                    if transferred.value > 0:
                        changed = _parse_notify_buffer(buffer.raw[:transferred.value])
                        self.invalidate(changed if changed else None)
                    else:
                        # Buffer overflow: fall back to a full rescan while keeping watcher alive.
                        self.invalidate()
                    kernel.ResetEvent(event)
            finally:
                self.watching = False
                self.watch_handle = None
                self.watch_ready.set()
                if event:
                    kernel.CloseHandle(event)
                if handle and handle != ctypes.c_void_p(-1).value:
                    kernel.CloseHandle(handle)
            # Retry transient watcher interruptions unless closing.
            if self.watch_stop.wait(1.0):
                return

    def close(self):
        self._stop_watcher()
        self.set_enabled(False, persist=False)

    def _build_item(self, relative, name, folder, stat):
        identifier = hashlib.sha256(relative.encode("utf-8")).hexdigest()[:32]
        return {
            "id": identifier,
            "name": name,
            "folder": folder,
            "size": stat.st_size,
            "modified": stat.st_mtime,
            "version": str(stat.st_mtime_ns),
        }

    def _full_scan_entries(self, root, previous_cache):
        """Fast recursive os.scandir traversal that reuses unchanged metadata and skips symlink loops."""
        new_cache = {}
        root_str = str(root)
        stack = [(root_str, "")]
        while stack:
            current_dir, rel_dir = stack.pop()
            try:
                with os.scandir(current_dir) as it:
                    for entry in it:
                        name = entry.name
                        try:
                            is_link = entry.is_symlink()
                            if entry.is_dir(follow_symlinks=False):
                                if is_link:
                                    continue
                                sub_rel = f"{rel_dir}/{name}" if rel_dir else name
                                stack.append((entry.path, sub_rel))
                                continue
                            _, ext = os.path.splitext(name)
                            if ext.lower() not in EXTENSIONS:
                                continue
                            if is_link:
                                actual = Path(entry.path).resolve(strict=True)
                                if not actual.is_relative_to(root) or not actual.is_file():
                                    continue
                                stat = actual.stat()
                            else:
                                if not entry.is_file(follow_symlinks=False):
                                    continue
                                stat = entry.stat(follow_symlinks=False)
                            if not stat.st_size:
                                continue
                            relative = f"{rel_dir}/{name}" if rel_dir else name
                            cached = previous_cache.get(relative)
                            if cached and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
                                new_cache[relative] = cached
                            else:
                                item = self._build_item(relative, name, rel_dir, stat)
                                new_cache[relative] = (stat.st_mtime_ns, stat.st_size, item)
                        except (OSError, ValueError):
                            continue
            except OSError:
                continue
        return new_cache

    def _apply_incremental(self, root, cache, dirty_paths):
        """Update only changed relative paths; return False if a full rescan is required."""
        for rel in dirty_paths:
            rel_norm = rel.strip("/")
            if not rel_norm:
                return False
            target = root / rel_norm
            try:
                if target.is_dir() and not target.is_symlink():
                    # Directory renamed/moved or bulk change inside subtree -> full rescan is safer.
                    return False
                if not target.exists():
                    # Could be a deleted file or a deleted directory subtree.
                    prefix = rel_norm + "/"
                    removed = cache.pop(rel_norm, None)
                    if removed is None:
                        sub_keys = [k for k in cache if k.startswith(prefix)]
                        for key in sub_keys:
                            cache.pop(key, None)
                    continue
                if target.suffix.lower() not in EXTENSIONS:
                    continue
                actual = target.resolve(strict=True)
                if not actual.is_relative_to(root) or not actual.is_file():
                    cache.pop(rel_norm, None)
                    continue
                stat = actual.stat()
                if not stat.st_size:
                    cache.pop(rel_norm, None)
                    continue
                cached = cache.get(rel_norm)
                if cached and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
                    continue
                folder = rel_norm.rsplit("/", 1)[0] if "/" in rel_norm else ""
                item = self._build_item(rel_norm, target.name, folder, stat)
                cache[rel_norm] = (stat.st_mtime_ns, stat.st_size, item)
            except (OSError, ValueError):
                cache.pop(rel_norm, None)
        return True

    def scan(self, force=False):
        with self.scan_lock:
            with self.lock:
                root = self.root
                generation = self.generation
                unchanged = self.watching and self.index_generation == generation and not self._full_rescan_needed
                full_needed = force or self._full_rescan_needed or not self.watching or not self.scanned
                dirty_paths = set(self._dirty_paths)
                self._dirty_paths.clear()
                self._full_rescan_needed = False
            if not force and self.scanned and (unchanged or (not self.watching and time.monotonic() - self.scanned < 3)):
                return
            if not full_needed and dirty_paths:
                cache = dict(self._by_rel)
                if not self._apply_incremental(root, cache, dirty_paths):
                    cache = self._full_scan_entries(root, self._by_rel)
            else:
                cache = self._full_scan_entries(root, self._by_rel)

            items = [entry[2] for entry in cache.values()]
            items.sort(key=lambda item: (item["modified"], item["name"]), reverse=True)
            lookup = {item["id"]: rel for rel, (_, _, item) in cache.items()}
            folders = sorted({item["folder"] for item in items if item["folder"]})
            with self.lock:
                self._by_rel = cache
                self.entries, self.lookup, self.folders = items, lookup, folders
                self.scanned = time.monotonic()
                self.index_generation = generation

    def listing(self, query):
        self.scan()
        offset = max(0, min(100000, int(query.get("offset", [0])[0])))
        limit = max(1, min(80, int(query.get("limit", [60])[0])))
        search = str(query.get("q", [""])[0])[:200].casefold()
        folder = query.get("folder", [""])[0]
        with self.lock:
            items = [
                item for item in self.entries
                if (not search or search in (item["folder"] + "/" + item["name"]).casefold())
                and (not folder or item["folder"] == folder)
            ]
            return {
                "items": items[offset:offset + limit],
                "total": len(items),
                "all_count": len(self.entries),
                "folders": list(self.folders),
                "offset": offset,
                "has_more": offset + limit < len(items),
            }

    def image_path(self, identifier):
        if not re.fullmatch(r"[a-f0-9]{32}", identifier):
            raise ValueError("图片不存在。")
        with self.lock:
            relative = self.lookup.get(identifier)
            root = self.root
        if not relative:
            self.scan()
            with self.lock:
                relative = self.lookup.get(identifier)
                root = self.root
        if not relative:
            raise ValueError("图片不存在或已被移动。")
        path = (root / relative).resolve(strict=True)
        if not path.is_relative_to(root) or path.suffix.lower() not in EXTENSIONS or not path.is_file():
            raise ValueError("图片路径无效。")
        return path


class GalleryServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, address, gallery, admin=False):
        self.gallery, self.admin_listener = gallery, admin
        super().__init__(address, GalleryHandler)

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class GalleryHandler(BaseHTTPRequestHandler):
    server_version = "ComfyOutputGallery/1.0"

    def log_message(self, *_):
        pass

    @property
    def gallery(self):
        return self.server.gallery

    def valid_host(self):
        host = self.headers.get("Host", "")
        address, port = self.server.server_address
        if self.server.admin_listener:
            return self.client_address[0] == "127.0.0.1" and host in (f"127.0.0.1:{port}", f"localhost:{port}")
        return (
            host == f"{address}:{port}"
            and self.gallery.network is not None
            and ipaddress.ip_address(self.client_address[0]) in self.gallery.network
        )

    def send(self, value, status=200):
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _content_type(self, path, explicit=None):
        if explicit:
            return explicit
        ext = path.suffix.lower()
        if ext in MIME_TYPES:
            return MIME_TYPES[ext]
        guessed = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if guessed.startswith("text/"):
            return guessed + "; charset=utf-8"
        return guessed

    def file(self, path, content_type=None, original=False):
        with path.open("rb") as stream:
            self.send_response(200)
            self.send_header("Content-Type", self._content_type(path, content_type))
            self.send_header("Content-Length", str(os.fstat(stream.fileno()).st_size))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Cache-Control",
                "no-cache" if path.suffix in (".html", ".js", ".css") else "no-store" if original else "private, max-age=300",
            )
            launcher_port = getattr(self.gallery, "launcher_port", 8190)
            ancestors = (
                f"http://127.0.0.1:{launcher_port} http://localhost:{launcher_port}"
                if self.server.admin_listener
                else "'none'"
            )
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob:; "
                "connect-src 'self'; frame-ancestors " + ancestors + "; object-src 'none'; base-uri 'none'",
            )
            self.send_header("Referrer-Policy", "no-referrer")
            if original:
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(path.name))
            self.end_headers()
            shutil.copyfileobj(stream, self.wfile, 128 * 1024)

    def do_GET(self):
        if not self.valid_host():
            return self.send({"error": "此地址不可访问。"}, 403)
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        try:
            if path == "/api/ping":
                return self.send({"app": "comfy-output-gallery"})
            if path == "/api/manage":
                if not self.server.admin_listener:
                    return self.send({"error": "管理入口仅在电脑本机可用。"}, 403)
                return self.send(self.gallery.admin())
            if path == "/manage":
                if not self.server.admin_listener:
                    return self.send({"error": "管理入口仅在电脑本机可用。"}, 403)
                launcher_port = getattr(self.gallery, "launcher_port", 8190)
                self.send_response(303)
                self.send_header("Location", f"http://127.0.0.1:{launcher_port}/#gallery")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            assets = {"/": "index.html", "/gallery.js": "gallery.js", "/gallery.css": "gallery.css"}
            if path in assets:
                return self.file(ASSETS / assets[path])
            if path == "/api/images":
                return self.send(self.gallery.listing(urllib.parse.parse_qs(parsed.query)))
            for prefix, original in (
                ("/file/", False),
                ("/download/", True),
                ("/thumb/", False),
                ("/preview/", False),
                ("/original/", True),
            ):
                if path.startswith(prefix):
                    image = self.gallery.image_path(path[len(prefix):])
                    return self.file(image, original=original)
            return self.send({"error": "页面不存在。"}, 404)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (OSError, ValueError):
            self.send({"error": "图片暂时无法读取，可能正在保存，请稍后刷新。"}, 404)

    def do_POST(self):
        if not self.valid_host():
            return self.send({"error": "此地址不可访问。"}, 403)
        if self.headers.get("Origin") != "http://" + self.headers.get("Host", ""):
            return self.send({"error": "请求来源无效。"}, 403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 0 or length > 4096:
                raise ValueError("请求内容无效。")
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("请求内容无效。")
            path = urllib.parse.urlsplit(self.path).path
            if path == "/api/manage/settings":
                if not self.server.admin_listener or not secrets.compare_digest(
                    self.headers.get("X-Gallery-Token", ""), self.gallery.admin_token
                ):
                    return self.send({"error": "请在电脑本机的预览设置中操作。"}, 403)
                return self.send(self.gallery.set_enabled(body.get("enabled") is True, body.get("host")))
            return self.send({"error": "此预览入口仅支持浏览图片。"}, 404)
        except (ValueError, OSError, json.JSONDecodeError) as exc:
            self.send({"error": str(exc)}, 400)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8191)
    parser.add_argument("--launcher-port", type=int, default=8190)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--data", type=Path, default=DATA)
    args = parser.parse_args()
    args.data.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(args.data / "gallery.log", maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8")
    logging.basicConfig(handlers=[handler], level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    config = read_json(DATA / "config.json", {})
    root = args.output or Path(config.get("comfy_root", str(BASE.parent.parent / "ComfyUI_QwenImage21"))) / "output"
    url = f"http://127.0.0.1:{args.port}/manage"
    try:
        server = GalleryServer(("127.0.0.1", args.port), None, admin=True)
    except OSError:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            f"http://127.0.0.1:{args.port}/api/ping", timeout=2
        ) as response:
            if json.load(response).get("app") != "comfy-output-gallery":
                raise ValueError("预览端口已被其他程序占用。")
        if not args.no_browser:
            webbrowser.open(url)
        return
    gallery = Gallery(root, args.data, args.port, launcher_port=args.launcher_port)
    gallery.start_watching()
    server.gallery = gallery
    write_json(
        args.data / "gallery-process.json",
        {"pid": os.getpid(), "created": psutil.Process().create_time(), "port": args.port},
    )
    if gallery.settings["enabled"]:
        try:
            gallery.set_enabled(True, gallery.settings["host"])
        except ValueError as exc:
            gallery.error = str(exc)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    finally:
        gallery.close()
        server.server_close()


if __name__ == "__main__":
    main()
