"""Win64 SendInput + WindMouse/Bezier Human Kinematics + Safety Kill-Switch Controller."""

from __future__ import annotations

import ctypes
import math
import random
import sys
import time
from collections.abc import Callable, Mapping
from typing import Any

from .geometry import BoardGeometry, ClientRect, HitTarget, extract_entity_id

IS_WINDOWS: bool = sys.platform == "win32"
IS_64BIT: bool = ctypes.sizeof(ctypes.c_void_p) == 8

HEARTHSTONE_WINDOW_TITLES: tuple[str, ...] = (
    "炉石传说",
    "Hearthstone",
    "《爐石戰記》",
    "하스스톤",
)
HEARTHSTONE_WINDOW_CLASS: str = "UnityWndClass"

# Virtual-key codes & safety thresholds
VK_PAUSE: int = 0x13
VK_F12: int = 0x7B
CLUTCH_TOLERANCE_PX: float = 22.0

# Win32 SendInput constants
INPUT_MOUSE: int = 0
INPUT_KEYBOARD: int = 1
INPUT_HARDWARE: int = 2

MOUSEEVENTF_MOVE: int = 0x0001
MOUSEEVENTF_LEFTDOWN: int = 0x0002
MOUSEEVENTF_LEFTUP: int = 0x0004
MOUSEEVENTF_RIGHTDOWN: int = 0x0008
MOUSEEVENTF_RIGHTUP: int = 0x0010
MOUSEEVENTF_VIRTUALDESK: int = 0x4000
MOUSEEVENTF_ABSOLUTE: int = 0x8000

SM_XVIRTUALSCREEN: int = 76
SM_YVIRTUALSCREEN: int = 77
SM_CXVIRTUALSCREEN: int = 78
SM_CYVIRTUALSCREEN: int = 79


class SafetyAbort(Exception):
    """Raised immediately when an emergency hotkey, focus loss, or user mouse clutch triggers."""


# ----------------------------------------------------------------------
# Win64-Exact SendInput Structures (sizeof(INPUT) == 40 on 64-bit Windows)
# ----------------------------------------------------------------------

if IS_WINDOWS:
    from ctypes import wintypes

    ULONG_PTR = wintypes.WPARAM
    _DWORD = wintypes.DWORD
    _LONG = wintypes.LONG
    _WORD = wintypes.WORD
