"""Local-IP-first WARP fallback for the Dynu runner.

The runner starts every lane on the machine's own egress. When a lane sees a
rate-limit exception, exactly one lane brings up XEHN WARP and all subsequent
attempts use 127.0.0.1:<port>. If WARP cannot be established, the remaining
attempts stay on the local IP.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import threading
from pathlib import Path

SWITCH_HINTS = (
    # Google audio / generic HTTP throttling
    "rate limited",
    "rate-limited",
    "ratelimit",
    "too many requests",
    "429",
    "quota exceeded",
    "try again later",
    # Dynu serving the login page instead of the signup form, or refusing the
    # signup/login request from the current egress.
    "signup page unavailable",
    "signup page blocked",
    "dynu login failed",
    "login | user control panel",
    # Playwright/Chrome network failures that appear when the egress is filtered.
    "net::err_connection",
    "err_connection_timed_out",
    "err_connection_closed",
    "err_connection_reset",
    "err_tunnel_connection_failed",
    "err_proxy_connection_failed",
    # Solver page/action failures that also indicate an unhealthy egress.
    "timeouterror",
    "invalid data",
    "api requestcontext",
)


def needs_warp(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return any(hint in msg for hint in SWITCH_HINTS)


class WarpEgress:
    """Bring up WARP once, on the first rate-limit failure."""

    def __init__(
        self,
        *,
        core: str = "awg",
        port: int = 7890,
        script: str | Path = "scripts/setup_egress.ps1",
        timeout: int = 420,
    ) -> None:
        self.core = core
        self.port = port
        self.script = Path(script).resolve()
        self.timeout = timeout
        self.proxy = ""
        self.error: str | None = None
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._started = False
        self._failed = False

    def current_proxy(self) -> str:
        """Return the active proxy; wait while WARP is being established."""
        if self._started and not self._ready.is_set():
            self._ready.wait(timeout=self.timeout + 60)
        return self.proxy

    def proxy_for(self, wid: int | None = None) -> str:
        return self.current_proxy()

    def prepare(self) -> bool:
        """Start WARP unconditionally (explicit --egress warp mode)."""
        self._start()
        return bool(self.proxy)

    def label(self) -> str:
        return f"WARP {self.proxy or '(starting)'}"

    def close(self) -> None:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/F", "/IM", "xehn.exe", "/T"],
                capture_output=True,
                text=True,
                errors="replace",
            )

    def note_failure(self, exc: BaseException, wid: int | None = None) -> None:
        """Switch to WARP when a lane reports an IP-level rate limit."""
        if self._ready.is_set() or self._failed:
            return
        if not needs_warp(exc):
            return
        self._start()

    def _start(self) -> None:
        with self._lock:
            if self._started or self._failed:
                return
            self._started = True
        print(f"[warp] local egress throttled/blocked; starting WARP egress core={self.core}", flush=True)
        try:
            if not self.script.is_file():
                raise RuntimeError(f"missing setup script: {self.script}")
            exe = shutil.which("powershell") or shutil.which("pwsh")
            if not exe:
                raise RuntimeError("powershell not found")
            cmd = [
                exe,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(self.script),
                "-Core",
                self.core,
                "-Port",
                str(self.port),
            ]
            print("[warp] " + " ".join(cmd), flush=True)
            subprocess.run(
                cmd,
                cwd=str(self.script.parent.parent),
                timeout=self.timeout,
                check=True,
            )
            self.proxy = f"http://127.0.0.1:{self.port}"
            print(f"[warp] active: {self.proxy}", flush=True)
        except Exception as exc:  # noqa: BLE001 - keep the lane alive
            self._failed = True
            self.error = f"{type(exc).__name__}: {exc}"
            print(f"[warp] setup FAILED: {self.error}", flush=True)
        finally:
            self._ready.set()
