"""Zero-dependency Win32 GDI client capture, pure-Python PNG encoder, and visual settle check."""

from __future__ import annotations

import base64
import ctypes
import struct
import sys
import time
import zlib
from collections.abc import Callable

IS_WINDOWS: bool = sys.platform == "win32"

PNG_SIGNATURE: bytes = b"\x89PNG\r\n\x1a\n"
PW_CLIENTONLY: int = 0x00000001
PW_RENDERFULLCONTENT: int = 0x00000002
PW_CAPTURE_CLIENT_FULL: int = PW_CLIENTONLY | PW_RENDERFULLCONTENT  # 3
DIB_RGB_COLORS: int = 0
BI_RGB: int = 0
SRCCOPY: int = 0x00CC0020

if IS_WINDOWS:
    from ctypes import wintypes

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class RGBQUAD(ctypes.Structure):
        _fields_ = [
            ("rgbBlue", wintypes.BYTE),
            ("rgbGreen", wintypes.BYTE),
            ("rgbRed", wintypes.BYTE),
            ("rgbReserved", wintypes.BYTE),
        ]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [
            ("bmiHeader", BITMAPINFOHEADER),
            ("bmiColors", RGBQUAD * 1),
        ]

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    # Explicit 64-bit handle prototypes so HDC/HBITMAP/HGDIOBJ/HWND never truncate on Win64
    _user32.IsWindow.argtypes = [wintypes.HWND]
    _user32.IsWindow.restype = wintypes.BOOL

    _user32.IsIconic.argtypes = [wintypes.HWND]
    _user32.IsIconic.restype = wintypes.BOOL

    _user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetClientRect.restype = wintypes.BOOL

    _user32.GetDC.argtypes = [wintypes.HWND]
    _user32.GetDC.restype = wintypes.HDC

    _user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    _user32.ReleaseDC.restype = ctypes.c_int

    _user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    _user32.PrintWindow.restype = wintypes.BOOL

    _gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    _gdi32.CreateCompatibleDC.restype = wintypes.HDC

    _gdi32.DeleteDC.argtypes = [wintypes.HDC]
    _gdi32.DeleteDC.restype = wintypes.BOOL

    _gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC,
        ctypes.POINTER(BITMAPINFO),
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.DWORD,
    ]
    _gdi32.CreateDIBSection.restype = wintypes.HBITMAP

    _gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    _gdi32.SelectObject.restype = wintypes.HGDIOBJ

    _gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    _gdi32.DeleteObject.restype = wintypes.BOOL

    _gdi32.BitBlt.argtypes = [
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.DWORD,
    ]
    _gdi32.BitBlt.restype = wintypes.BOOL


