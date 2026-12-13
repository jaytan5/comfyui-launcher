"""Local ComfyUI control panel. No changes to ComfyUI are required."""
import argparse
import csv
import ctypes
import io
import json
import logging
from logging.handlers import RotatingFileHandler
import mimetypes
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psutil

BASE = Path(__file__).resolve().parent
# The bundled Python uses an isolated ._pth and omits the script directory.
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
from terminal_session import TerminalSession
from output_gallery import Gallery, GalleryServer

DATA = BASE / "data"
STATIC = BASE / "static"
DATA.mkdir(exist_ok=True)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
EXTENSIONS = {".safetensors", ".gguf", ".ckpt", ".pt", ".pt2", ".pth", ".bin", ".onnx", ".sft", ".pkl"}
PROTECTED = {
    "torch", "torchvision", "torchaudio", "triton", "triton-windows",
    "xformers", "numpy", "comfy-kitchen", "comfy-aimdo",
}
BLOCKING_EXIT_JOBS = {"导入模型", "更新节点", "回退节点版本", "修复运行环境"}
QUIET_ACCESS_PATHS = {"/api/status", "/api/logs", "/api/exit-state", "/api/terminal/read"}
DEFAULT = {
    "comfy_root": str(BASE.parent.parent / "ComfyUI_QwenImage21"),
    "python": str(BASE.parent.parent / "QwenImage21_python" / "python.exe"),
    "comfy_port": 8189,
    "profile": "standard",
    "lowvram": True,
    "open_editor": True,
}
TOKEN = secrets.token_urlsafe(32)
CONFIG_LOCK = threading.RLock()
STATE_LOCK = threading.RLock()
LOG_LOCK = threading.Lock()
EXECUTOR = ThreadPoolExecutor(max_workers=3)
JOBS = {}
NODE_CACHE = {}
MODELS = {"items": [], "categories": [], "bytes": 0, "scanned_at": None, "errors": []}
GPU = {"available": False, "devices": [], "history": [], "error": "正在读取显卡…"}
SERVICE = {"online": False, "state": "offline", "managed": False, "queue_running": 0, "queue_pending": 0}
DIAGNOSIS = None
OWNED = None
REPAIR_PLANS = {}
PORT = 8190
GALLERY_PORT = 8191
URL = ""
TERMINAL = TerminalSession()
OUTPUT_GALLERY = None
GALLERY_SERVER = None
INSTANCE = uuid.uuid4().hex
EXIT_LOCK = threading.RLock()
EXIT_STATE = {"phase": "running", "instance": INSTANCE}
STOP_EVENT = threading.Event()


def load_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


CONFIG = {**DEFAULT, **load_json(DATA / "config.json", {})}


def config():
    with CONFIG_LOCK:
        return dict(CONFIG)


def desktop_account():
    account = psutil.Process().username()
    return {"name": account, "available": not account.rsplit("\\", 1)[-1].lower().startswith("codexsandbox")}


def comfy_root():
    return Path(config()["comfy_root"]).resolve()


def comfy_url():
    return f'http://127.0.0.1:{config()["comfy_port"]}'


def gallery_url():
    return f"http://127.0.0.1:{GALLERY_PORT}"


def run(args, cwd=None, timeout=60, check=True, env=None):
    run_env = os.environ.copy() if env is None else dict(env)
    # Force UTF-8 for child Python/CLI tools on Windows codepages (e.g. CP936).
    run_env.setdefault("PYTHONUTF8", "1")
    run_env.setdefault("PYTHONIOENCODING", "utf-8")
    result = subprocess.run(
        [str(a) for a in args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=NO_WINDOW,
        env=run_env,
    )
    if check and result.returncode:
        raise ValueError((result.stderr or result.stdout or f"命令失败：{args[0]}")[-6000:].strip())
    return result


def contained(root, relative, must_exist=True):
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        raise ValueError("请选择目录内的有效项目。")
    target = (root / relative).resolve()
    if not target.is_relative_to(root.resolve()) or target == root.resolve():
        raise ValueError("路径超出管理目录。")
    if must_exist and not target.exists():
        raise ValueError("文件或目录已不存在，请刷新列表。")
    return target


def owned_process():
    global OWNED
    with STATE_LOCK:
        record = OWNED or load_json(DATA / "managed.json", None)
    if not record:
        return None
    try:
        process = psutil.Process(record["pid"])
        if abs(process.create_time() - record["created"]) > .01 or process.cmdline() != record["command"]:
            return None
        if process.status() == psutil.STATUS_ZOMBIE:
            return None
        with STATE_LOCK:
            OWNED = record
        return process
    except (psutil.Error, KeyError):
        return None


def configured_comfy_process():
    """Find a ComfyUI process only when it owns our port and matches our install."""
    cfg = config()
    root = comfy_root()
    expected_python = os.path.normcase(str(Path(cfg["python"]).resolve()))
    expected_root = os.path.normcase(str(root))
    expected_entry = root / "main.py"
    if cfg.get("profile") == "h3":
        expected_entry = BASE.parent / "run_h3_cuda130.py"

    try:
        listeners = [
            connection for connection in psutil.net_connections(kind="inet")
            if connection.status == psutil.CONN_LISTEN and connection.pid
            and connection.laddr and connection.laddr.port == int(cfg["comfy_port"])
        ]
    except (psutil.Error, OSError, ValueError):
        return None

    for connection in listeners:
        try:
            process = psutil.Process(connection.pid)
            command = process.cmdline()
            if os.path.normcase(str(Path(process.exe()).resolve())) != expected_python:
                continue
            if os.path.normcase(str(Path(process.cwd()).resolve())) != expected_root:
                continue

            script = next((arg for arg in command[1:] if arg.lower().endswith((".py", ".pyw"))), None)
            if not script:
                continue
            script_path = Path(script)
            if not script_path.is_absolute():
                script_path = Path(process.cwd()) / script_path
            if os.path.normcase(str(script_path.resolve())) != os.path.normcase(str(expected_entry.resolve())):
                continue

            port = None
            for index, arg in enumerate(command):
                if arg == "--port" and index + 1 < len(command):
                    port = command[index + 1]
                    break
                if arg.startswith("--port="):
                    port = arg.partition("=")[2]
                    break
            if str(port) != str(cfg["comfy_port"]):
                continue
            return process
        except (psutil.Error, OSError, ValueError):
            continue
    return None


def get_local(path, timeout=1):
    request = urllib.request.Request(comfy_url() + path, headers={"Accept": "application/json"})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout) as response:
        return json.load(response)


