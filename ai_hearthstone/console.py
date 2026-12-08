"""UTF-8 safe console output with ANSI colors."""

from __future__ import annotations

import os
import sys

RESET = "\033[0m"
BOLD = "\033[1m"
CYAN = "\033[96m"
YELLOW = "\033[93m"
GREEN = "\033[92m"
RED = "\033[91m"


def configure_console() -> None:
    """Enable UTF-8 output and ANSI escape sequences on Windows terminals."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    # Enable VT100 processing on Windows console when available
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
            mode = ctypes.c_ulong()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
        except Exception:
            pass


def cprint(text: str, colour: str = RESET, bold: bool = False) -> None:
    """Print colored text safely without crashing on non-UTF-8 encodings."""
    rendered = f"{BOLD if bold else ''}{colour}{text}{RESET}"
    try:
        print(rendered, flush=True)
    except UnicodeEncodeError:
        encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
        safe = rendered.encode(encoding, errors="replace").decode(encoding, errors="replace")
        print(safe, flush=True)
