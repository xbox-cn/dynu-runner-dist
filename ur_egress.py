"""URnetwork SOCKS5 egress for the Dynu runner.

Ported from TwReg's UR mode, with the shared blacklist/whitelist intentionally
removed. One job starts N user-space `ur-socks` instances; lane i binds to
instance i % N. Exit IP and the Dynu signup form are checked through each
SOCKS5 proxy before registration starts.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Optional

import requests

ROOT = Path(__file__).resolve().parent
SIGNUP_URL = "https://www.dynu.com/en-US/ControlPanel/CreateAccount"
DEFAULT_LOCATIONS = (
    "United States,Germany,United Kingdom,Canada,France,"
    "Netherlands,Japan,Singapore"
)


class UREgress:
    def __init__(
        self,
        *,
        instances: int = 3,
        base_port: int = 9101,
        locations: str = DEFAULT_LOCATIONS,
        probe_retries: int = 2,
        auto_accounts: bool = True,
        timeout: int = 1200,
    ) -> None:
        self.instances = max(1, min(8, instances))
        # Start a few extra exits so duplicate UR IPs can be filtered out.
        self.start_instances = min(8, self.instances + 2)
        self.base_port = base_port
        self.locations = locations
        self.probe_retries = max(1, probe_retries)
        self.auto_accounts = auto_accounts
        self.timeout = timeout
        self.proxies: list[dict] = []
        self.assign: dict[int, int] = {}
        self.failures: dict[int, int] = {}
        self._lock = threading.Lock()
        self._rotate_lock = threading.Lock()

    def _bash(self) -> str:
        for candidate in (
            r"C:\Program Files\Git\bin\bash.exe",
            r"C:\Program Files\Git\usr\bin\bash.exe",
            r"C:\Program Files (x86)\Git\bin\bash.exe",
        ):
            if Path(candidate).is_file():
                return candidate
        found = shutil.which("bash")
        if not found:
            raise RuntimeError("bash not found")
        return found

    def _run_start(self) -> subprocess.CompletedProcess:
        script = ROOT / "scripts" / "ur_socks.sh"
        binary = ROOT / "ur-socks.exe"
        if not script.is_file():
            raise RuntimeError(f"missing script: {script}")
        if not binary.is_file():
            raise RuntimeError(f"missing ur-socks.exe: {binary}")
        env = os.environ.copy()
        env.update(
            {
                "BIN": str(binary),
                "UR_INSTANCES": str(self.start_instances),
                "UR_BASE_PORT": str(self.base_port),
                "UR_LOCATIONS": self.locations,
                "UR_AUTO_ACCOUNTS": "1" if self.auto_accounts else "0",
                "UR_PROBE": "0",
                "UR_PROBE_RETRIES": str(self.probe_retries),
            }
        )
        print(
            f"[ur] starting {self.start_instances} socks exits on "
            f"127.0.0.1:{self.base_port}..{self.base_port + self.start_instances - 1}",
            flush=True,
        )
        return subprocess.run(
            [self._bash(), str(script), "start"],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=self.timeout,
        )

    @staticmethod
    def _proxy(port: int) -> str:
        # Playwright and Camoufox accept socks5://; requests uses PySocks.
        return f"socks5://127.0.0.1:{port}"

    @staticmethod
    def _exit_ip(proxy: str) -> str:
        session = requests.Session()
        session.trust_env = False
        try:
            for url in ("https://api.ipify.org", "https://api.ip.sb/ip"):
                try:
                    response = session.get(
                        url,
                        timeout=15,
                        proxies={"http": proxy, "https": proxy},
                    )
                    text = (response.text or "").strip()
                    if response.ok and 3 <= len(text) <= 45 and " " not in text:
                        return text
                except Exception:
                    continue
            return ""
        finally:
            session.close()

    @staticmethod
    def _dynu_ok(proxy: str) -> tuple[bool, str]:
        session = requests.Session()
        session.trust_env = False
        try:
            response = session.get(
                SIGNUP_URL,
                timeout=30,
                allow_redirects=True,
                proxies={"http": proxy, "https": proxy},
                headers={"User-Agent": "Mozilla/5.0"},
            )
            final = response.url or ""
            text = response.text or ""
            if response.status_code == 200 and "/Login" not in final and "Firstname" in text:
                return True, final
            return False, f"HTTP {response.status_code} {final}"
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"
        finally:
            session.close()

    def prepare(self) -> bool:
        try:
            result = self._run_start()
        except Exception as exc:
            print(f"[ur] start failed: {type(exc).__name__}: {exc}", flush=True)
            return False
        tail = ((result.stdout or "") + "\n" + (result.stderr or "")).strip().splitlines()
        for line in tail[-12:]:
            print(f"[ur] {line}", flush=True)
        if result.returncode != 0:
            print(f"[ur] ur_socks.sh exit={result.returncode}", flush=True)
            return False

        valid: list[dict] = []
        seen_ips: set[str] = set()
        for index in range(self.start_instances):
            proxy = self._proxy(self.base_port + index)
            ip = self._exit_ip(proxy)
            if not ip:
                print(f"[ur] {proxy} no exit ip", flush=True)
                continue
            ok, detail = self._dynu_ok(proxy)
            print(f"[ur] {proxy} exit={ip} dynu={'OK' if ok else 'FAIL'} {detail}", flush=True)
            if not ok:
                continue
            if ip in seen_ips:
                print(f"[ur] {proxy} duplicate exit {ip}, skipped", flush=True)
                continue
            seen_ips.add(ip)
            valid.append({"proxy": proxy, "ip": ip})
            if len(valid) >= self.instances:
                break
        if not valid:
            print("[ur] no usable UR exit", flush=True)
            return False
        self.proxies = valid
        self.assign = {}
        self.failures = {}
        print(f"[ur] usable exits={len(valid)}/{self.start_instances} unique", flush=True)
        return True

    def proxy_for(self, wid: int | None = None) -> str:
        if not self.proxies:
            return ""
        if wid is None:
            index = 0
        else:
            index = self.assign.get(wid, wid % len(self.proxies))
        return self.proxies[index]["proxy"]

    def current_proxy(self) -> str:
        return self.proxy_for(0)

    def _run_rotate(self, port: int, slot: int) -> subprocess.CompletedProcess:
        script = ROOT / "scripts" / "ur_socks.sh"
        binary = ROOT / "ur-socks.exe"
        env = os.environ.copy()
        env.update(
            {
                "BIN": str(binary),
                "UR_INSTANCES": str(self.start_instances),
                "UR_BASE_PORT": str(self.base_port),
                "UR_LOCATIONS": self.locations,
                "UR_AUTO_ACCOUNTS": "1" if self.auto_accounts else "0",
                "UR_PROBE": "0",
                "UR_PROBE_RETRIES": str(self.probe_retries),
            }
        )
        return subprocess.run(
            [self._bash(), str(script), "rotate", str(port), str(slot)],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=300,
        )

    def _rotate_lane(self, wid: int) -> bool:
        idx = self.assign.get(wid, wid % len(self.proxies))
        proxy = self.proxies[idx]["proxy"]
        port = int(proxy.rsplit(":", 1)[1])
        with self._rotate_lock:
            print(f"[ur] lane {wid} rate-limited -> rotate port {port}", flush=True)
            try:
                result = self._run_rotate(port, wid)
            except Exception as exc:
                print(f"[ur] rotate port {port} failed: {type(exc).__name__}: {exc}", flush=True)
                return False
            tail = ((result.stdout or "") + "\n" + (result.stderr or "")).strip().splitlines()
            for line in tail[-8:]:
                print(f"[ur] {line}", flush=True)
            if result.returncode != 0:
                print(f"[ur] rotate port {port} exit={result.returncode}", flush=True)
                return False
            ip = self._exit_ip(proxy)
            ok, detail = self._dynu_ok(proxy)
            print(f"[ur] rotate port {port} exit={ip or '?'} dynu={'OK' if ok else 'FAIL'} {detail}", flush=True)
            if ip and ok:
                self.proxies[idx] = {"proxy": proxy, "ip": ip}
                return True
            return False

    def note_failure(self, exc: BaseException, wid: int | None = None) -> None:
        msg = str(exc).lower()
        # Rotating a UR port takes tens of seconds. Only do it for actual
        # per-IP throttling/blocking; generic solver timeouts just retry the
        # same exit.
        if not any(
            hint in msg
            for hint in (
                "rate limited",
                "too many requests",
                "429",
                "quota exceeded",
                "signup page blocked",
                "dynu login failed",
            )
        ):
            return
        if wid is None or not self.proxies:
            return
        print(f"[ur] lane {wid} egress failure: {str(exc)[:180]}", flush=True)
        if self._rotate_lane(wid):
            return
        # Rotation failed: move this lane to another already-validated exit.
        with self._lock:
            if len(self.proxies) < 2:
                return
            idx = self.assign.get(wid, wid % len(self.proxies))
            self.assign[wid] = (idx + 1) % len(self.proxies)
        print(f"[ur] lane {wid} fallback -> {self.proxy_for(wid)}", flush=True)

    def close(self) -> None:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/F", "/IM", "ur-socks.exe", "/T"],
                capture_output=True,
                text=True,
                errors="replace",
            )
        else:
            subprocess.run(
                ["pkill", "-f", "ur-socks"],
                capture_output=True,
                text=True,
                errors="replace",
            )

    def label(self) -> str:
        return f"UR {len(self.proxies)} exits"