def require_stopped():
    with STATE_LOCK:
        if SERVICE["online"] or owned_process():
            raise ValueError("请先停止 ComfyUI 服务，再执行此操作。")
    # Refresh at the mutation boundary rather than trusting the polling cache.
    try:
        if isinstance(get_local("/system_stats"), dict):
            raise ValueError("ComfyUI 正在运行，请先停止服务。")
    except (urllib.error.URLError, TimeoutError, OSError):
        pass


def require_idle():
    with STATE_LOCK:
        if any(job["status"] in ("queued", "running") for job in JOBS.values()):
            raise ValueError("请等待当前操作完成后再修改设置或模型名称。")


def log_job(job, message):
    with STATE_LOCK:
        job["log"].append(str(message))
        job["log"] = job["log"][-120:]
    op_log = DATA / "operations.log"
    with LOG_LOCK:
        try:
            if op_log.exists() and op_log.stat().st_size > 1024 * 1024:
                backup = DATA / "operations.log.1"
                op_log.replace(backup)
        except OSError:
            pass
        with op_log.open("a", encoding="utf-8") as stream:
            stream.write(f'{time.strftime("%Y-%m-%d %H:%M:%S")} [{job["title"]}] {message}\n')


def submit(title, function, group="mutation"):
    with STATE_LOCK:
        if EXIT_STATE["phase"] != "running":
            raise ValueError("启动器正在关闭，请稍候。")
        # Allow independent readonly tasks while preventing conflicting writes or duplicate runs.
        for active in JOBS.values():
            if active["status"] not in ("queued", "running"):
                continue
            active_group = active.get("group", "mutation")
            if active["title"] == title:
                raise ValueError(f'正在执行「{active["title"]}」，请等待完成。')
            if group == "mutation" and active_group == "mutation":
                raise ValueError(f'正在执行「{active["title"]}」，请等待完成。')
            if group == "service" and active_group == "service":
                raise ValueError(f'正在执行「{active["title"]}」，请等待完成。')
            if group == "mutation" and active_group == "service" and title != "导入模型":
                raise ValueError(f'正在执行「{active["title"]}」，请等待完成。')
            if group == "service" and active_group == "mutation" and active["title"] != "导入模型":
                raise ValueError(f'正在执行「{active["title"]}」，请等待完成。')
        job = {
            "id": uuid.uuid4().hex,
            "title": title,
            "group": group,
            "status": "queued",
            "log": [],
            "result": None,
            "created": time.time(),
            "finished": None,
        }
        JOBS[job["id"]] = job
        for key in list(JOBS)[:-30]:
            del JOBS[key]

    def worker():
        with STATE_LOCK:
            job["status"] = "running"
        try:
            result = function(job)
            with STATE_LOCK:
                job["result"] = result
                job["finished"] = time.time()
                job["status"] = "success"
            log_job(job, "完成")
        except Exception as exc:
            with STATE_LOCK:
                job["error"] = str(exc)
                job["finished"] = time.time()
                job["status"] = "error"
            log_job(job, str(exc))
            if EXIT_STATE["phase"] == "running":
                logging.exception("Operation failed: %s", title)

    EXECUTOR.submit(worker)
    return {"job_id": job["id"]}


def start_service(job):
    global OWNED
    cfg = config()
    try:
        stats = get_local("/system_stats")
        if isinstance(stats, dict) and "system" in stats:
            return {"url": comfy_url(), "already_running": True}
    except (OSError, ValueError, urllib.error.URLError):
        pass
    if owned_process():
        raise ValueError("ComfyUI 已在启动，请查看运行日志。")
    root, python = comfy_root(), Path(cfg["python"])
    if not (root / "main.py").is_file() or not python.is_file():
        raise ValueError("未找到 ComfyUI 或 Python，请在设置中检查路径。")
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", cfg["comfy_port"])) == 0:
            raise ValueError(f'端口 {cfg["comfy_port"]} 已被其他服务占用。')
    if cfg["profile"] == "h3":
        entry = BASE.parent / "run_h3_cuda130.py"
        if not entry.is_file() or root != Path(DEFAULT["comfy_root"]).resolve():
            raise ValueError("H3 模式仅用于当前已有的 H3 运行环境。")
    else:
        entry = root / "main.py"
    command = [
        str(python), "-u", str(entry), "--listen", "127.0.0.1",
        "--port", str(cfg["comfy_port"]), "--disable-auto-launch",
    ]
    if cfg["lowvram"]:
        command.append("--lowvram")
    log_job(job, "启动：" + subprocess.list2cmdline(command))
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    with STATE_LOCK:
        if EXIT_STATE["phase"] != "running":
            raise ValueError("启动器正在关闭，已取消启动。")
        with (DATA / "comfyui.log").open("w", encoding="utf-8") as stream:
            process = subprocess.Popen(
                command, cwd=root, env=env, stdout=stream, stderr=subprocess.STDOUT, creationflags=NO_WINDOW
            )
        info = psutil.Process(process.pid)
        OWNED = {"pid": process.pid, "created": info.create_time(), "command": info.cmdline()}
        write_json(DATA / "managed.json", OWNED)
    deadline = time.monotonic() + 240
    while time.monotonic() < deadline:
        if EXIT_STATE["phase"] != "running":
            raise ValueError("启动器正在关闭，已取消启动。")
        if process.poll() is not None:
            tail = (DATA / "comfyui.log").read_text(encoding="utf-8", errors="replace")[-4000:]
            raise ValueError(f"启动退出，返回码 {process.returncode}。\n{tail}")
        try:
            if "system" in get_local("/system_stats"):
                log_job(job, f"服务已就绪：{comfy_url()}")
                return {"url": comfy_url(), "pid": process.pid}
        except (OSError, ValueError, urllib.error.URLError):
            pass
        time.sleep(1)
    raise ValueError("启动超过 4 分钟，进程仍保留。请查看运行日志，必要时点击强制停止服务。")


def stop_service(job):
    global OWNED
    process = owned_process()
    launcher_owned = process is not None
    if process is None:
        process = configured_comfy_process()
    if process is None:
        raise ValueError("无法安全识别当前服务进程。请确认设置中的 ComfyUI 路径、Python 和端口与启动方式一致。")
    queue = None
    try:
        queue = get_local("/queue")
    except (OSError, ValueError, urllib.error.URLError):
        pass
    with STATE_LOCK:
        online = SERVICE.get("online", False)
    if queue is None and online:
        raise ValueError("暂时无法确认生成队列，请稍后重试停止服务。")
    if queue and (queue.get("queue_running") or queue.get("queue_pending")):
        raise ValueError("有生成任务正在执行或排队，请在节点界面完成或取消任务后再停止。")
    terminate_comfy(process)
    with STATE_LOCK:
        OWNED = None
        write_json(DATA / "managed.json", None)
    log_job(job, "已停止 ComfyUI 进程。" if launcher_owned else "已停止从当前 ComfyUI 安装识别的本地进程。")
    return {"stopped": True}