else:
    ULONG_PTR = ctypes.c_uint64 if IS_64BIT else ctypes.c_uint32
    _DWORD = ctypes.c_uint32
    _LONG = ctypes.c_int32
    _WORD = ctypes.c_uint16


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", _LONG),
        ("dy", _LONG),
        ("mouseData", _DWORD),
        ("dwFlags", _DWORD),
        ("time", _DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", _WORD),
        ("wScan", _WORD),
        ("dwFlags", _DWORD),
        ("time", _DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", _DWORD),
        ("wParamL", _WORD),
        ("wParamH", _WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [
        ("type", _DWORD),
        ("u", _INPUT_UNION),
    ]


if IS_WINDOWS and IS_64BIT:
    assert ctypes.sizeof(INPUT) == 40, (
        f"Win64 SendInput struct layout mismatch: sizeof(INPUT) == {ctypes.sizeof(INPUT)} != 40"
    )


if IS_WINDOWS:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)

    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    _user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    _user32.SendInput.restype = wintypes.UINT

    _user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    _user32.GetCursorPos.restype = wintypes.BOOL

    _user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    _user32.GetAsyncKeyState.restype = wintypes.SHORT

    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = wintypes.HWND

    _user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    _user32.FindWindowW.restype = wintypes.HWND

    _user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
    _user32.EnumWindows.restype = wintypes.BOOL

    _user32.IsWindow.argtypes = [wintypes.HWND]
    _user32.IsWindow.restype = wintypes.BOOL

    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.IsWindowVisible.restype = wintypes.BOOL

    _user32.IsIconic.argtypes = [wintypes.HWND]
    _user32.IsIconic.restype = wintypes.BOOL

    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int

    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int

    _user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetClientRect.restype = wintypes.BOOL

    _user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    _user32.ClientToScreen.restype = wintypes.BOOL

    _user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _user32.GetSystemMetrics.restype = ctypes.c_int


# ----------------------------------------------------------------------
# Window Discovery, DPI Awareness & Low-Level Win32 Helpers
# ----------------------------------------------------------------------


def init_dpi_awareness() -> bool:
    """Enable Per-Monitor DPI Awareness V2 on Windows so screen pixels are unscaled."""
    if not IS_WINDOWS:
        return False
    try:
        set_ctx = getattr(_user32, "SetProcessDpiAwarenessContext", None)
        if set_ctx is not None:
            set_ctx.argtypes = [ctypes.c_void_p]
            set_ctx.restype = wintypes.BOOL
            # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 == (DPI_AWARENESS_CONTEXT)-4
            if set_ctx(ctypes.c_void_p(-4)):
                return True
    except Exception:
        pass

    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        set_awareness = getattr(shcore, "SetProcessDpiAwareness", None)
        if set_awareness is not None:
            set_awareness.argtypes = [ctypes.c_int]
            set_awareness.restype = ctypes.c_long
            hr = set_awareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
            if hr in (0, -2147024891):  # S_OK or E_ACCESSDENIED (already set)
                return True
    except Exception:
        pass

    try:
        set_dpi_aware = getattr(_user32, "SetProcessDPIAware", None)
        if set_dpi_aware is not None:
            set_dpi_aware.argtypes = []
            set_dpi_aware.restype = wintypes.BOOL
            return bool(set_dpi_aware())
    except Exception:
        pass
    return False


def find_hearthstone_hwnd() -> int | None:
    """Locate the active Hearthstone Unity window handle across localized clients."""
    if not IS_WINDOWS:
        return None

    for title in HEARTHSTONE_WINDOW_TITLES:
        hwnd = _user32.FindWindowW(HEARTHSTONE_WINDOW_CLASS, title)
        if hwnd and _user32.IsWindow(hwnd) and _user32.IsWindowVisible(hwnd):
            return int(hwnd)

    matched: list[int] = []
    title_set = set(HEARTHSTONE_WINDOW_TITLES)

    def _enum_cb(hwnd: int, _lparam: int) -> bool:
        if not hwnd or not _user32.IsWindowVisible(hwnd):
            return True
        cls_buf = ctypes.create_unicode_buffer(64)
        if _user32.GetClassNameW(hwnd, cls_buf, 64) <= 0:
            return True
        if cls_buf.value != HEARTHSTONE_WINDOW_CLASS:
            return True
        txt_buf = ctypes.create_unicode_buffer(128)
        _user32.GetWindowTextW(hwnd, txt_buf, 128)
        if txt_buf.value.strip() in title_set:
            matched.append(int(hwnd))
            return False
        return True

    _user32.EnumWindows(_WNDENUMPROC(_enum_cb), 0)
    return matched[0] if matched else None


def get_hs_client_rect(hwnd: int) -> ClientRect | None:
    """Return Hearthstone's screen-space ``ClientRect`` for ``hwnd``, or ``None`` if invalid."""
    if not IS_WINDOWS or not isinstance(hwnd, int) or isinstance(hwnd, bool) or hwnd <= 0:
        return None

    hwnd_handle = wintypes.HWND(hwnd)
    if not _user32.IsWindow(hwnd_handle) or _user32.IsIconic(hwnd_handle):
        return None

    rc = wintypes.RECT()
    if not _user32.GetClientRect(hwnd_handle, ctypes.byref(rc)):
        return None

    width = int(rc.right - rc.left)
    height = int(rc.bottom - rc.top)
    if width <= 0 or height <= 0:
        return None

    origin = wintypes.POINT(0, 0)
    if not _user32.ClientToScreen(hwnd_handle, ctypes.byref(origin)):
        return None

    return ClientRect(
        x=int(origin.x),
        y=int(origin.y),
        width=width,
        height=height,
    )


def _win32_get_cursor_pos() -> tuple[int, int]:
    if not IS_WINDOWS:
        return (0, 0)
    pt = wintypes.POINT()
    if not _user32.GetCursorPos(ctypes.byref(pt)):
        return (0, 0)
    return (int(pt.x), int(pt.y))


def _win32_get_foreground_hwnd() -> int:
    if not IS_WINDOWS:
        return 0
    fg = _user32.GetForegroundWindow()
    return int(fg) if fg else 0


def _win32_get_async_key_state(vk: int) -> int:
    if not IS_WINDOWS:
        return 0
    return int(_user32.GetAsyncKeyState(vk))


def _win32_send_mouse_abs(sx: int, sy: int, extra_flags: int = 0) -> None:
    if not IS_WINDOWS:
        return
    vx = _user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = _user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = max(1, _user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
    vh = max(1, _user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))

    # Pixel-center mapping so Windows SendInput lands on exact integer (sx, sy)
    norm_x = max(0, min(65535, ((sx - vx) * 65536 + 32768) // vw))
    norm_y = max(0, min(65535, ((sy - vy) * 65536 + 32768) // vh))

    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.mi.dx = norm_x
    inp.mi.dy = norm_y
    inp.mi.mouseData = 0
    inp.mi.dwFlags = (
        MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK | extra_flags
    )
    inp.mi.time = 0
    inp.mi.dwExtraInfo = 0
    _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def _win32_send_mouse_button(flag: int) -> None:
    if not IS_WINDOWS:
        return
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.mi.dx = 0
    inp.mi.dy = 0
    inp.mi.mouseData = 0
    inp.mi.dwFlags = flag
    inp.mi.time = 0
    inp.mi.dwExtraInfo = 0
    _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


# ----------------------------------------------------------------------
# Triple-Layer Safety Kill-Switch Guards
# ----------------------------------------------------------------------


def check_safety_guards(
    hs_hwnd: int,
    expected_cursor: tuple[int, int] | None = None,
    *,
    clutch_tolerance_px: float = CLUTCH_TOLERANCE_PX,
    get_async_key_state: Callable[[int], int] = _win32_get_async_key_state,
    get_foreground_hwnd: Callable[[], int] = _win32_get_foreground_hwnd,
    get_cursor_pos: Callable[[], tuple[int, int]] = _win32_get_cursor_pos,
) -> None:
    """
    Enforce triple-layer live automation safety before/during every physical input:
      1. Emergency hotkey ``F12`` (0x7B) or ``VK_PAUSE`` (0x13),
      2. Strict foreground window check (``GetForegroundWindow() == hs_hwnd``),
      3. Physical user mouse-takeover clutch (``hypot(actual - expected) > 22.0 px``).
    """
    if (get_async_key_state(VK_F12) & 0x8000) or (get_async_key_state(VK_PAUSE) & 0x8000):
        raise SafetyAbort("Emergency kill-switch hotkey (F12 / Pause) pressed.")

    fg_hwnd = get_foreground_hwnd()
    if not hs_hwnd or fg_hwnd != hs_hwnd:
        raise SafetyAbort(
            f"Foreground window mismatch (foreground={fg_hwnd}, hearthstone={hs_hwnd})."
        )

    if expected_cursor is not None:
        ax, ay = get_cursor_pos()
        drift = math.hypot(float(ax - expected_cursor[0]), float(ay - expected_cursor[1]))
        if drift > clutch_tolerance_px:
            raise SafetyAbort(
                f"User mouse takeover clutch engaged (cursor drift {drift:.1f}px > {clutch_tolerance_px:.1f}px)."
            )


# ----------------------------------------------------------------------
# WindMouse / Cubic-Bezier / Minimum-Jerk Human Trajectory Generator
# ----------------------------------------------------------------------


def _sample_target_point(target: HitTarget, rng: random.Random) -> tuple[int, int]:
    """2D truncated Gaussian sampling strictly bounded inside ``(rx_safe, ry_safe)``."""
    rx = max(1, int(target.rx_safe))
    ry = max(1, int(target.ry_safe))

    dx = rng.gauss(0.0, float(rx) * 0.36)
    dy = rng.gauss(0.0, float(ry) * 0.36)
    norm_r = math.hypot(dx / float(rx), dy / float(ry))
    if norm_r > 0.85:
        scale = 0.85 / norm_r
        dx *= scale
        dy *= scale

    off_x = max(-rx, min(rx, round(dx)))
    off_y = max(-ry, min(ry, round(dy)))
    return target.sx + off_x, target.sy + off_y


def _minimum_jerk(tau: float) -> float:
    """Flash & Hogan minimum-jerk position profile ``10*tau^3 - 15*tau^4 + 6*tau^5``."""
    t2 = tau * tau
    t3 = t2 * tau
    return t3 * (10.0 - 15.0 * tau + 6.0 * t2)


def _cubic_bezier(
    s: float,
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
) -> tuple[float, float]:
    u = 1.0 - s
    u2 = u * u
    s2 = s * s
    b0 = u2 * u
    b1 = 3.0 * u2 * s
    b2 = 3.0 * u * s2
    b3 = s2 * s
    x = b0 * p0[0] + b1 * p1[0] + b2 * p2[0] + b3 * p3[0]
    y = b0 * p0[1] + b1 * p1[1] + b2 * p2[1] + b3 * p3[1]
    return x, y


def _build_submovement(
    p0: tuple[int, int],
    p3: tuple[int, int],
    duration: float,
    *,
    arc_ratio: float,
    skew: float,
    rng: random.Random,
) -> list[tuple[int, int, float]]:
    dx = float(p3[0] - p0[0])
    dy = float(p3[1] - p0[1])
    dist = math.hypot(dx, dy)

    n_steps = max(8, round(duration * 120.0))
    dt_step = duration / float(n_steps)

    if dist > 1e-3:
        nx = -dy / dist
        ny = dx / dist
    else:
        nx, ny = 0.0, 0.0

    arc_px = dist * arc_ratio
    p0f = (float(p0[0]), float(p0[1]))
    p3f = (float(p3[0]), float(p3[1]))
    p1f = (
        p0f[0] + 0.30 * dx + arc_px * nx,
        p0f[1] + 0.30 * dy + arc_px * ny,
    )
    p2f = (
        p0f[0] + 0.72 * dx + 0.75 * arc_px * nx,
        p0f[1] + 0.72 * dy + 0.75 * arc_px * ny,
    )

    # Smooth Ornstein-Uhlenbeck micro-turbulence damped by sin(pi*s)*sqrt(1-s)
    ou_x = 0.0
    ou_y = 0.0
    theta_decay = 0.88
    sigma = min(0.50, max(0.06, dist * 0.00075))

    points: list[tuple[int, int, float]] = []
    for k in range(1, n_steps + 1):
        tau = float(k) / float(n_steps)
        if k == n_steps:
            points.append((p3[0], p3[1], dt_step))
            break

        tau_warped = tau**skew
        s = _minimum_jerk(tau_warped)
        bx, by = _cubic_bezier(s, p0f, p1f, p2f, p3f)

        ou_x = theta_decay * ou_x + sigma * rng.gauss(0.0, 1.0)
        ou_y = theta_decay * ou_y + sigma * rng.gauss(0.0, 1.0)
        envelope = math.sin(math.pi * s) * math.sqrt(max(0.0, 1.0 - s))

        px = round(bx + envelope * ou_x)
        py = round(by + envelope * ou_y)
        points.append((px, py, dt_step))

    return points


def generate_human_trajectory(
    start: tuple[int, int],
    target: HitTarget,
    *,
    is_drag: bool = False,
    speed_scale: float = 1.0,
    rng: random.Random | None = None,
) -> list[tuple[int, int, float]]:
    """
    Generate a human-like ``[(sx, sy, dt), ...]`` mouse trajectory from ``start`` to ``target``:
      - 2D truncated Gaussian landing point inside ``(target.rx_safe, target.ry_safe)``,
      - Shannon Fitts's Law duration scaling ``MT = a + b * log2(D / W + 1)``,
      - Asymmetric minimum-jerk velocity profile ``s(tau) = 10*tau^3 - 15*tau^4 + 6*tau^5``,
      - Cubic Bezier forearm/wrist arc + boundary-damped WindMouse O-U micro-turbulence,
      - Natural ballistic overshoot + corrective micro-saccade (18% when ``D > 320px`` & not drag).
    """
    r = rng if rng is not None else random.Random()
    eff_speed = max(0.15, float(speed_scale))

    end_x, end_y = _sample_target_point(target, r)
    dx = float(end_x - start[0])
    dy = float(end_y - start[1])
    dist = math.hypot(dx, dy)

    w_eff = max(4.0, 2.0 * float(min(max(1, target.rx_safe), max(1, target.ry_safe))))
    fitts_id = math.log2(dist / w_eff + 1.0)
    a_coef, b_coef = (0.155, 0.098) if is_drag else (0.110, 0.085)
    tempo = max(0.90, min(1.12, math.exp(r.gauss(0.0, 0.045))))
    primary_dur = max(0.055, (a_coef + b_coef * fitts_id) * tempo) / eff_speed

    arc_sign = r.choice((-1.0, 1.0))
    arc_mag = r.uniform(0.045, 0.115) if is_drag else r.uniform(0.030, 0.095)
    skew = r.uniform(0.86, 0.96)

    do_overshoot = (not is_drag) and (dist > 320.0) and (r.random() < 0.18)
    if not do_overshoot:
        return _build_submovement(
            start,
            (end_x, end_y),
            primary_dur,
            arc_ratio=arc_sign * arc_mag,
            skew=skew,
            rng=r,
        )

    ux = dx / dist
    uy = dy / dist
    nx, ny = -uy, ux
    over_len = min(20.0, max(8.0, dist * r.uniform(0.018, 0.032)))
    lat_off = r.uniform(-3.5, 3.5)
    over_pt = (
        round(float(end_x) + ux * over_len + nx * lat_off),
        round(float(end_y) + uy * over_len + ny * lat_off),
    )

    ballistic = _build_submovement(
        start,
        over_pt,
        primary_dur,
        arc_ratio=arc_sign * arc_mag,
        skew=skew,
        rng=r,
    )
    corr_dur = r.uniform(0.070, 0.105) / eff_speed
    corrective = _build_submovement(
        over_pt,
        (end_x, end_y),
        corr_dur,
        arc_ratio=-0.025 * arc_sign,
        skew=0.92,
        rng=r,
    )
    return ballistic + corrective


# ----------------------------------------------------------------------
# Human-Like Hearthstone Action Controller
# ----------------------------------------------------------------------


def _field(obj: Any, *names: str, default: Any = None) -> Any:
    """Read the first matching attribute or dict key from ``obj``."""
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        for name in names:
            if name in obj and obj[name] is not None:
                return obj[name]
        return default
    for name in names:
        val = getattr(obj, name, None)
        if val is not None:
            return val
    return default


def _normalize_action_kind(raw: Any) -> str:
    if raw is None:
        return ""
    if hasattr(raw, "name") and isinstance(raw.name, str):
        raw = raw.name
    elif hasattr(raw, "value") and isinstance(raw.value, str):
        raw = raw.value
    return str(raw).strip().upper().replace("-", "_").replace(" ", "_")


class HumanController:
    """
    Executes Hearthstone gameplay gestures using realistic human motor trajectories,
    Hearthstone-specific Z-order/drag/click-then-click physics, and strict safety guards.

    When ``simulate=True``, zero Win32 input or cursor APIs are ever touched and sleeps
    are virtualized into ``simulated_elapsed`` for fast, deterministic verification.
    """

    def __init__(
        self,
        simulate: bool = False,
        speed_scale: float = 1.0,
        think_delay_range: tuple[float, float] = (0.35, 0.95),
        *,
        rect: ClientRect | None = None,
        hwnd: int | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self.simulate: bool = bool(simulate)
        self.speed_scale: float = max(0.15, float(speed_scale))
        self.think_delay_range: tuple[float, float] = (
            float(think_delay_range[0]),
            float(think_delay_range[1]),
        )
        self._fixed_rect: ClientRect | None = rect
        self._hwnd: int | None = hwnd
        self._rng: random.Random = rng if rng is not None else random.Random()

        self.action_log: list[str] = []
        self.event_trace: list[dict[str, Any]] = []
        self.simulated_elapsed: float = 0.0

        self._cursor: tuple[int, int] | None = None
        self._left_down: bool = False

        if self.simulate:
            default_rect = rect or ClientRect(0, 0, 1920, 1080)
            self._fixed_rect = default_rect
            self._cursor = default_rect.center
        else:
            init_dpi_awareness()

    # ------------------------------------------------------------------
    # Internal Geometry & Low-Level Physical / Simulated Primitives
    # ------------------------------------------------------------------

    def _resolve_live_hwnd(self) -> int:
        if (
            self._hwnd
            and IS_WINDOWS
            and _user32.IsWindow(wintypes.HWND(self._hwnd))
            and _user32.IsWindowVisible(wintypes.HWND(self._hwnd))
            and not _user32.IsIconic(wintypes.HWND(self._hwnd))
        ):
            return self._hwnd
        found = find_hearthstone_hwnd()
        if not found:
            raise SafetyAbort("Hearthstone window not found or minimized.")
        self._hwnd = found
        return found

    def get_geometry(self) -> BoardGeometry:
        if self.simulate:
            return BoardGeometry(self._fixed_rect or ClientRect(0, 0, 1920, 1080))
        if self._fixed_rect is not None and self._hwnd is None:
            return BoardGeometry(self._fixed_rect)
        hwnd = self._resolve_live_hwnd()
        rect = get_hs_client_rect(hwnd)
        if rect is None:
            raise SafetyAbort(f"Unable to read valid client rect for Hearthstone hwnd={hwnd}.")
        return BoardGeometry(rect)

    def _guard(self) -> int:
        if self.simulate:
            return 0
        hwnd = self._resolve_live_hwnd()
        check_safety_guards(hwnd, self._cursor)
        return hwnd

    def _dwell(self, seconds: float) -> None:
        dur = max(0.0, float(seconds))
        self.event_trace.append(
            {
                "type": "dwell",
                "duration": dur,
                "pos": self._cursor,
                "left_down": self._left_down,
            }
        )
        if self.simulate:
            self.simulated_elapsed += dur
            return

        # Slice live sleeps into <= 40ms chunks so F12 / Alt-Tab / mouse clutch react instantly
        remaining = dur
        while remaining > 0.0:
            self._guard()
            step = min(0.040, remaining)
            time.sleep(step)
            remaining -= step
        self._guard()

    def _ensure_cursor_origin(self, geo: BoardGeometry) -> tuple[int, int]:
        if self.simulate:
            if self._cursor is None:
                self._cursor = geo.rect.center
            return self._cursor
        hwnd = self._resolve_live_hwnd()
        # Before starting a fresh gesture, adopt current OS cursor as baseline before clutch locks in
        check_safety_guards(hwnd, expected_cursor=None)
        pos = _win32_get_cursor_pos()
        self._cursor = pos
        return pos

    def _move_to(self, target: HitTarget, *, is_drag: bool = False) -> tuple[int, int]:
        geo = self.get_geometry()
        start = self._cursor if (self._left_down and self._cursor is not None) else self._ensure_cursor_origin(geo)
        traj = generate_human_trajectory(
            start,
            target,
            is_drag=is_drag,
            speed_scale=self.speed_scale,
            rng=self._rng,
        )

        # Clamp trajectory strictly inside Hearthstone client rect (inset >= 4px)
        min_x = geo.rect.x + 4
        max_x = geo.rect.x + max(4, geo.rect.width - 4)
        min_y = geo.rect.y + 4
        max_y = geo.rect.y + max(4, geo.rect.height - 4)
        traj = [
            (max(min_x, min(max_x, px)), max(min_y, min(max_y, py)), dt)
            for px, py, dt in traj
        ]

        if self.simulate:
            total_dt = sum(pt[2] for pt in traj)
            end_pt = (traj[-1][0], traj[-1][1]) if traj else (target.sx, target.sy)
            self.simulated_elapsed += total_dt
            self._cursor = end_pt
            self.event_trace.append(
                {
                    "type": "move",
                    "target_label": target.label,
                    "start": start,
                    "end": end_pt,
                    "steps": len(traj),
                    "duration": total_dt,
                    "is_drag": is_drag,
                    "left_down": self._left_down,
                }
            )
            return end_pt

        # Deadline-driven pacing compensates for Windows 15.6ms timer quantization
        t_clock = time.perf_counter()
        cum_t = 0.0
        n_pts = len(traj)
        for idx_pt, (sx, sy, dt) in enumerate(traj):
            self._guard()
            cum_t += max(0.0, dt)
            now_t = time.perf_counter()
            wait_s = (t_clock + cum_t) - now_t
            # Skip intermediate sub-frames if OS timer overslept, always executing the final point
            if wait_s < -0.004 and idx_pt < n_pts - 1:
                continue
            if wait_s > 0.0:
                time.sleep(wait_s)
            self._guard()
            _win32_send_mouse_abs(sx, sy)
            self._cursor = (sx, sy)

        end_pt = self._cursor or (target.sx, target.sy)
        self.event_trace.append(
            {
                "type": "move",
                "target_label": target.label,
                "start": start,
                "end": end_pt,
                "steps": len(traj),
                "is_drag": is_drag,
                "left_down": self._left_down,
            }
        )
        return end_pt

    def _mouse_left_down(self) -> None:
        self._guard()
        if not self.simulate:
            _win32_send_mouse_button(MOUSEEVENTF_LEFTDOWN)
        self._left_down = True
        self.event_trace.append({"type": "left_down", "pos": self._cursor})

    def _mouse_left_up(self) -> None:
        if not self.simulate:
            # Release left button unconditionally if held so OS cursor never stays stuck down
            _win32_send_mouse_button(MOUSEEVENTF_LEFTUP)
        self._left_down = False
        self.event_trace.append({"type": "left_up", "pos": self._cursor})

    def _safe_release_if_held(self) -> None:
        if self._left_down:
            self._mouse_left_up()

    def _click_left(self, target: HitTarget) -> tuple[int, int]:
        pos = self._move_to(target, is_drag=False)
        self._dwell(self._rng.uniform(0.018, 0.042) / self.speed_scale)
        self._mouse_left_down()
        try:
            self._dwell(self._rng.uniform(0.048, 0.088) / self.speed_scale)
        finally:
            self._mouse_left_up()
        return pos

    def _click_right(self, target: HitTarget) -> tuple[int, int]:
        pos = self._move_to(target, is_drag=False)
        self._dwell(self._rng.uniform(0.018, 0.040) / self.speed_scale)
        self._guard()
        if not self.simulate:
            _win32_send_mouse_button(MOUSEEVENTF_RIGHTDOWN)
        self.event_trace.append({"type": "right_down", "pos": self._cursor})
        try:
            self._dwell(self._rng.uniform(0.045, 0.082) / self.speed_scale)
        finally:
            if not self.simulate:
                _win32_send_mouse_button(MOUSEEVENTF_RIGHTUP)
            self.event_trace.append({"type": "right_up", "pos": self._cursor})
        return pos

    def _drag_and_release(
        self,
        source: HitTarget,
        dest: HitTarget,
        *,
        release_dwell_range: tuple[float, float] = (0.070, 0.120),
        scale_release_dwell: bool = True,
    ) -> tuple[tuple[int, int], tuple[int, int], float]:
        src_pos = self._move_to(source, is_drag=False)
        self._dwell(self._rng.uniform(0.025, 0.055) / self.speed_scale)
        self._mouse_left_down()
        aborted_mid_drag = False
        try:
            self._dwell(self._rng.uniform(0.040, 0.070) / self.speed_scale)
            dst_pos = self._move_to(dest, is_drag=True)
            raw_dwell = self._rng.uniform(release_dwell_range[0], release_dwell_range[1])
            dwell_s = raw_dwell / self.speed_scale if scale_release_dwell else raw_dwell
            self._dwell(dwell_s)
        except SafetyAbort:
            aborted_mid_drag = True
            # Cancel card back to hand in-place via right-click BEFORE releasing LEFTUP!
            if not self.simulate and self._left_down:
                try:
                    hwnd = self._hwnd or find_hearthstone_hwnd()
                    if hwnd and _win32_get_foreground_hwnd() == hwnd:
                        _win32_send_mouse_button(MOUSEEVENTF_RIGHTDOWN)
                        time.sleep(0.025)
                        _win32_send_mouse_button(MOUSEEVENTF_RIGHTUP)
                        time.sleep(0.020)
                except Exception:
                    pass
            raise
        finally:
            self._safe_release_if_held()
        return src_pos, dst_pos, dwell_s

    def _try_abort_cancel(self, *, user_took_over: bool = False) -> None:
        """Best-effort right-click cancel on abort WITHOUT teleporting cursor away from a human user."""
        self._safe_release_if_held()
        if self.simulate:
            self.cancel_selection()
            return
        if user_took_over:
            return
        try:
            hwnd = self._hwnd or find_hearthstone_hwnd()
            if hwnd and _win32_get_foreground_hwnd() == hwnd:
                _win32_send_mouse_button(MOUSEEVENTF_RIGHTDOWN)
                try:
                    time.sleep(0.035)
                finally:
                    _win32_send_mouse_button(MOUSEEVENTF_RIGHTUP)
                self.action_log.append("cancel_selection(in_place=True, reason=abort)")
        except Exception:
            pass

    # ------------------------------------------------------------------
    # High-Level Hearthstone Gameplay Gestures
    # ------------------------------------------------------------------

    def click_target(self, target: HitTarget) -> tuple[int, int]:
        """Move naturally to ``target`` and left-click it (used for TARGET modal choices & direct clicks)."""
        pos = self._click_left(target)
        self.action_log.append(f"click_target(label={target.label}, pos={pos})")
        return pos

    def human_think_pause(
        self,
        complexity: int = 1,
        *,
        allow_hover: bool = False,
        hand_size: int = 0,
    ) -> None:
        """Pause with natural cognitive tempo and optional subtle hand hover (only during active gameplay)."""
        lvl = max(1, int(complexity))
        lo, hi = self.think_delay_range
        base = self._rng.uniform(lo, hi) * (1.0 + 0.22 * float(lvl - 1))
        delay = base / self.speed_scale

        if allow_hover and hand_size > 0 and lvl >= 2 and self._rng.random() < 0.25:
            geo = self.get_geometry()
            hover_slot = self._rng.randint(0, hand_size - 1)
            hover_target = geo.hand_card(hover_slot, hand_size, is_my_turn=True)
            pos = self._move_to(hover_target, is_drag=False)
            self._dwell(delay * 0.65)
            self.action_log.append(
                f"think_pause(complexity={lvl}, delay={delay:.2f}s, hover={pos})"
            )
            return

        self._dwell(delay)
        self.action_log.append(f"think_pause(complexity={lvl}, delay={delay:.2f}s)")

    def execute_mulligan(
        self,
        state: dict[str, Any],
        keep_entity_ids: set[int],
    ) -> None:
        """
        Toggle ONLY cards marked for replacement among non-Coin starting hand cards,
        dwelling naturally between clicks, then click Mulligan Confirm.
        """
        geo = self.get_geometry()
        raw_hand = state.get("my_hand") or []
        non_coin_cards = [
            card
            for card in raw_hand
            if isinstance(card, Mapping)
            and not (card.get("is_coin") or card.get("card_id") == "GAME_005")
        ]

        total_non_coin = len(non_coin_cards)
        keep_set = {int(eid) for eid in keep_entity_ids}

        for slot_idx, card in enumerate(non_coin_cards):
            eid = extract_entity_id(card)
            if eid is not None and eid in keep_set:
                continue
            slot_target = geo.mulligan_card(slot_idx, total_non_coin)
            pos = self._click_left(slot_target)
            self.action_log.append(
                f"mulligan_toggle(slot={slot_idx}/{total_non_coin}, entity_id={eid}, pos={pos})"
            )
            self._dwell(self._rng.uniform(0.18, 0.34) / self.speed_scale)

        self._dwell(self._rng.uniform(0.16, 0.30) / self.speed_scale)
        confirm_pos = self._click_left(geo.mulligan_confirm())
        self.action_log.append(f"mulligan_confirm(pos={confirm_pos})")

    def execute_choice(self, choice_index: int, total_choices: int) -> None:
        """Briefly inspect modal options (Discover / Choose One / Titan) and click ``choice_index``."""
        geo = self.get_geometry()
        k = max(1, int(total_choices))
        idx = max(0, min(int(choice_index), k - 1))

        if k >= 2 and self._rng.random() < 0.45:
            alt_idx = (idx + 1) % k
            self._move_to(geo.choice_card(alt_idx, k), is_drag=False)
            self._dwell(self._rng.uniform(0.12, 0.24) / self.speed_scale)

        chosen = geo.choice_card(idx, k)
        self._move_to(chosen, is_drag=False)
        self._dwell(self._rng.uniform(0.08, 0.16) / self.speed_scale)
        pos = self._click_left(chosen)
        self.action_log.append(f"execute_choice(index={idx}/{k}, pos={pos})")

    def play_minion_or_location(
        self,
        hand_index: int,
        hand_size: int,
        insert_pos_1based: int,
        board_size: int,
        *,
        sub_option: int = -1,
        sub_option_count: int = 0,
        target: HitTarget | None = None,
    ) -> None:
        """
        Drag-and-Release a minion or location from hand into ``board_insertion_slot``
        with a 150-220ms part-dwell so existing minions part cleanly, followed by
        optional Choose-One modal selection and optional Battlecry target click.
        """
        geo = self.get_geometry()
        src = geo.hand_card(hand_index, hand_size, is_my_turn=True)
        dst = geo.board_insertion_slot(insert_pos_1based, board_size)

        _, drop_pos, dwell_s = self._drag_and_release(
            src,
            dst,
            release_dwell_range=(0.150, 0.220),
            scale_release_dwell=False,
        )
        self.action_log.append(
            f"play_minion_or_location(hand={hand_index}/{hand_size}, "
            f"insert={insert_pos_1based}/{board_size + 1}, pos={drop_pos}, dwell={dwell_s:.3f}s)"
        )

        try:
            if sub_option >= 0 and sub_option_count > 0:
                self._dwell(self._rng.uniform(0.22, 0.34) / self.speed_scale)
                self.execute_choice(sub_option, sub_option_count)

            if target is not None:
                self._dwell(self._rng.uniform(0.18, 0.28) / self.speed_scale)
                t_pos = self._click_left(target)
                self.action_log.append(
                    f"battlecry_target(label={target.label}, pos={t_pos})"
                )
        except Exception:
            self._try_abort_cancel()
            raise

    def play_untargeted_card(
        self,
        hand_index: int,
        hand_size: int,
        *,
        sub_option: int = -1,
        sub_option_count: int = 0,
    ) -> None:
        """Drag-and-Release an untargeted spell, weapon, or hero card to ``untargeted_play_zone``."""
        geo = self.get_geometry()
        src = geo.hand_card(hand_index, hand_size, is_my_turn=True)
        dst = geo.untargeted_play_zone()

        _, drop_pos, _ = self._drag_and_release(
            src,
            dst,
            release_dwell_range=(0.060, 0.110),
        )
        self.action_log.append(
            f"play_untargeted_card(hand={hand_index}/{hand_size}, pos={drop_pos})"
        )

        if sub_option >= 0 and sub_option_count > 0:
            self._dwell(self._rng.uniform(0.22, 0.34) / self.speed_scale)
            self.execute_choice(sub_option, sub_option_count)

    def play_targeted_card(
        self,
        hand_index: int,
        hand_size: int,
        target: HitTarget,
        *,
        sub_option: int = -1,
        sub_option_count: int = 0,
    ) -> None:
        """
        Cast a targeted spell/card via strict Click-Then-Click (never dragging with
        left button held across ``my_hero``!). Right-clicks ``safe_cancel`` on abort.
        """
        if target is None:
            self.cancel_selection()
            raise ValueError("play_targeted_card requires a non-None HitTarget.")

        geo = self.get_geometry()
        src = geo.hand_card(hand_index, hand_size, is_my_turn=True)

        if sub_option >= 0 and sub_option_count > 0:
            # Lift Choose-One spell to center play zone to open modal, then click option -> click target
            self._drag_and_release(
                src,
                geo.untargeted_play_zone(),
                release_dwell_range=(0.060, 0.105),
            )
            try:
                self._dwell(self._rng.uniform(0.22, 0.34) / self.speed_scale)
                self.execute_choice(sub_option, sub_option_count)
                self._dwell(self._rng.uniform(0.14, 0.24) / self.speed_scale)
                t_pos = self._click_left(target)
            except Exception:
                self._try_abort_cancel()
                raise
            self.action_log.append(
                f"play_targeted_card(mode=choose_then_click, hand={hand_index}/{hand_size}, "
                f"sub={sub_option}/{sub_option_count}, target={target.label}, pos={t_pos})"
            )
            return

        # Strict Click-Then-Click: button is UP during the entire transit from hand to target
        src_pos = self._click_left(src)
        try:
            self._dwell(self._rng.uniform(0.11, 0.20) / self.speed_scale)
            t_pos = self._click_left(target)
        except Exception:
            self._try_abort_cancel()
            raise

        self.action_log.append(
            f"play_targeted_card(mode=click_then_click, hand={hand_index}/{hand_size}, "
            f"src={src_pos}, target={target.label}, dst={t_pos})"
        )

    def forge_or_trade_card(self, hand_index: int, hand_size: int) -> None:
        """Drag-and-Release a Tradeable or Forge card onto ``forge_or_trade_deck`` with ~230ms dwell."""
        geo = self.get_geometry()
        src = geo.hand_card(hand_index, hand_size, is_my_turn=True)
        deck = geo.forge_or_trade_deck()

        _, deck_pos, dwell_s = self._drag_and_release(
            src,
            deck,
            release_dwell_range=(0.225, 0.250),
            scale_release_dwell=False,
        )
        self.action_log.append(
            f"forge_or_trade_card(hand={hand_index}/{hand_size}, pos={deck_pos}, dwell={dwell_s:.3f}s)"
        )

    def use_hero_power(
        self,
        target: HitTarget | None = None,
        *,
        sub_option: int = -1,
        sub_option_count: int = 0,
    ) -> None:
        """Activate Hero Power via Click (and Click-Then-Click if targeted)."""
        geo = self.get_geometry()
        hp_pos = self._click_left(geo.my_hero_power())

        try:
            if sub_option >= 0 and sub_option_count > 0:
                self._dwell(self._rng.uniform(0.20, 0.30) / self.speed_scale)
                self.execute_choice(sub_option, sub_option_count)

            if target is not None:
                self._dwell(self._rng.uniform(0.12, 0.22) / self.speed_scale)
                t_pos = self._click_left(target)
                self.action_log.append(
                    f"use_hero_power(pos={hp_pos}, target={target.label}, target_pos={t_pos})"
                )
                return
        except Exception:
            self._try_abort_cancel()
            raise

        self.action_log.append(f"use_hero_power(pos={hp_pos})")

    def use_location(
        self,
        board_index: int,
        board_size: int,
        target: HitTarget | None = None,
    ) -> None:
        """Activate an on-board Location (with optional Click-Then-Click target)."""
        geo = self.get_geometry()
        loc = geo.my_board_slot(board_index, board_size)
        loc_pos = self._click_left(loc)

        if target is not None:
            try:
                self._dwell(self._rng.uniform(0.14, 0.24) / self.speed_scale)
                t_pos = self._click_left(target)
            except Exception:
                self._try_abort_cancel()
                raise
            self.action_log.append(
                f"use_location(board={board_index}/{board_size}, pos={loc_pos}, "
                f"target={target.label}, target_pos={t_pos})"
            )
            return

        self.action_log.append(
            f"use_location(board={board_index}/{board_size}, pos={loc_pos})"
        )

    def use_titan_or_starship(
        self,
        board_index: int,
        board_size: int,
        choice_index: int,
        total_choices: int,
        target: HitTarget | None = None,
    ) -> None:
        """Click a friendly Titan or Starship on board, select modal ability/launch, and click optional target."""
        geo = self.get_geometry()
        slot = geo.my_board_slot(board_index, board_size)
        slot_pos = self._click_left(slot)

        try:
            self._dwell(self._rng.uniform(0.22, 0.34) / self.speed_scale)
            self.execute_choice(choice_index, total_choices)

            if target is not None:
                self._dwell(self._rng.uniform(0.15, 0.25) / self.speed_scale)
                t_pos = self._click_left(target)
                self.action_log.append(
                    f"use_titan_or_starship(board={board_index}/{board_size}, pos={slot_pos}, "
                    f"choice={choice_index}/{total_choices}, target={target.label}, target_pos={t_pos})"
                )
                return
        except Exception:
            self._try_abort_cancel()
            raise

        self.action_log.append(
            f"use_titan_or_starship(board={board_index}/{board_size}, pos={slot_pos}, "
            f"choice={choice_index}/{total_choices})"
        )

    def attack_target(self, attacker: HitTarget, defender: HitTarget) -> None:
        """
        Execute combat attack from ``attacker`` to ``defender`` via Click-Then-Click,
        with a natural 20% smooth drag variation on face swings to ``opp_hero``.
        """
        is_face_swing = (
            defender.label == "opp_hero" or abs(defender.by - 0.1852) < 0.025
        )
        if is_face_swing and self._rng.random() < 0.20:
            src_pos, dst_pos, _ = self._drag_and_release(
                attacker,
                defender,
                release_dwell_range=(0.055, 0.095),
            )
            self.action_log.append(
                f"attack_target(mode=drag, attacker={attacker.label}, src={src_pos}, "
                f"defender={defender.label}, dst={dst_pos})"
            )
            return

        src_pos = self._click_left(attacker)
        try:
            self._dwell(self._rng.uniform(0.10, 0.19) / self.speed_scale)
            dst_pos = self._click_left(defender)
        except Exception:
            self._try_abort_cancel()
            raise

        self.action_log.append(
            f"attack_target(mode=click_then_click, attacker={attacker.label}, src={src_pos}, "
            f"defender={defender.label}, dst={dst_pos})"
        )

    def end_turn(self) -> None:
        """Click the End Turn button."""
        pos = self._click_left(self.get_geometry().end_turn())
        self.action_log.append(f"end_turn(pos={pos})")

    def cancel_selection(self) -> None:
        """Right-click ``safe_cancel`` to clear any active targeting arrow or held selection."""
        self._safe_release_if_held()
        pos = self._click_right(self.get_geometry().safe_cancel())
        self.action_log.append(f"cancel_selection(pos={pos})")

    def click_post_game(self) -> None:
        """Click safe post-game banner area to dismiss Victory/Defeat/Rank screens."""
        pos = self._click_left(self.get_geometry().post_game_continue())
        self.action_log.append(f"click_post_game(pos={pos})")

    def click_ranked_play(self) -> None:
        """Click the Play button on the Ranked deck selection screen."""
        pos = self._click_left(self.get_geometry().ranked_play_button())
        self.action_log.append(f"click_ranked_play(pos={pos})")

    # ------------------------------------------------------------------
    # Unified PlannedAction Dispatcher
    # ------------------------------------------------------------------

    def _resolve_hand_slot(
        self,
        action: Any,
        my_hand: list[Any],
    ) -> tuple[int, dict[str, Any] | None] | None:
        src_eid = _field(action, "source_entity_id", "entity_id", "card_entity_id", "source_id")
        if isinstance(src_eid, int) and not isinstance(src_eid, bool) and src_eid > 0:
            for i, item in enumerate(my_hand):
                if extract_entity_id(item) == src_eid:
                    return i, item if isinstance(item, dict) else None

        eff_len = len(my_hand) or int(_field(action, "hand_size", default=0))
        idx = _field(action, "hand_index", "card_index", "slot_index")
        if isinstance(idx, int) and not isinstance(idx, bool) and 0 <= idx < eff_len:
            card = my_hand[idx] if idx < len(my_hand) and isinstance(my_hand[idx], dict) else None
            return idx, card

        pos_1b = _field(action, "hand_pos_1based", "hand_pos", "zone_pos")
        if isinstance(pos_1b, int) and not isinstance(pos_1b, bool) and 1 <= pos_1b <= eff_len:
            idx0 = pos_1b - 1
            card = my_hand[idx0] if idx0 < len(my_hand) and isinstance(my_hand[idx0], dict) else None
            return idx0, card

        return None

    def _resolve_board_slot(
        self,
        action: Any,
        my_board: list[Any],
    ) -> int | None:
        src_eid = _field(action, "source_entity_id", "entity_id", "source_id", "attacker_id")
        if isinstance(src_eid, int) and not isinstance(src_eid, bool) and src_eid > 0:
            for i, item in enumerate(my_board):
                if extract_entity_id(item) == src_eid:
                    return i

        eff_len = len(my_board) or int(_field(action, "board_size", default=0))
        idx = _field(action, "board_index", "minion_index", "slot_index")
        if isinstance(idx, int) and not isinstance(idx, bool) and 0 <= idx < eff_len:
            return idx

        pos_1b = _field(action, "board_pos_1based", "board_pos", "zone_pos")
        if isinstance(pos_1b, int) and not isinstance(pos_1b, bool) and 1 <= pos_1b <= eff_len:
            return pos_1b - 1

        return None

    def _resolve_target_field(
        self,
        action: Any,
        state: dict[str, Any],
        geo: BoardGeometry,
        *field_names: str,
    ) -> HitTarget | None:
        names = field_names or (
            "target",
            "defender",
            "target_entity_id",
            "target_id",
            "defender_entity_id",
            "defender_id",
        )
        for name in names:
            val = _field(action, name)
            if isinstance(val, HitTarget):
                return val
            if isinstance(val, int) and not isinstance(val, bool) and val > 0:
                resolved = geo.resolve_entity_target(val, state)
                if resolved is not None:
                    return resolved
        return None

    def execute_planned_action(
        self,
        action: Any,
        state: dict[str, Any],
    ) -> bool:
        """
        Dispatch a high-level ``PlannedAction`` (dataclass, object, or dict) onto the
        appropriate human-like Hearthstone gesture. Returns ``True`` if executed.
        """
        if action is None:
            return False

        kind = _normalize_action_kind(
            _field(action, "action_type", "type", "kind", "action")
        )
        if not kind:
            return False

        geo = self.get_geometry()
        my_hand = state.get("my_hand") if isinstance(state.get("my_hand"), list) else []
        my_board = state.get("my_board") if isinstance(state.get("my_board"), list) else []

        sub_opt = int(_field(action, "sub_option", "choice_index", default=-1))
        sub_cnt = int(_field(action, "sub_option_count", "total_choices", default=0))
        if sub_opt >= 0 and sub_cnt <= 0:
            raw_lo = state.get("legal_options")
            lo_opts = (
                raw_lo.get("options")
                if isinstance(raw_lo, Mapping)
                else getattr(raw_lo, "options", None)
            )
            if isinstance(lo_opts, list):
                act_opt_idx = _field(action, "option_index")
                act_eid = _field(action, "source_entity_id", "entity_id")
                for opt_item in lo_opts:
                    o_idx = _field(opt_item, "option_index")
                    o_eid = _field(opt_item, "entity_id")
                    if (act_opt_idx is not None and o_idx == act_opt_idx) or (
                        act_eid and o_eid == act_eid
                    ):
                        total_subs = int(_field(opt_item, "total_sub_options", default=0) or 0)
                        subs = _field(opt_item, "sub_options") or []
                        if total_subs > 0:
                            sub_cnt = total_subs
                            break
                        if isinstance(subs, list) and subs:
                            sub_cnt = max(len(subs), max(int(_field(s, "index", default=0)) + 1 for s in subs))
                            break
            if kind in ("TITAN_ABILITY", "USE_TITAN"):
                sub_cnt = max(3, sub_cnt)
            if sub_cnt <= 0:
                sub_cnt = max(2, sub_opt + 1)

        # 1. Mulligan
        if kind in ("MULLIGAN", "EXECUTE_MULLIGAN"):
            keep_ids_raw = _field(action, "keep_entity_ids", "keep_ids")
            if keep_ids_raw is not None:
                keep_ids = {int(x) for x in keep_ids_raw}
            else:
                replace_raw = _field(action, "replace_entity_ids", "replace_ids", "discard_ids") or ()
                replace_set = {int(x) for x in replace_raw}
                keep_ids = {
                    eid
                    for c in my_hand
                    if (eid := extract_entity_id(c)) is not None and eid not in replace_set
                }
            self.execute_mulligan(state, keep_ids)
            return True

        # 2. Modal choice / Discover
        if kind in ("CHOICE", "CHOOSE", "CHOOSE_ENTITY", "DISCOVER", "MODAL_CHOICE", "EXECUTE_CHOICE"):
            c_idx = int(_field(action, "choice_index", "index", "option_index", "sub_option", default=0))
            choices_list = state.get("choices") if isinstance(state.get("choices"), list) else []
            if not choices_list and isinstance(state.get("active_choice"), Mapping):
                raw_cards = state["active_choice"].get("cards")
                if isinstance(raw_cards, list):
                    choices_list = raw_cards
            c_total = int(
                _field(
                    action,
                    "total_choices",
                    "sub_option_count",
                    "num_choices",
                    default=len(choices_list) or max(1, c_idx + 1),
                )
            )
            self.execute_choice(c_idx, c_total)
            return True

        # 3. Forge or Tradeable drag-to-deck
        if kind in ("FORGE", "TRADE", "TRADEABLE", "FORGE_OR_TRADE", "FORGE_OR_TRADE_CARD", "DRAG_TO_DECK"):
            resolved_hand = self._resolve_hand_slot(action, my_hand)
            if resolved_hand is None:
                return False
            h_idx, _ = resolved_hand
            h_size = int(_field(action, "hand_size", default=len(my_hand)))
            self.forge_or_trade_card(h_idx, h_size)
            return True

        # 4. Play Minion / Location / Card from Hand
        if kind in (
            "PLAY_MINION",
            "PLAY_LOCATION",
            "PLAY_MINION_OR_LOCATION",
            "SUMMON",
            "PLAY_CARD",
            "PLAY_UNTARGETED",
            "PLAY_UNTARGETED_CARD",
            "PLAY_TARGETED",
            "PLAY_TARGETED_CARD",
            "PLAY_SPELL",
            "PLAY_WEAPON",
            "PLAY_HERO",
        ):
            resolved_hand = self._resolve_hand_slot(action, my_hand)
            if resolved_hand is None:
                return False
            h_idx, card_dict = resolved_hand
            h_size = int(_field(action, "hand_size", default=len(my_hand)))
            b_size = int(_field(action, "board_size", default=len(my_board)))
            target = self._resolve_target_field(action, state, geo)
            raw_insert = _field(action, "insert_pos_1based", "insert_position", "insert_pos", "position")

            card_type_str = str((card_dict or {}).get("type", "")).upper()
            is_board_permanent = (
                kind in ("PLAY_MINION", "PLAY_LOCATION", "PLAY_MINION_OR_LOCATION", "SUMMON")
                or card_type_str in ("MINION", "LOCATION")
                or (kind == "PLAY_CARD" and isinstance(raw_insert, int) and raw_insert >= 1)
            )

            if is_board_permanent:
                ins_pos = int(raw_insert) if isinstance(raw_insert, int) and raw_insert >= 1 else b_size + 1
                # Account for friendly board expanding from M -> M+1 after minion/location lands!
                raw_tid = _field(action, "target_entity_id", "target_id")
                if isinstance(raw_tid, int) and raw_tid > 0 and my_board:
                    for fb_idx, fb_ent in enumerate(my_board):
                        if extract_entity_id(fb_ent) == raw_tid:
                            shifted_idx = fb_idx + (1 if fb_idx >= (ins_pos - 1) else 0)
                            target = geo.my_board_slot(shifted_idx, b_size + 1)
                            break
                self.play_minion_or_location(
                    h_idx,
                    h_size,
                    ins_pos,
                    b_size,
                    sub_option=sub_opt,
                    sub_option_count=sub_cnt,
                    target=target,
                )
                return True

            if kind in ("PLAY_TARGETED", "PLAY_TARGETED_CARD") or target is not None:
                if target is None:
                    return False
                self.play_targeted_card(
                    h_idx,
                    h_size,
                    target,
                    sub_option=sub_opt,
                    sub_option_count=sub_cnt,
                )
                return True

            self.play_untargeted_card(
                h_idx,
                h_size,
                sub_option=sub_opt,
                sub_option_count=sub_cnt,
            )
            return True

        # 5. Hero Power
        if kind in ("HERO_POWER", "USE_HERO_POWER"):
            target = self._resolve_target_field(action, state, geo)
            self.use_hero_power(
                target=target,
                sub_option=sub_opt,
                sub_option_count=sub_cnt,
            )
            return True

        # 6. Location activation on board
        if kind in ("USE_LOCATION", "ACTIVATE_LOCATION", "LOCATION"):
            b_idx = self._resolve_board_slot(action, my_board)
            if b_idx is None:
                return False
            b_size = int(_field(action, "board_size", default=len(my_board)))
            target = self._resolve_target_field(action, state, geo)
            self.use_location(b_idx, b_size, target=target)
            return True

        # 7. Titan ability or Starship launch on board
        if kind in (
            "USE_TITAN",
            "TITAN_ABILITY",
            "LAUNCH_STARSHIP",
            "STARSHIP",
            "USE_TITAN_OR_STARSHIP",
        ):
            b_idx = self._resolve_board_slot(action, my_board)
            if b_idx is None:
                return False
            b_size = int(_field(action, "board_size", default=len(my_board)))
            if kind in ("LAUNCH_STARSHIP", "STARSHIP") and sub_opt < 0:
                self.use_location(b_idx, b_size, target=None)
                return True
            c_idx = max(0, sub_opt)
            c_total = max(1, sub_cnt if sub_cnt > 0 else 3)
            target = self._resolve_target_field(action, state, geo)
            self.use_titan_or_starship(b_idx, b_size, c_idx, c_total, target=target)
            return True

        # 8. Combat Attack
        if kind in ("ATTACK", "ATTACK_TARGET", "TRADE_MINION", "FACE"):
            attacker = self._resolve_target_field(
                action,
                state,
                geo,
                "attacker",
                "source",
                "attacker_entity_id",
                "attacker_id",
                "source_entity_id",
                "source_id",
                "entity_id",
            )
            defender = self._resolve_target_field(
                action,
                state,
                geo,
                "defender",
                "target",
                "defender_entity_id",
                "defender_id",
                "target_entity_id",
                "target_id",
            )
            if attacker is None or defender is None:
                return False
            self.attack_target(attacker, defender)
            return True

        # 9. Turn & Screen Flow Controls
        if kind in ("END_TURN", "PASS_TURN"):
            self.end_turn()
            return True

        if kind in ("CANCEL", "CANCEL_SELECTION"):
            self.cancel_selection()
            return True

        if kind in ("POST_GAME", "POST_GAME_CONTINUE", "CLICK_POST_GAME", "CONTINUE"):
            self.click_post_game()
            return True

        if kind in ("RANKED_PLAY", "CLICK_RANKED_PLAY", "QUEUE_RANKED", "FIND_MATCH"):
            self.click_ranked_play()
            return True

        return False
