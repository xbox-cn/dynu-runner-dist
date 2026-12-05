"""reCAPTCHA v2 solver wrapper for the Dynu project.

Uses the local solver package at:
  recaptcha-v2-solver-20261204/recaptcha-v2-solver

The solver writes its JSON result to stdout; model/browser logs go to stderr.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SOLVER_DIR = ROOT / "recaptcha-v2-solver-20261204" / "recaptcha-v2-solver"
DEFAULT_VENV_PY = ROOT / ".venv-v2solver" / "Scripts" / "python.exe"
DEFAULT_PROXY = "http://127.0.0.1:7897"

DYNU_SITEKEY = "6LdtERwTAAAAAPQ1tk7JzjGrdI-hYGI1xe2b1LdZ"
DYNU_SIGNUP_URL = "https://www.dynu.com/en-US/ControlPanel/CreateAccount"


class SolverError(RuntimeError):
    pass


_solver_lock = threading.Lock()
_last_solve = 0.0


def _solve_once(
    sitekey: str = DYNU_SITEKEY,
    url: str = DYNU_SIGNUP_URL,
    *,
    mode: str = "auto",
    proxy: str | None = DEFAULT_PROXY,
    headless: bool = False,
    timeout: int = 240,
) -> dict:
    """Return {'success', 'mode', 'token', 'elapsed', 'error'}."""
    py = Path(os.environ.get("V2_PYTHON") or (DEFAULT_VENV_PY if DEFAULT_VENV_PY.is_file() else sys.executable))
    if not py.is_file():
        raise SolverError(f"solver python missing: {py}")
    cmd = [
        str(py),
        str(SOLVER_DIR / "solve.py"),
        "--sitekey", sitekey,
        "--url", url,
        "--mode", mode,
        "--json",
        "--timeout", str(timeout),
        "--proxy", proxy or "",
    ]
    if headless:
        cmd.append("--headless")
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    if proxy:
        env["HTTP_PROXY"] = proxy
        env["HTTPS_PROXY"] = proxy
        env["V2_PROXY"] = proxy
        # Model/fingerprint downloads are not registration traffic: keep them
        # direct so a SOCKS/HTTP egress cannot break solver initialization.
        no_proxy = (
            "github.com,api.github.com,objects.githubusercontent.com,"
            "release-assets.githubusercontent.com,huggingface.co,"
            "cdn-lfs.huggingface.co"
        )
        env["NO_PROXY"] = no_proxy
        env["no_proxy"] = no_proxy
    weights = SOLVER_DIR / "yolo26x.pt"
    if weights.is_file():
        env.setdefault("V2_YOLO_WEIGHTS", str(weights))
    with tempfile.TemporaryDirectory(prefix="dynu-v2-") as work:
        result = subprocess.run(
            cmd,
            cwd=work,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout + 180,
        )
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip().startswith("{")]
    if not lines:
        raise SolverError(
            f"solver produced no JSON (rc={result.returncode}): "
            f"{(result.stdout or result.stderr)[-1200:]}"
        )
    try:
        payload = json.loads(lines[-1])
    except json.JSONDecodeError as exc:
        raise SolverError(f"solver JSON invalid: {exc}: {lines[-1][:500]}") from exc
    if not payload.get("success") or not payload.get("token"):
        raise SolverError(f"solver failed: {payload.get('error') or payload}")
    return payload


def _solver_python() -> Path:
    py = Path(
        os.environ.get("V2_PYTHON")
        or (DEFAULT_VENV_PY if DEFAULT_VENV_PY.is_file() else sys.executable)
    )
    if not py.is_file():
        raise SolverError(f"solver python missing: {py}")
    return py


def _solver_env(proxy: str | None) -> dict:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    if proxy:
        env["HTTP_PROXY"] = proxy
        env["HTTPS_PROXY"] = proxy
        env["V2_PROXY"] = proxy
        no_proxy = (
            "github.com,api.github.com,objects.githubusercontent.com,"
            "release-assets.githubusercontent.com,huggingface.co,"
            "cdn-lfs.huggingface.co"
        )
        env["NO_PROXY"] = no_proxy
        env["no_proxy"] = no_proxy
    return env


def submit_signup(
    *,
    email: str,
    first: str,
    last: str,
    username: str,
    password: str,
    proxy: str | None = None,
    headless: bool = False,
    timeout: int = 300,
) -> dict:
    """Solve reCAPTCHA and submit Dynu's form in one Camoufox context."""
    py = _solver_python()
    with tempfile.TemporaryDirectory(prefix="dynu-signup-") as work:
        payload_path = Path(work) / "payload.json"
        payload_path.write_text(
            json.dumps(
                {
                    "email": email,
                    "first": first,
                    "last": last,
                    "username": username,
                    "password": password,
                }
            ),
            encoding="utf-8",
        )
        cmd = [
            str(py),
            str(SOLVER_DIR / "dynu_signup.py"),
            "--payload", str(payload_path),
            "--proxy", proxy or "",
            "--timeout", str(timeout),
        ]
        if headless:
            cmd.append("--headless")
        result = subprocess.run(
            cmd,
            cwd=work,
            env=_solver_env(proxy),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout + 240,
        )
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip().startswith("{")]
    if not lines:
        raise SolverError(
            f"signup solver produced no JSON (rc={result.returncode}): "
            f"{(result.stdout or result.stderr)[-1600:]}"
        )
    try:
        payload = json.loads(lines[-1])
    except json.JSONDecodeError as exc:
        raise SolverError(f"signup solver JSON invalid: {exc}: {lines[-1][:500]}") from exc
    if not payload.get("success"):
        raise SolverError(f"Dynu signup failed: {payload.get('error') or payload}")
    return payload