def terminate_comfy(process):
    """Stop only a process already verified as this installation's ComfyUI."""
    try:
        children = process.children(recursive=True)
    except psutil.NoSuchProcess:
        return
    for child in children:
        try:
            child.terminate()
        except psutil.NoSuchProcess:
            pass
    try:
        process.terminate()
    except psutil.NoSuchProcess:
        pass
    _, alive = psutil.wait_procs([process, *children], timeout=8)
    for remaining in alive:
        try:
            remaining.kill()
        except psutil.NoSuchProcess:
            pass
    if alive and psutil.wait_procs(alive, timeout=3)[1]:
        raise ValueError("ComfyUI 尚未完全退出，请稍后重试关闭。")


def shutdown_launcher(body):
    """Explicitly confirmed exit; page refreshes never call this operation."""
    global OWNED, SERVICE
    if body.get("confirmed") is not True:
        raise ValueError("请先确认关闭启动器、工作台和终端。")
    with EXIT_LOCK:
        if EXIT_STATE["phase"] == "closed":
            return dict(EXIT_STATE)
        with STATE_LOCK:
            blocking = next(
                (j for j in JOBS.values() if j["status"] in ("queued", "running") and j["title"] in BLOCKING_EXIT_JOBS),
                None,
            )
            if blocking:
                raise ValueError(f'正在执行「{blocking["title"]}」，请完成后再关闭启动器。')
            stopping = next(
                (j for j in JOBS.values() if j["status"] in ("queued", "running") and j["title"] == "停止 ComfyUI"),
                None,
            )
            EXIT_STATE["phase"] = "closing"
        try:
            # If the user just clicked Stop right before closing the window, let that stop finish briefly.
            if stopping is not None:
                deadline = time.monotonic() + 12
                while time.monotonic() < deadline:
                    with STATE_LOCK:
                        if stopping["status"] not in ("queued", "running"):
                            break
                    time.sleep(.15)
            process = owned_process() or configured_comfy_process()
            if process is None:
                try:
                    online = "system" in get_local("/system_stats")
                except (OSError, ValueError, urllib.error.URLError):
                    online = False
                if online:
                    raise ValueError("无法安全识别当前 ComfyUI 进程，已保留启动器。请先手动停止工作台服务。")
            if process is not None:
                # The exit confirmation explicitly covers interrupting generation.
                terminate_comfy(process)
            with STATE_LOCK:
                OWNED = None
                write_json(DATA / "managed.json", None)
            try:
                TERMINAL.stop(TERMINAL.session)
            except ValueError:
                pass
            if OUTPUT_GALLERY is not None:
                OUTPUT_GALLERY.close()
            with STATE_LOCK:
                SERVICE = {
                    "online": False, "state": "offline", "managed": False, "pid": None,
                    "queue_running": 0, "queue_pending": 0,
                }
                EXIT_STATE["phase"] = "closed"
                snapshot = dict(EXIT_STATE)
            write_json(DATA / "exit-state.json", snapshot)
            STOP_EVENT.set()
            return snapshot
        except Exception:
            with STATE_LOCK:
                EXIT_STATE["phase"] = "running"
            raise


def scan_models(job=None):
    global MODELS
    root = comfy_root() / "models"
    items, errors, categories = [], [], []
    if not root.is_dir():
        raise ValueError("模型目录不存在。")
    resolved_root = root.resolve()
    for category in sorted(root.iterdir()):
        if not category.is_dir() or category.name.startswith("."):
            continue
        categories.append(category.name)
        for directory, dirs, files in os.walk(category, followlinks=False):
            dirs[:] = [d for d in dirs if not d.startswith(".") and not (Path(directory) / d).is_symlink()]
            for name in files:
                file = Path(directory) / name
                if file.suffix.lower() not in EXTENSIONS:
                    continue
                try:
                    if not file.resolve().is_relative_to(resolved_root):
                        continue
                    stat = file.stat()
                    items.append({
                        "path": file.relative_to(root).as_posix(),
                        "name": name,
                        "category": category.name,
                        "bytes": stat.st_size,
                        "modified": stat.st_mtime,
                        "format": file.suffix[1:].upper(),
                    })
                except OSError as exc:
                    errors.append(f"{name}: {exc}")
    result = {
        "items": sorted(items, key=lambda x: (x["category"], x["name"].lower())),
        "categories": categories,
        "bytes": sum(item["bytes"] for item in items),
        "scanned_at": time.time(),
        "errors": errors,
    }
    with STATE_LOCK:
        MODELS = result
    if job:
        log_job(job, f'发现 {len(items)} 个模型文件，{result["bytes"] / 1024**3:.1f} GB。')
    return {"count": len(items), "bytes": result["bytes"]}


def import_model(job, body):
    source = Path(str(body.get("source", ""))).expanduser()
    if not source.is_absolute() or not source.is_file() or source.suffix.lower() not in EXTENSIONS:
        raise ValueError("请选择有效的模型文件，路径需要包含盘符。")
    root = comfy_root() / "models"
    category = str(body.get("category", ""))
    with STATE_LOCK:
        known_categories = list(MODELS["categories"])
    if category not in known_categories:
        raise ValueError("请选择已有的模型分类。")
    destination_dir = contained(root, category)
    target = destination_dir / source.name
    if target.exists():
        raise ValueError("同名模型已存在，请先重命名源文件或选择其他分类。")
    size = source.stat().st_size
    if shutil.disk_usage(destination_dir).free < size + 100 * 1024**2:
        raise ValueError("目标磁盘剩余空间不足。")
    temp = destination_dir / (source.name + "." + job["id"] + ".launcher-part")
    log_job(job, f"复制 {source.name} → {category}，{size / 1024**3:.2f} GB")
    try:
        # Exclusive creation avoids clobbering concurrent imports.
        with source.open("rb") as src, temp.open("xb") as dst:
            shutil.copyfileobj(src, dst, length=8 * 1024**2)
        shutil.copystat(source, temp)
        if os.name == "nt":
            os.rename(temp, target)  # Windows refuses an existing destination.
        else:
            os.link(temp, target)
            temp.unlink()
    finally:
        if temp.exists():
            temp.unlink()
    scan_models()
    return {"path": target.relative_to(root).as_posix()}