def _has_visible_signal(buf: bytes) -> bool:
    """Quick strided check for whether a BGRA frame has any non-zero RGB bytes."""
    mv = memoryview(buf)
    stride = max(4, (len(mv) // 256) & ~3)
    for offset in range(0, len(mv) - 3, stride):
        if mv[offset] or mv[offset + 1] or mv[offset + 2]:
            return True
    return False


def capture_client_bgra(hwnd: int) -> tuple[bytes, int, int] | None:
    """
    Capture ``hwnd``'s client area into a top-down 32-bit BGRA buffer.

    Returns ``(bgra_bytes, width, height)`` or ``None`` on non-Windows / invalid ``hwnd``.
    Uses ``CreateDIBSection`` (``biHeight = -H``) + ``PrintWindow(hwnd, hdc_mem, 3)``
    with automatic ``BitBlt`` fallback.
    """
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

    hdc_win = _user32.GetDC(hwnd_handle)
    if not hdc_win:
        return None

    hdc_mem: wintypes.HDC | None = None
    hbmp: wintypes.HBITMAP | None = None
    old_obj: wintypes.HGDIOBJ | None = None
    try:
        hdc_mem = _gdi32.CreateCompatibleDC(hdc_win)
        if not hdc_mem:
            return None

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # Negative height => top-down DIB scanlines
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        bmi.bmiHeader.biSizeImage = width * height * 4

        bits_ptr = ctypes.c_void_p()
        hbmp = _gdi32.CreateDIBSection(
            hdc_mem,
            ctypes.byref(bmi),
            DIB_RGB_COLORS,
            ctypes.byref(bits_ptr),
            None,
            0,
        )
        if not hbmp or not bits_ptr.value:
            return None

        old_obj = _gdi32.SelectObject(hdc_mem, hbmp)
        if not old_obj:
            return None

        byte_len = width * height * 4
        printed = bool(_user32.PrintWindow(hwnd_handle, hdc_mem, PW_CAPTURE_CLIENT_FULL))
        raw = ctypes.string_at(bits_ptr.value, byte_len)

        if not printed or not _has_visible_signal(raw):
            blt_ok = bool(
                _gdi32.BitBlt(hdc_mem, 0, 0, width, height, hdc_win, 0, 0, SRCCOPY)
            )
            if not printed and not blt_ok:
                return None
            raw = ctypes.string_at(bits_ptr.value, byte_len)

        return raw, width, height
    finally:
        if hdc_mem and old_obj:
            _gdi32.SelectObject(hdc_mem, old_obj)
        if hbmp:
            _gdi32.DeleteObject(hbmp)
        if hdc_mem:
            _gdi32.DeleteDC(hdc_mem)
        _user32.ReleaseDC(hwnd_handle, hdc_win)


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type)
    crc = zlib.crc32(data, crc) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def encode_bgra_to_png(bgra: bytes, width: int, height: int) -> bytes:
    """
    Encode a top-down 32-bit BGRA frame into standard 24-bit RGB PNG bytes using only
    Python's stdlib ``struct`` and ``zlib`` (zero Pillow/NumPy dependency).
    """
    if width <= 0 or height <= 0:
        raise ValueError(f"PNG dimensions must be positive, got {width}x{height}")
    expected_len = width * height * 4
    if len(bgra) < expected_len:
        raise ValueError(
            f"BGRA buffer too small: got {len(bgra)} bytes, need at least {expected_len}"
        )

    row_bgra = width * 4
    row_out = 1 + width * 3
    scanlines = bytearray(height * row_out)  # Leading byte of every row is 0x00 (Filter None)
    mv = memoryview(bgra)

    for y in range(height):
        src_start = y * row_bgra
        row = mv[src_start : src_start + row_bgra]
        dst_start = y * row_out
        dst_end = dst_start + row_out
        # Fast C-level slice swap: BGRA -> RGB
        scanlines[dst_start + 1 : dst_end : 3] = row[2::4]  # Red
        scanlines[dst_start + 2 : dst_end : 3] = row[1::4]  # Green
        scanlines[dst_start + 3 : dst_end : 3] = row[0::4]  # Blue

    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat_data = zlib.compress(bytes(scanlines), level=6)

    return b"".join(
        (
            PNG_SIGNATURE,
            _png_chunk(b"IHDR", ihdr_data),
            _png_chunk(b"IDAT", idat_data),
            _png_chunk(b"IEND", b""),
        )
    )


def encode_png_data_url(
    bgra_or_png: bytes,
    width: int | None = None,
    height: int | None = None,
) -> str:
    """
    Return a ``data:image/png;base64,...`` URL suitable for OpenAI multimodal vision APIs.

    Accepts either ``(bgra_bytes, width, height)`` or pre-encoded ``(png_bytes,)``.
    """
    if width is not None and height is not None:
        png_bytes = encode_bgra_to_png(bgra_or_png, width, height)
    elif bgra_or_png.startswith(PNG_SIGNATURE):
        png_bytes = bgra_or_png
    else:
        raise ValueError(
            "Provide (bgra, width, height) or pre-encoded PNG bytes starting with PNG signature."
        )
    b64 = base64.b64encode(png_bytes).decode("ascii")
    return f"data:image/png;base64,{b64}"


def compute_board_mad(
    frame_a: bytes,
    frame_b: bytes,
    width: int,
    height: int,
    *,
    step: int = 8,
) -> float:
    """
    Compute Mean Absolute Difference (per RGB channel on ``[0, 255]``) on a strided grid
    (``step=8``) inside Hearthstone's active 4:3 board region
    (``bx in [0.15, 0.85]``, ``by in [0.22, 0.68]``).
    """
    if width <= 0 or height <= 0:
        raise ValueError(f"Frame dimensions must be positive, got {width}x{height}")
    min_len = width * height * 4
    if len(frame_a) < min_len or len(frame_b) < min_len:
        raise ValueError("BGRA frame buffers do not match width * height * 4")

    stride = max(1, int(step))
    w_board = min(float(width), (4.0 / 3.0) * float(height))
    x0 = max(0, min(width - 1, round(width * 0.5 + (0.15 - 0.5) * w_board)))
    x1 = max(x0 + 1, min(width, round(width * 0.5 + (0.85 - 0.5) * w_board)))
    y0 = max(0, min(height - 1, round(0.22 * height)))
    y1 = max(y0 + 1, min(height, round(0.68 * height)))

    total_diff = 0
    channel_samples = 0
    row_bytes = width * 4

    for y in range(y0, y1, stride):
        row_off = y * row_bytes
        for x in range(x0, x1, stride):
            px = row_off + x * 4
            total_diff += (
                abs(frame_a[px] - frame_b[px])
                + abs(frame_a[px + 1] - frame_b[px + 1])
                + abs(frame_a[px + 2] - frame_b[px + 2])
            )
            channel_samples += 3

    if channel_samples == 0:
        return 0.0
    return float(total_diff) / float(channel_samples)


def wait_for_visual_settle(
    hwnd: int,
    timeout: float = 3.5,
    threshold: float = 3.5,
    consecutive: int = 2,
    *,
    poll_interval: float = 0.18,
    capture_fn: Callable[[int], tuple[bytes, int, int] | None] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> bool:
    """
    Wait until ``consecutive`` pairs of frames ``180ms`` apart have board ``MAD < threshold``.

    Returns ``True`` once animations settle, or ``False`` on timeout / invalid window.
    """
    cap = capture_fn or capture_client_bgra
    needed = max(1, int(consecutive))
    initial = cap(hwnd)
    if initial is None:
        return False

    prev_buf, prev_w, prev_h = initial
    deadline = clock_fn() + max(0.0, float(timeout))
    stable_count = 0

    while clock_fn() < deadline:
        sleep_fn(max(0.01, float(poll_interval)))
        curr = cap(hwnd)
        if curr is None:
            return False
        curr_buf, curr_w, curr_h = curr
        if (curr_w, curr_h) != (prev_w, prev_h):
            stable_count = 0
            prev_buf, prev_w, prev_h = curr_buf, curr_w, curr_h
            continue

        mad = compute_board_mad(prev_buf, curr_buf, curr_w, curr_h)
        prev_buf = curr_buf
        if mad < threshold:
            stable_count += 1
            if stable_count >= needed:
                return True
        else:
            stable_count = 0

    return False
