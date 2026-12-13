"""Apply DPI-aware 16:9 launch bounds and focus handling to the native launcher window."""
import ctypes
from ctypes import wintypes
import time

TITLE = "Comfy / 霓虹赛博启动器"
DEFAULT_SIZE = (1440, 810)


def launch_bounds(work_area, dpi=96):
    """Fit a centered 16:9 window inside the current monitor's work area."""
    left, top, right, bottom = work_area
    margin = max(8, round(16 * dpi / 96))
    desired_units = round(DEFAULT_SIZE[0] / 16 * dpi / 96)
    fitting_units = min(
        (right - left - margin * 2) // 16,
        (bottom - top - margin * 2) // 9,
    )
    units = max(1, min(desired_units, fitting_units))
    width, height = units * 16, units * 9
    return {
        "x": left + (right - left - width) // 2,
        "y": top + (bottom - top - height) // 2,
        "width": width,
        "height": height,
    }


class _MonitorInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


class _AppWindows:
    def __init__(self, browser=None):
        self.browser = browser
        self.previous_dpi = None
        self.api = ctypes.WinDLL("user32", use_last_error=True)
        signatures = {
            "GetWindowRect": ([wintypes.HWND, ctypes.POINTER(wintypes.RECT)], wintypes.BOOL),
            "IsIconic": ([wintypes.HWND], wintypes.BOOL),
            "IsZoomed": ([wintypes.HWND], wintypes.BOOL),
            "ShowWindow": ([wintypes.HWND, ctypes.c_int], wintypes.BOOL),
            "SetForegroundWindow": ([wintypes.HWND], wintypes.BOOL),
            "MonitorFromWindow": ([wintypes.HWND, wintypes.DWORD], wintypes.HANDLE),
            "GetMonitorInfoW": ([wintypes.HANDLE, ctypes.POINTER(_MonitorInfo)], wintypes.BOOL),
            "GetDpiForWindow": ([wintypes.HWND], wintypes.UINT),
            "SetThreadDpiAwarenessContext": ([ctypes.c_void_p], ctypes.c_void_p),
            "SetWindowPos": (
                [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT],
                wintypes.BOOL,
            ),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(self.api, name)
            function.argtypes, function.restype = arguments, result

    def __enter__(self):
        # Keep monitor bounds, DPI, and SetWindowPos in physical screen pixels.
        self.previous_dpi = self.api.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        return self

    def __exit__(self, *_):
        if self.previous_dpi:
            self.api.SetThreadDpiAwarenessContext(self.previous_dpi)

    def fit(self, handle, pid):
        if self.api.IsZoomed(handle) or self.api.IsIconic(handle):
            self.api.ShowWindow(handle, 9)  # SW_RESTORE: discard remembered maximization.
        monitor = self.api.MonitorFromWindow(handle, 2)  # MONITOR_DEFAULTTONEAREST
        info = _MonitorInfo()
        info.cbSize = ctypes.sizeof(info)
        if not self.api.GetMonitorInfoW(monitor, ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        work = [info.rcWork.left, info.rcWork.top, info.rcWork.right, info.rcWork.bottom]
        dpi = self.api.GetDpiForWindow(handle) or 96
        target = launch_bounds(work, dpi)
        actual = None
        for attempt in range(3):
            # Preserve stacking order and focus; only resize this newly opened window.
            if not self.api.SetWindowPos(
                handle, None, target["x"], target["y"], target["width"], target["height"], 0x0014
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            rect = wintypes.RECT()
            if not self.api.GetWindowRect(handle, ctypes.byref(rect)):
                raise ctypes.WinError(ctypes.get_last_error())
            actual = {
                "x": rect.left,
                "y": rect.top,
                "width": rect.right - rect.left,
                "height": rect.bottom - rect.top,
            }
            if actual == target:
                break
            if attempt < 2:
                time.sleep(0.06 * (attempt + 1))
        return {
            "window": int(handle),
            "pid": pid,
            "dpi": dpi,
            "work_area": work,
            "logical_default": list(DEFAULT_SIZE),
            "target": target,
            "actual": actual,
            "verified": actual == target,
            "checked_at": time.time(),
        }

    def bring_to_front(self, handle):
        if self.api.IsIconic(handle):
            self.api.ShowWindow(handle, 9)  # SW_RESTORE
        self.api.SetForegroundWindow(handle)