def rename_model(body):
    require_idle()
    require_stopped()
    root = comfy_root() / "models"
    source = contained(root, body.get("path"))
    name = str(body.get("name", "")).strip()
    if (
        not name or name in (".", "..")
        or any(c in name for c in '<>:"/\\|?*')
        or name.endswith((".", " "))
        or any(ord(c) < 32 for c in name)
    ):
        raise ValueError("文件名包含 Windows 不支持的字符。")
    reserved = {"CON", "PRN", "AUX", "NUL", *[f"COM{i}" for i in range(1, 10)], *[f"LPT{i}" for i in range(1, 10)]}
    if name.split(".")[0].upper() in reserved:
        raise ValueError("这是 Windows 保留的文件名。")
    target = source.with_name(name)
    if source.suffix.lower() not in EXTENSIONS or target.suffix.lower() != source.suffix.lower():
        raise ValueError("重命名时请保留模型扩展名。")
    case_only_rename = os.name == "nt" and source.name.lower() == name.lower() and source.name != name
    if target.exists() and not case_only_rename:
        raise ValueError("同名文件已存在。")
    if case_only_rename:
        intermediate = source.with_name(f"{source.name}.{uuid.uuid4().hex}.case-tmp")
        source.rename(intermediate)
        intermediate.rename(target)
    else:
        source.rename(target)
    scan_models()
    return {"path": target.relative_to(root).as_posix()}