def _run_with_retry(
    sitekey: str,
    url: str,
    *,
    mode: str,
    proxy: str | None,
    headless: bool,
    timeout: int,
) -> dict:
    last_exc: Exception | None = None
    for attempt in range(1, 3):
        try:
            return _solve_once(
                sitekey=sitekey,
                url=url,
                mode=mode,
                proxy=proxy,
                headless=headless,
                timeout=timeout,
            )
        except SolverError as exc:
            last_exc = exc
            msg = str(exc).lower()
            if attempt == 1 and "rate limited" not in msg:
                print(f"  solver retry after {type(exc).__name__}: {str(exc)[:160]}", flush=True)
                time.sleep(3)
                continue
            raise
    if last_exc is not None:
        raise last_exc
    raise SolverError("solver failed without exception")


def solve_v2(
    sitekey: str = DYNU_SITEKEY,
    url: str = DYNU_SIGNUP_URL,
    *,
    mode: str = "auto",
    proxy: str | None = DEFAULT_PROXY,
    headless: bool = False,
    timeout: int = 240,
) -> dict:
    """Concurrent by default. DYNU_SOLVER_COOLDOWN>0 serializes solves."""
    global _last_solve
    cooldown = float(os.environ.get("DYNU_SOLVER_COOLDOWN", "0") or 0)
    if cooldown <= 0:
        return _run_with_retry(
            sitekey=sitekey, url=url, mode=mode, proxy=proxy,
            headless=headless, timeout=timeout,
        )
    with _solver_lock:
        wait = cooldown - (time.time() - _last_solve)
        if wait > 0:
            time.sleep(wait)
        try:
            return _run_with_retry(
                sitekey=sitekey, url=url, mode=mode, proxy=proxy,
                headless=headless, timeout=timeout,
            )
        finally:
            _last_solve = time.time()


if __name__ == "__main__":
    res = solve_v2(mode="audio", headless=False)
    print(json.dumps({
        "success": res["success"],
        "mode": res["mode"],
        "elapsed": res["elapsed"],
        "token_len": len(res["token"]),
        "token_head": res["token"][:40] + "...",
    }, ensure_ascii=False))