def _find_git():
    candidates = [
        os.environ.get("COMFY_LAUNCHER_GIT"),
        shutil.which("git"),
        str(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "cmd" / "git.exe"),
        str(Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Git" / "cmd" / "git.exe"),
        str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Git" / "cmd" / "git.exe"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(candidate)
    raise ValueError("未找到 Git，请安装 Git 或将其加入系统 PATH。")


def git(repo, *args, timeout=50, check=True):
    executable = _find_git()
    return run(
        [executable, "-c", f"safe.directory={repo}", "-c", "core.quotepath=false", "-C", repo, *args],
        timeout=timeout,
        check=check,
    )


def node_path(name):
    base = comfy_root() / "custom_nodes"
    path = contained(base, name)
    if path.parent != base or not path.is_dir() or not (path / ".git").exists():
        raise ValueError("仅支持直接位于 custom_nodes 下的 Git 节点仓库。")
    return path


def _inspect_node(path):
    item = {"name": path.name, "git": (path / ".git").exists(), "requirements": (path / "requirements.txt").is_file()}
    if item["git"]:
        try:
            item.update({
                "commit": git(path, "rev-parse", "--short", "HEAD").stdout.strip(),
                "dirty": bool(git(path, "status", "--porcelain").stdout.strip()),
            })
            with STATE_LOCK:
                cached = dict(NODE_CACHE.get(path.name, {}))
            item.update(cached)
            saved = load_json(DATA / "node-backups" / (path.name + ".json"), None)
            if saved:
                item["rollback"] = saved
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            item["error"] = str(exc)
    return item


def list_nodes():
    base = comfy_root() / "custom_nodes"
    if not base.is_dir():
        return []
    resolved_base = base.resolve()
    candidates = [
        path for path in sorted(base.iterdir())
        if path.is_dir() and not path.name.startswith((".", "__")) and path.resolve().is_relative_to(resolved_base)
    ]
    if not candidates:
        return []
    workers = min(6, len(candidates))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(_inspect_node, candidates))


def check_node(job, name):
    path = node_path(name)
    log_job(job, f"获取 {name} 的远程版本…")
    git(path, "fetch", "--prune", timeout=120)
    upstream = git(path, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}").stdout.strip()
    ahead, behind = map(int, git(path, "rev-list", "--left-right", "--count", "HEAD...@{upstream}").stdout.split())
    data = {
        "ahead": ahead,
        "behind": behind,
        "upstream": upstream,
        "checked_at": time.time(),
        "target": git(path, "rev-parse", "@{upstream}").stdout.strip(),
        "changes": git(path, "log", "--oneline", "-8", "HEAD..@{upstream}").stdout.strip(),
    }
    with STATE_LOCK:
        NODE_CACHE[name] = data
    log_job(job, f"远程领先 {behind} 个提交，本地领先 {ahead} 个提交。")
    return data


def update_node(job, name):
    require_stopped()
    path = node_path(name)
    if git(path, "status", "--porcelain").stdout.strip():
        raise ValueError("仓库存在本地修改或未跟踪文件，请先处理后再更新。")
    with STATE_LOCK:
        checked = dict(NODE_CACHE.get(name) or {})
    if not checked or time.time() - checked["checked_at"] > 1800:
        raise ValueError("请先检查更新，并查看待更新提交。")
    if checked["ahead"] or not checked["behind"]:
        raise ValueError("当前无需更新，或本地分支已分叉，不能自动更新。")
    before = git(path, "rev-parse", "HEAD").stdout.strip()
    # Verify that the reviewed target remains a fast-forward of the current HEAD.
    git(path, "merge-base", "--is-ancestor", before, checked["target"])
    backup_dir = DATA / "node-backups"
    backup_dir.mkdir(exist_ok=True)
    previous = {"before": before, "after": checked["target"], "time": time.time()}
    write_json(backup_dir / (name + ".json"), previous)
    log_job(job, git(path, "merge", "--ff-only", checked["target"], timeout=90).stdout.strip())
    with STATE_LOCK:
        NODE_CACHE.pop(name, None)
    return previous


def rollback_node(job, name):
    require_stopped()
    path = node_path(name)
    saved = load_json(DATA / "node-backups" / (name + ".json"), None)
    if not saved or git(path, "rev-parse", "HEAD").stdout.strip() != saved["after"]:
        raise ValueError("当前版本已变化，无法使用上次更新记录回退。")
    if git(path, "status", "--porcelain").stdout.strip():
        raise ValueError("仓库存在本地修改，请先处理后再回退。")
    git(path, "reset", "--keep", saved["before"])
    (DATA / "node-backups" / (name + ".json")).unlink()
    with STATE_LOCK:
        NODE_CACHE.pop(name, None)
    log_job(job, "已回到更新前提交 " + saved["before"][:8])
    return {"commit": saved["before"]}


PROBE = r'''
import importlib.metadata as m, json, sys, pathlib, platform
if sys.argv[3]: sys.path.insert(0,sys.argv[3])
from packaging.requirements import Requirement
root=pathlib.Path(sys.argv[1]); installed={}
for d in m.distributions():
 if d.metadata['Name']: installed.setdefault(d.metadata['Name'].lower().replace('_','-'),d.version)
checks=[]; repair=[]; protected=set(json.loads(sys.argv[2]))
for raw in (root/'requirements.txt').read_text(encoding='utf-8').splitlines():
 line=raw.strip()
 if not line or line.startswith('#') or line.startswith('-'): continue
 if not line.startswith(('http://','https://','git+')):
  line=line.split(' #',1)[0].strip()
 if not line: continue
 try:
  req=Requirement(line)
  if req.marker and not req.marker.evaluate(): continue
  name=req.name.lower().replace('_','-'); version=installed.get(name)
  ok=version is not None and (not req.specifier or req.specifier.contains(version,prereleases=True))
  checks.append({'name':req.name,'required':str(req.specifier) or '已安装','installed':version,'ok':ok,'protected':name in protected})
  if not ok and name not in protected: repair.append(str(req))
 except Exception as e: checks.append({'name':line,'ok':False,'error':str(e),'protected':True})
gpu={}
try:
 import torch
 gpu={'torch':torch.__version__,'cuda':torch.version.cuda,'available':torch.cuda.is_available(),'device':torch.cuda.get_device_name(0) if torch.cuda.is_available() else None}
except Exception as e: gpu={'available':False,'error':str(e)}
print('LAUNCHER_JSON='+json.dumps({'python':platform.python_version(),'executable':sys.executable,'checks':checks,'repair':repair,'gpu':gpu,'protected_versions':{n:v for n,v in installed.items() if n in protected},'fingerprint':installed},ensure_ascii=False))
'''


def diagnose(job):
    global DIAGNOSIS
    cfg = config()
    overlay = str(BASE.parent / "H3_Runtime_CUDA130" / "site-packages") if cfg["profile"] == "h3" else ""
    result = run([cfg["python"], "-c", PROBE, cfg["comfy_root"], json.dumps(sorted(PROTECTED)), overlay], timeout=100)
    data = next(
        (json.loads(line[len("LAUNCHER_JSON="):]) for line in result.stdout.splitlines() if line.startswith("LAUNCHER_JSON=")),
        None,
    )
    if not data:
        raise ValueError("依赖检测没有返回结果：" + result.stdout[-2000:])
    log_job(job, f'Python {data["python"]}，{len(data["checks"])} 项依赖已检查。')
    if overlay:
        pip_command = [
            cfg["python"], "-c",
            "import sys,runpy;sys.path.insert(0,sys.argv[1]);sys.argv=['pip','check'];runpy.run_module('pip',run_name='__main__')",
            overlay,
        ]
    else:
        pip_command = [cfg["python"], "-m", "pip", "check"]
    pip = run(pip_command, timeout=90, check=False)
    if pip.returncode not in (0, 1):
        raise ValueError("pip 检查未完成：" + (pip.stderr or pip.stdout)[-2000:])
    data["pip_ok"] = pip.returncode == 0
    data["pip_output"] = (pip.stdout + pip.stderr).strip()[-12000:]
    data["checked_at"] = time.time()
    data["config"] = {k: cfg[k] for k in ("python", "comfy_root", "profile")}
    data["healthy"] = all(c["ok"] for c in data["checks"]) and data["gpu"].get("available", False) and data["pip_ok"]
    with STATE_LOCK:
        DIAGNOSIS = data
    write_json(DATA / "diagnosis.json", data)
    return data


def build_repair_plan(job):
    require_stopped()
    if config()["profile"] != "standard":
        raise ValueError("H3 独立运行环境支持检测。自动依赖修复请先在设置中切换到默认 Python 环境。")
    diagnosis = diagnose(job)
    if not diagnosis["repair"]:
        return {"changes": [], "message": "核心依赖没有可自动修复项。CUDA 或节点冲突可在检测报告中查看。"}
    plan_id = uuid.uuid4().hex
    folder = DATA / "repair-plans" / plan_id
    folder.mkdir(parents=True)
    constraints = folder / "protected.txt"
    constraints.write_text("\n".join(f"{n}=={v}" for n, v in diagnosis["protected_versions"].items()), encoding="utf-8")
    report = folder / "report.json"
    command = [
        config()["python"], "-m", "pip", "install", "--dry-run", "--report", report,
        "--constraint", constraints, "--disable-pip-version-check", *diagnosis["repair"],
    ]
    log_job(job, "解析待修复依赖，不改变当前环境…")
    result = run(command, timeout=300)
    log_job(job, result.stdout[-5000:])
    resolved = json.loads(report.read_text(encoding="utf-8"))
    changes = []
    for item in resolved.get("install", []):
        name, version = item["metadata"]["name"], item["metadata"]["version"]
        normalized = name.lower().replace("_", "-")
        if normalized in PROTECTED or normalized.startswith("nvidia-"):
            raise ValueError(f"方案涉及 GPU 或二进制基础组件 {name}，已停止自动修复。")
        changes.append({
            "name": name,
            "version": version,
            "previous": diagnosis["fingerprint"].get(normalized),
            "url": item.get("download_info", {}).get("url", ""),
        })
    plan = {
        "id": plan_id,
        "changes": changes,
        "created": time.time(),
        "fingerprint": diagnosis["fingerprint"],
        "config": diagnosis["config"],
        "folder": str(folder),
    }
    with STATE_LOCK:
        REPAIR_PLANS[plan_id] = plan
    write_json(folder / "plan.json", plan)
    return {k: v for k, v in plan.items() if k not in ("fingerprint", "folder")}


def apply_repair(job, plan_id):
    require_stopped()
    with STATE_LOCK:
        plan = dict(REPAIR_PLANS.get(plan_id) or {})
    if not plan or time.time() - plan["created"] > 1800 or not plan["changes"]:
        raise ValueError("修复方案已过期，请重新生成。")
    current = diagnose(job)
    if current["fingerprint"] != plan["fingerprint"] or current["config"] != plan["config"]:
        raise ValueError("环境已变化，请重新生成修复方案。")
    folder = Path(plan["folder"])
    frozen = run([config()["python"], "-m", "pip", "freeze"], timeout=60)
    (folder / "before-freeze.txt").write_text(frozen.stdout, encoding="utf-8")
    # The report contains the complete resolved dependency set. Install that exact
    # set with no second dependency resolution that could change the reviewed plan.
    packages = [f'{c["name"]}=={c["version"]}' for c in plan["changes"]]
    log_job(job, "保存依赖清单，安装已确认的版本：" + ", ".join(packages))
    result = run(
        [config()["python"], "-m", "pip", "install", "--no-deps", "--disable-pip-version-check", *packages],
        timeout=600,
    )
    log_job(job, result.stdout[-8000:])
    with STATE_LOCK:
        REPAIR_PLANS.pop(plan_id, None)
    return diagnose(job)


def reveal(body):
    account = desktop_account()
    if not account["available"]:
        raise ValueError("启动器正在受限账户下运行，无法打开你的桌面目录。请从 Windows 双击「ComfyUI 启动器」重新启动。")
    kind = body.get("kind")
    explorer = str(Path(os.environ.get("WINDIR", r"C:\Windows")) / "explorer.exe")
    if kind == "model":
        path = contained(comfy_root() / "models", body.get("path"))
        arguments = ["/select,", str(path)]
    else:
        folders = {
            "models": comfy_root() / "models",
            "output": comfy_root() / "output",
            "workflows": comfy_root() / "user" / "default" / "workflows",
            "logs": DATA,
            "nodes": comfy_root() / "custom_nodes",
        }
        if kind not in folders or not folders[kind].is_dir():
            raise ValueError("目录不存在。")
        arguments = [str(folders[kind])]
    # ShellExecute on a directory can fail with access denied in restricted
    # launch contexts. Invoke Explorer directly for folders as well as files.
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 1  # SW_SHOWNORMAL: the target folder is an interactive window.
    subprocess.Popen([explorer, *arguments], startupinfo=startup)
    return {"opened": True}


def pick_model():
    script = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$d = New-Object System.Windows.Forms.OpenFileDialog; "
        "$d.Title = '选择要导入的模型'; "
        "$d.Filter = 'Model files|*.safetensors;*.gguf;*.ckpt;*.pt;*.pt2;*.pth;*.bin;*.onnx;*.sft;*.pkl|All files|*.*'; "
        "if ($d.ShowDialog() -eq 'OK') { Write-Output $d.FileName }"
    )
    result = run(["powershell.exe", "-NoProfile", "-STA", "-WindowStyle", "Hidden", "-Command", script], timeout=180)
    return {"path": result.stdout.strip().lstrip("\ufeff")}


def webview_cache_stats():
    root = DATA / "webview"
    if not root.is_dir():
        return {"bytes": 0, "files": 0}
    total_bytes, files = 0, 0
    for directory, _, names in os.walk(root):
        for name in names:
            try:
                total_bytes += (Path(directory) / name).stat().st_size
                files += 1
            except OSError:
                pass
    return {"bytes": total_bytes, "files": files}


def clear_webview_cache():
    """Remove regenerable WebView2 HTTP/GPU/code cache files; skip locked files cleanly."""
    profile_dir = DATA / "webview" / "EBWebView" / "Default"
    targets = [
        profile_dir / "Cache",
        profile_dir / "Code Cache",
        profile_dir / "GPUCache",
        profile_dir / "DawnCache",
        profile_dir / "GrShaderCache",
        DATA / "webview" / "EBWebView" / "GrShaderCache",
        DATA / "webview" / "EBWebView" / "ShaderCache",
    ]
    freed, removed, skipped = 0, 0, 0
    for target in targets:
        if not target.is_dir():
            continue
        for directory, dirs, names in os.walk(target, topdown=False):
            for name in names:
                file = Path(directory) / name
                try:
                    file_size = file.stat().st_size
                    file.unlink()
                    freed += file_size
                    removed += 1
                except OSError:
                    skipped += 1
            for sub in dirs:
                try:
                    (Path(directory) / sub).rmdir()
                except OSError:
                    pass
    stats = webview_cache_stats()
    return {"freed_bytes": freed, "removed_files": removed, "skipped_files": skipped, "remaining_bytes": stats["bytes"]}


def read_comfy_logs(since=None):
    logfile = DATA / "comfyui.log"
    if not logfile.exists():
        return {"text": "", "size": 0, "offset": 0, "reset": False}
    file_size = logfile.stat().st_size
    reset = False
    if since is None:
        start = max(0, file_size - 48000)
        reset = True
    else:
        if since < 0 or since > file_size:
            start = max(0, file_size - 48000)
            reset = True
        elif file_size - since > 128000:
            start = file_size - 128000
            reset = True
        else:
            start = since
    with logfile.open("rb") as stream:
        stream.seek(start)
        raw = stream.read(file_size - start)
    text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")
    return {"text": text, "size": file_size, "offset": start, "reset": reset}


def update_config(body):
    global DIAGNOSIS
    require_idle()
    require_stopped()
    cfg = config()
    previous_root = comfy_root()
    root, python = Path(str(body.get("comfy_root", cfg["comfy_root"]))), Path(str(body.get("python", cfg["python"])))
    if not root.is_absolute() or not (root / "main.py").is_file() or not python.is_absolute() or not python.is_file():
        raise ValueError("请提供有效的 ComfyUI 目录与 Python 可执行文件的绝对路径。")
    port = int(body.get("comfy_port", cfg["comfy_port"]))
    if port < 1024 or port > 65535 or port in (PORT, GALLERY_PORT):
        raise ValueError(f"端口需要在 1024–65535 之间，且不能与启动器（{PORT}）或手机预览（{GALLERY_PORT}）端口冲突。")
    profile = body.get("profile", cfg["profile"])
    if profile not in ("standard", "h3"):
        raise ValueError("未知启动模式。")
    cfg.update(
        comfy_root=str(root.resolve()),
        python=str(python.resolve()),
        comfy_port=port,
        profile=profile,
        lowvram=bool(body.get("lowvram", cfg["lowvram"])),
        open_editor=bool(body.get("open_editor", cfg["open_editor"])),
    )
    with CONFIG_LOCK:
        CONFIG.update(cfg)
        write_json(DATA / "config.json", CONFIG)
    with STATE_LOCK:
        NODE_CACHE.clear()
        REPAIR_PLANS.clear()
        DIAGNOSIS = None
    if OUTPUT_GALLERY is not None and comfy_root() != previous_root:
        OUTPUT_GALLERY.set_root(comfy_root() / "output")
    scan_models()
    return cfg


def monitor():
    global GPU, SERVICE
    history = []
    while not STOP_EVENT.is_set():
        cycle_start = time.monotonic()
        try:
            result = run(
                [
                    "nvidia-smi",
                    "--query-gpu=index,name,memory.total,memory.used,temperature.gpu,utilization.gpu,power.draw,driver_version",
                    "--format=csv,noheader,nounits",
                ],
                timeout=5,
            )
            devices = []
            for row in csv.reader(io.StringIO(result.stdout)):
                if len(row) < 8:
                    continue

                def number(value):
                    try:
                        return float(value.strip())
                    except ValueError:
                        return None

                devices.append(dict(zip(
                    ("index", "name", "total_mb", "used_mb", "temperature", "utilization", "power_w", "driver"),
                    [row[0].strip(), row[1].strip(), *[number(v) for v in row[2:7]], row[7].strip()],
                )))
            if devices:
                history.append({
                    "time": time.time(),
                    "used_mb": devices[0]["used_mb"],
                    "utilization": devices[0]["utilization"],
                    "per_device": [d["used_mb"] for d in devices],
                })
                history = history[-60:]
            with STATE_LOCK:
                GPU = {"available": bool(devices), "devices": devices, "history": list(history), "updated_at": time.time()}
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            with STATE_LOCK:
                GPU = {"available": False, "devices": [], "history": list(history), "error": str(exc)}
        process = owned_process()
        state = {
            "online": False,
            "managed": process is not None,
            "stoppable": process is not None,
            "state": "starting" if process else "offline",
            "pid": process.pid if process else None,
            "queue_running": 0,
            "queue_pending": 0,
        }
        try:
            stats = get_local("/system_stats")
            if "system" in stats:
                state.update(online=True, state="running", stats=stats)
                if process is None:
                    process = configured_comfy_process()
                    state.update(stoppable=process is not None, pid=process.pid if process else None)
                try:
                    queue = get_local("/queue")
                    state.update(
                        queue_running=len(queue.get("queue_running", [])),
                        queue_pending=len(queue.get("queue_pending", [])),
                    )
                except (OSError, ValueError, urllib.error.URLError):
                    state["queue_unknown"] = True
        except (OSError, ValueError, urllib.error.URLError):
            pass
        if STOP_EVENT.is_set():
            return
        with STATE_LOCK:
            SERVICE = state
        STOP_EVENT.wait(max(.1, 2 - (time.monotonic() - cycle_start)))


class LauncherHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        # Windows SO_REUSEADDR permits multiple active listeners on one port.
        # A launcher must have exactly one owner so all requests reach one state.
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class Handler(BaseHTTPRequestHandler):
    server_version = "ComfyLauncher/1.0"

    def log_message(self, fmt, *args):
        # Suppress repetitive 200 polling requests to prevent unbounded log growth.
        path = urllib.parse.urlsplit(getattr(self, "path", "")).path
        status = str(args[1]) if len(args) > 1 else ""
        if path in QUIET_ACCESS_PATHS and status == "200":
            return
        logging.info("%s %s", self.address_string(), fmt % args)

    def valid_host(self):
        return self.headers.get("Host") in (f"127.0.0.1:{PORT}", f"localhost:{PORT}")

    def send(self, value, status=200):
        data = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self.valid_host():
            return self.send({"error": "无效的本地地址"}, 403)
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        try:
            if path == "/api/bootstrap":
                return self.send({
                    "token": TOKEN,
                    "config": config(),
                    "editor_url": comfy_url(),
                    "gallery_url": gallery_url(),
                    "version": "1.0.0",
                    "pid": os.getpid(),
                    "desktop_account": desktop_account(),
                    "instance": INSTANCE,
                })
            if path == "/api/status":
                with STATE_LOCK:
                    jobs_snapshot = [{**j, "log": list(j["log"])} for j in JOBS.values()]
                    data = {
                        "gpu": GPU,
                        "service": dict(SERVICE),
                        "models": {k: v for k, v in MODELS.items() if k != "items"},
                        "model_count": len(MODELS["items"]),
                        "jobs": jobs_snapshot,
                        "environment": None if DIAGNOSIS is None else {
                            "healthy": DIAGNOSIS["healthy"],
                            "checked_at": DIAGNOSIS["checked_at"],
                            "gpu": DIAGNOSIS["gpu"],
                        },
                    }
                return self.send(data)
            if path == "/api/models":
                with STATE_LOCK:
                    models_snapshot = dict(MODELS)
                return self.send(models_snapshot)
            if path == "/api/nodes":
                return self.send({"items": list_nodes()})
            if path == "/api/diagnosis":
                with STATE_LOCK:
                    diagnosis_snapshot = DIAGNOSIS
                return self.send(diagnosis_snapshot)
            if path == "/api/gallery":
                if OUTPUT_GALLERY is None:
                    raise ValueError("手机预览模块暂不可用，请重新打开启动器。")
                return self.send(OUTPUT_GALLERY.admin())
            if path == "/api/cache":
                return self.send(webview_cache_stats())
            if path == "/api/exit-state":
                with STATE_LOCK:
                    return self.send(dict(EXIT_STATE))
            if path == "/api/logs":
                query = urllib.parse.parse_qs(parsed.query)
                since_raw = query.get("since", [None])[0]
                since = int(since_raw) if since_raw is not None and since_raw != "" else None
                return self.send(read_comfy_logs(since))
            if path.startswith("/api/"):
                return self.send({"error": "接口不存在"}, 404)
            filename = "index.html" if path == "/" else path.lstrip("/")
            file = contained(STATIC, filename)
            if file.is_dir():
                return self.send({"error": "文件不存在"}, 404)
            data = file.read_bytes()
            mime = {".js": "text/javascript", ".css": "text/css", ".html": "text/html"}.get(
                file.suffix, mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            )
            self.send_response(200)
            self.send_header("Content-Type", mime + ("; charset=utf-8" if mime.startswith("text/") else ""))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header(
                "Content-Security-Policy",
                f"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                f"connect-src 'self'; frame-src {comfy_url()} {gallery_url()}; "
                f"frame-ancestors 'none'; object-src 'none'; base-uri 'self'",
            )
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)
        except (ValueError, OSError) as exc:
            self.send({"error": str(exc)}, 404)

    def do_POST(self):
        if not self.valid_host() or not secrets.compare_digest(self.headers.get("X-Launcher-Token", ""), TOKEN):
            return self.send({"error": "请从启动器界面执行操作。"}, 403)
        if self.headers.get("Origin") not in (URL, f"http://localhost:{PORT}"):
            return self.send({"error": "请求来源无效。"}, 403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 0 or length > 32768:
                raise ValueError("请求大小无效。")
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("请求格式无效。")
            path = urllib.parse.urlsplit(self.path).path
            routes = {
                "/api/start": lambda: submit("启动 ComfyUI", start_service, group="service"),
                "/api/stop": lambda: submit("停止 ComfyUI", stop_service, group="service"),
                "/api/terminal/start": lambda: TERMINAL.start(comfy_root(), config()["python"]),
                "/api/terminal/read": lambda: TERMINAL.snapshot(int(body.get("cursor", 0)), str(body.get("session", ""))),
                "/api/terminal/input": lambda: TERMINAL.execute(body.get("command"), str(body.get("session", ""))),
                "/api/terminal/interrupt": lambda: TERMINAL.interrupt(str(body.get("session", ""))),
                "/api/terminal/stop": lambda: TERMINAL.stop(str(body.get("session", ""))),
                "/api/models/scan": lambda: submit("扫描模型目录", scan_models, group="readonly"),
                "/api/models/import": lambda: submit("导入模型", lambda job: import_model(job, body), group="mutation"),
                "/api/models/rename": lambda: rename_model(body),
                "/api/pick-model": pick_model,
                "/api/nodes/check": lambda: submit("检查节点更新", lambda job: check_node(job, str(body.get("name", ""))), group="readonly"),
                "/api/nodes/update": lambda: submit("更新节点", lambda job: update_node(job, str(body.get("name", ""))), group="mutation"),
                "/api/nodes/rollback": lambda: submit("回退节点版本", lambda job: rollback_node(job, str(body.get("name", ""))), group="mutation"),
                "/api/diagnose": lambda: submit("检查运行环境", diagnose, group="readonly"),
                "/api/repair/plan": lambda: submit("生成修复方案", build_repair_plan, group="mutation"),
                "/api/repair/apply": lambda: submit("修复运行环境", lambda job: apply_repair(job, str(body.get("id", ""))), group="mutation"),
                "/api/reveal": lambda: reveal(body),
                "/api/config": lambda: update_config(body),
                "/api/gallery/settings": lambda: update_gallery(body),
                "/api/cache/clear": clear_webview_cache,
            }
            if path == "/api/editor":
                with STATE_LOCK:
                    online = SERVICE["online"]
                if not online:
                    raise ValueError("请先启动 ComfyUI，待服务就绪后打开节点界面。")
                return self.send({"ready": True, "url": comfy_url()})
            if path not in routes:
                if path == "/api/shutdown":
                    result = shutdown_launcher(body)
                    self.send(result)
                    threading.Timer(.3, self.server.shutdown).start()
                    return
                return self.send({"error": "接口不存在"}, 404)
            # Only check the exit phase under lock; do not hold EXIT_LOCK across long-running handlers.
            with STATE_LOCK:
                if EXIT_STATE["phase"] != "running":
                    raise ValueError("启动器正在关闭，请稍候。")
            return self.send(routes[path]())
        except (ValueError, OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
            self.send({"error": str(exc)}, 400)
        except Exception:
            logging.exception("Request failed")
            self.send({"error": "操作失败，请查看启动器日志。"}, 500)


def ensure_output_gallery():
    """Host LAN file browsing as a module of this launcher's backend."""
    global OUTPUT_GALLERY, GALLERY_SERVER
    if OUTPUT_GALLERY is not None:
        return True
    gallery = None
    try:
        gallery = Gallery(comfy_root() / "output", DATA, port=GALLERY_PORT, launcher_port=PORT)
        server = GalleryServer(("127.0.0.1", GALLERY_PORT), gallery, admin=True)
        gallery.start_watching()
        if gallery.settings["enabled"]:
            try:
                gallery.set_enabled(True, gallery.settings["host"])
            except ValueError as exc:
                gallery.error = str(exc)
        OUTPUT_GALLERY, GALLERY_SERVER = gallery, server
        threading.Thread(target=server.serve_forever, daemon=True).start()
        write_json(
            DATA / "gallery-process.json",
            {"pid": os.getpid(), "created": psutil.Process().create_time(), "port": GALLERY_PORT, "integrated": True},
        )
        return True
    except (OSError, ValueError):
        logging.exception("Could not initialize output browsing")
        if gallery is not None:
            gallery.close()
        return False


def update_gallery(body):
    if OUTPUT_GALLERY is None:
        raise ValueError("手机预览模块暂不可用，请重新打开启动器。")
    return OUTPUT_GALLERY.set_enabled(body.get("enabled") is True, body.get("host"))


def open_app(url):
    from desktop_host import open_desktop
    open_desktop(url, DATA)


def _initial_background_setup():
    try:
        ensure_output_gallery()
    except Exception:
        logging.exception("Initial gallery startup failed")
    try:
        scan_models()
    except Exception:
        logging.exception("Initial model scan failed")


def main():
    global PORT, GALLERY_PORT, URL
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8190)
    parser.add_argument("--gallery-port", type=int, default=8191)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--page", choices=("home", "editor", "terminal", "gallery"), default="home")
    args = parser.parse_args()
    PORT, GALLERY_PORT = args.port, args.gallery_port
    URL = f"http://127.0.0.1:{args.port}"
    log_handler = RotatingFileHandler(DATA / "launcher.log", maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
    logging.basicConfig(handlers=[log_handler], level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        server = LauncherHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        # Only reuse a verified launcher; never open an unrelated service.
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(URL + "/api/bootstrap", timeout=2) as response:
                existing = json.load(response)
            if existing.get("version") != "1.0.0" or "editor_url" not in existing:
                raise ValueError("端口被其他应用占用")
            if not args.no_browser:
                open_app(URL + "/#" + args.page)
            return
        except Exception:
            ctypes.windll.user32.MessageBoxW(None, f"端口 {PORT} 已被占用，请检查后重试。", "ComfyUI 启动器", 16)
            return
    write_json(DATA / "launcher-process.json", {"pid": os.getpid(), "created": psutil.Process().create_time(), "port": PORT})
    write_json(DATA / "exit-state.json", EXIT_STATE)
    # Start background initialization after binding so serve_forever responds immediately to double-launches.
    threading.Thread(target=_initial_background_setup, daemon=True).start()
    threading.Thread(target=monitor, daemon=True).start()
    if not args.no_browser:
        threading.Timer(.3, open_app, [URL + "/#" + args.page]).start()
    print(URL, flush=True)
    try:
        server.serve_forever()
    finally:
        STOP_EVENT.set()
        try:
            TERMINAL.stop(TERMINAL.session)
        except ValueError:
            pass
        if GALLERY_SERVER is not None:
            GALLERY_SERVER.shutdown()
            GALLERY_SERVER.server_close()
        if OUTPUT_GALLERY is not None:
            OUTPUT_GALLERY.close()
        server.server_close()
        EXECUTOR.shutdown(wait=True, cancel_futures=True)


if __name__ == "__main__":
    main()
