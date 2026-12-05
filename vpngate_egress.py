"""VPNGate egress (OpenVPN) for the Dynu runner.

Ported from TwReg `twreg/vpngate.py`:
  * fetch the VPNGate public node list (CSV with base64 OpenVPN configs)
  * TCP-precheck, then connect nodes in latency order
  * verify the exit IP actually changed and the Dynu signup page is reachable
  * pin GitHub / mail / Dynu routes to the original gateway so the runner
    itself does not disappear into the tunnel
  * disable IPv6 so the browser cannot leak around the IPv4 tunnel

OpenVPN is an IP tunnel, not a proxy. While active the app talks directly
(proxy=""); the tunnel carries the traffic. Blacklist/whitelist reporting is
intentionally not ported.
"""

from __future__ import annotations

import base64
import csv
import ipaddress
import io
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

import requests

API_URL = "https://www.vpngate.net/api/iphone/"
WORKDIR = Path(__file__).resolve().parent.parent / "vpngate-data"
OVPN_FILE = WORKDIR / "current.ovpn"
AUTH_FILE = WORKDIR / "auth.txt"
LOG_FILE = WORKDIR / "openvpn.log"
DYNU_SIGNUP_URL = "https://www.dynu.com/en-US/ControlPanel/CreateAccount"

DEFAULT_BYPASS_HOSTS = [
    "github.com", "api.github.com", "codeload.github.com",
    "objects.githubusercontent.com", "pipelines.actions.githubusercontent.com",
    "results-receiver.actions.githubusercontent.com", "actions.githubusercontent.com",
    "raw.githubusercontent.com", "pypi.org", "files.pythonhosted.org",
    "huggingface.co", "cdn-lfs.huggingface.co",
    "mail.niceidc.cn", "minecraft.lc",
    "mail.minecraft.fashion", "jsip.us",
    "www.dynu.com", "dynu.com", "api.ipify.org", "api.ip.sb",
]

EXIT_ECHO_URLS = (
    "https://api.ip.sb/ip",
    "https://api.ipify.org",
    "https://cloudflare.com/cdn-cgi/trace",
)
DYNU_TEST_URLS = (
    DYNU_SIGNUP_URL,
    "https://www.dynu.com/",
)


class _Logger:
    def _emit(self, level: str, message: str) -> None:
        print(f"[vpngate] {level} {message}", flush=True)

    def debug(self, message: str) -> None:
        self._emit("DEBUG", message)

    def info(self, message: str) -> None:
        self._emit("INFO", message)

    def success(self, message: str) -> None:
        self._emit("OK", message)

    def warning(self, message: str) -> None:
        self._emit("WARN", message)

    def error(self, message: str) -> None:
        self._emit("ERROR", message)


logger = _Logger()


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _int(value, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except Exception:
        return default


def openvpn_path() -> Optional[str]:
    explicit = _env("VPNGATE_OPENVPN")
    if explicit and Path(explicit).is_file():
        return explicit
    for name in ("openvpn", "openvpn.exe"):
        found = shutil.which(name)
        if found:
            return found
    for candidate in (r"C:\Program Files\OpenVPN\bin\openvpn.exe",
                      r"C:\Program Files (x86)\OpenVPN\bin\openvpn.exe"):
        if Path(candidate).is_file():
            return candidate
    return None


def _country_hist(nodes: list[dict]) -> dict:
    hist: dict = {}
    for node in nodes:
        hist[node["country"]] = hist.get(node["country"], 0) + 1
    return dict(sorted(hist.items(), key=lambda kv: -kv[1])[:6])


def fetch_nodes(limit: int = 100, countries: Optional[list] = None,
                timeout: int = 60) -> list[dict]:
    try:
        response = requests.get(API_URL, timeout=timeout,
                                headers={"User-Agent": "Mozilla/5.0"},
                                proxies={"http": None, "https": None})
        response.raise_for_status()
        text = response.text
    except Exception as exc:
        logger.warning(f"拉取 VPNGate 节点失败: {type(exc).__name__}: {exc}")
        return []

    rows = list(csv.reader(io.StringIO("\n".join(text.splitlines()[2:]))))
    want = {c.upper() for c in countries} if countries else None
    out = []
    for row in rows:
        if len(row) < 15 or not row[14].strip():
            continue
        cc = (row[6] or "").strip().upper()
        if want and cc not in want:
            continue
        out.append({
            "host": row[0].strip(),
            "ip": row[1].strip(),
            "score": _int(row[2]),
            "ping": _int(row[3]),
            "country": cc,
            "sessions": _int(row[7]),
            "config_b64": row[14].strip(),
        })
        if len(out) >= limit:
            break
    logger.info(f"VPNGate 节点: {len(out)} 个"
                + (f"（国家 {sorted(want)}）" if want else "")
                + f"；分布 {_country_hist(out)}")
    return out


def speed_test(nodes: list[dict], timeout: float = 10.0, workers: int = 24,
               port: int = 443) -> list[dict]:
    import concurrent.futures as cf

    def probe(node: dict):
        started = time.time()
        sock = socket.socket()
        sock.settimeout(timeout)
        try:
            sock.connect((node["ip"], port))
            node["rtt_ms"] = int((time.time() - started) * 1000)
            return node
        except Exception:
            return None
        finally:
            try:
                sock.close()
            except Exception:
                pass

    if not nodes:
        return []
    with cf.ThreadPoolExecutor(max_workers=min(workers, len(nodes))) as pool:
        alive = [n for n in pool.map(probe, nodes) if n]
    alive.sort(key=lambda n: n["rtt_ms"])
    if alive:
        head = ", ".join(f"{n['country']} {n['ip']}({n['rtt_ms']}ms)" for n in alive[:5])
        logger.info(f"VPNGate TCP 预筛: {len(alive)}/{len(nodes)} 可连；最快: {head}")
    else:
        logger.warning(f"VPNGate TCP 预筛: {len(nodes)} 个节点全部连不上")
    return alive


def probe_exit_ip(timeout: int = 12) -> tuple[Optional[str], str]:
    for url in EXIT_ECHO_URLS:
        try:
            response = requests.get(url, timeout=timeout,
                                    headers={"User-Agent": "curl/8.4.0"},
                                    proxies={"http": None, "https": None})
            text = response.text.strip()
            if "cdn-cgi/trace" in url:
                ip = dict(line.split("=", 1) for line in text.splitlines()
                          if "=" in line).get("ip")
            else:
                ip = text.split()[0] if text else None
            if ip and 3 <= len(ip) <= 45 and " " not in ip:
                return ip, url.split("/")[2]
        except Exception as exc:
            logger.debug(f"出口回显 {url} 失败: {type(exc).__name__}")
    return None, ""


def ipv6_exit_ip(timeout: int = 12) -> Optional[str]:
    try:
        response = requests.get("https://api6.ipify.org", timeout=timeout,
                                headers={"User-Agent": "curl/8.4.0"},
                                proxies={"http": None, "https": None})
        text = response.text.strip()
        if ":" in text and len(text) <= 45:
            return text
    except Exception:
        pass
    return None


def dynu_reachable(timeout: int = 20) -> tuple[bool, str]:
    """True if the Dynu signup form is served through the current tunnel."""
    details: list[str] = []
    for url in DYNU_TEST_URLS:
        for attempt in range(2):
            try:
                response = requests.get(
                    url,
                    timeout=timeout,
                    allow_redirects=True,
                    proxies={"http": None, "https": None},
                    headers={"User-Agent": "Mozilla/5.0"},
                )
                code = response.status_code
                final = response.url or ""
                text = response.text or ""
                details.append(f"{url} → HTTP {code} {final}")
                if (
                    code == 200
                    and "/Login" not in final
                    and "Firstname" in text
                ):
                    return True, f"{url} → HTTP {code}"
                if code < 500 and "Firstname" not in text and "/Login" in final:
                    break
            except Exception as exc:
                details.append(f"{url} → {type(exc).__name__}")
                if attempt == 0:
                    time.sleep(0.7)
    logger.warning("VPNGate Dynu 探活失败: " + "; ".join(details))
    return False, "; ".join(details)


def disable_ipv6_fully() -> str:
    if sys.platform != "win32":
        return "非 Windows，跳过"
    ps = (
        "try { Disable-NetAdapterBinding -Name '*' -ComponentID ms_tcpip6 "
        "-ErrorAction SilentlyContinue } catch {}; "
        "Get-NetRoute -DestinationPrefix '::/0' -ErrorAction SilentlyContinue | "
        "Remove-NetRoute -Confirm:$false -ErrorAction SilentlyContinue; "
        "$b=(Get-NetAdapterBinding -ComponentID ms_tcpip6 -ErrorAction SilentlyContinue | "
        "Where-Object {$_.Enabled -eq $true} | Measure-Object).Count; "
        "$r=(Get-NetRoute -DestinationPrefix '::/0' -ErrorAction SilentlyContinue | "
        "Measure-Object).Count; Write-Output \"v6_bind=$b v6_routes=$r\""
    )
    try:
        result = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                                capture_output=True, text=True, errors="replace",
                                timeout=60)
        info = ((result.stdout or "").strip().splitlines() or [""])[-1]
        logger.info(f"VPNGate IPv6 已处理: {info or '(无输出)'}")
        return info
    except Exception as exc:
        logger.warning(f"VPNGate 禁用 IPv6 失败(忽略): {type(exc).__name__}: {exc}")
        return f"失败 {type(exc).__name__}"


def _default_gateway() -> Optional[str]:
    if sys.platform != "win32":
        return None
    try:
        out = subprocess.run(["route", "print", "0.0.0.0"], capture_output=True,
                             text=True, errors="replace").stdout
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[0] == "0.0.0.0" and parts[1] == "0.0.0.0":
                return parts[2]
    except Exception as exc:
        logger.debug(f"取默认网关失败: {exc}")
    return None


def _resolve_hosts(hosts: list[str]) -> list[str]:
    ips = []
    for host in hosts:
        try:
            hits = {ai[4][0] for ai in socket.getaddrinfo(host, None, socket.AF_INET)}
        except Exception:
            try:
                ipaddress.ip_address(host)
                hits = {host}
            except Exception:
                continue
        ips.extend(sorted(hits))
    return sorted(set(ips))


def _pin_bypass_routes(hosts: list[str], gateway: Optional[str] = None) -> int:
    if sys.platform != "win32":
        return 0
    gateway = gateway or _default_gateway()
    if not gateway:
        logger.warning("VPNGate 未取到默认网关，跳过 bypass 路由（runner 连接可能被隧道带走）")
        return 0
    pinned = 0
    for ip in _resolve_hosts(hosts):
        result = subprocess.run(
            ["route", "add", ip, "mask", "255.255.255.255", gateway, "metric", "1"],
            capture_output=True, text=True, errors="replace")
        if result.returncode == 0:
            pinned += 1
    if pinned:
        logger.info(f"VPNGate 已把 {pinned} 条 runner 地址钉回原网关 {gateway}")
    return pinned


def write_config(node: dict) -> Path:
    WORKDIR.mkdir(parents=True, exist_ok=True)
    config = base64.b64decode(node["config_b64"]).decode("utf-8", "replace")
    OVPN_FILE.write_text(config, encoding="utf-8")
    return OVPN_FILE


def _log_tail(lines: int = 12) -> str:
    try:
        content = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
        tail = [line.strip() for line in content[-lines:] if line.strip()]
        return " | ".join(tail)[-700:]
    except Exception:
        return ""


def _kill(proc: Optional[subprocess.Popen]) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except Exception:
                proc.kill()
    except Exception:
        pass


def disconnect() -> None:
    """Kill OpenVPN and wait until the process is really gone, so the next
    egress mode never starts on top of a half-dead tunnel."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/IM", "openvpn.exe", "/T"],
                       capture_output=True, text=True, errors="replace")
        for _ in range(20):
            check = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq openvpn.exe"],
                capture_output=True, text=True, errors="replace")
            if "openvpn.exe" not in (check.stdout or "").lower():
                break
            time.sleep(0.5)
    else:
        subprocess.run(["pkill", "-f", "openvpn"], capture_output=True, text=True)
        time.sleep(0.5)


def _bypass_hosts() -> list[str]:
    raw = _env("VPNGATE_BYPASS_HOSTS")
    return [x.strip() for x in raw.replace(";", ",").split(",") if x.strip()] \
        if raw else list(DEFAULT_BYPASS_HOSTS)


def connect(node: dict, timeout: int = 60,
            dynu_check: bool = True) -> tuple[bool, str]:
    if sys.platform != "win32":
        return False, "VPNGate/OpenVPN 目前只支持 Windows runner"
    exe = openvpn_path()
    if not exe:
        return False, "未找到 openvpn（先安装 OpenVPN）"

    ovpn = write_config(node)
    WORKDIR.mkdir(parents=True, exist_ok=True)

    bypass = _bypass_hosts()
    gateway = _default_gateway()
    # Pin before the tunnel comes up, then again after OpenVPN installs routes.
    _pin_bypass_routes(bypass, gateway)

    log = open(LOG_FILE, "a", encoding="utf-8", errors="replace")
    log.write(f"\n===== {node['country']} {node['ip']} {time.strftime('%H:%M:%S')} =====\n")
    log.flush()
    # VPNGate's current public relays expect the documented vpn/vpn account.
    AUTH_FILE.write_text("vpn\nvpn\n", encoding="utf-8")
    cmd = [exe, "--config", str(ovpn), "--verb", "3",
           "--remote-cert-tls", "server",
           "--verify-x509-name", "opengw.net", "name",
           "--tls-version-min", "1.2",
           "--tls-cipher", "DEFAULT:@SECLEVEL=1",
           "--data-ciphers", "AES-256-GCM:AES-128-GCM:AES-128-CBC:AES-256-CBC",
           "--auth-user-pass", str(AUTH_FILE),
           "--auth-nocache"]
    proc = subprocess.Popen(cmd, stdout=log, stderr=log,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    baseline, baseline_src = probe_exit_ip()
    logger.info(f"VPNGate 连接前基线 IP={baseline or '?'}（{baseline_src or '?'}）")
    deadline = time.time() + timeout
    ip = ""
    while time.time() < deadline:
        if proc.poll() is not None:
            _kill(proc)
            return False, f"openvpn 退出 code={proc.returncode} {_log_tail()}"
        current, _ = probe_exit_ip()
        if current and (not baseline or current != baseline):
            ip = current
            break
        time.sleep(2)
    if not ip:
        _kill(proc)
        return False, f"{timeout}s 内隧道未生效（基线 {baseline}）{_log_tail()}"
    if node.get("ip") and ip != node["ip"]:
        logger.warning(f"VPNGate 出口 {ip} 与节点 {node['ip']} 不一致（多出口节点，继续）")
    else:
        logger.success(f"VPNGate 出口校验通过: {baseline} → {ip}")

    v6 = ipv6_exit_ip()
    if v6:
        logger.warning(f"检测到 IPv6 泄漏（{v6}），摘除 IPv6")
        disable_ipv6_fully()
    else:
        logger.info("VPNGate IPv6 泄漏检查：无可用 IPv6 出口")

    if dynu_check:
        ok, detail = dynu_reachable()
        if not ok:
            _kill(proc)
            return False, f"隧道已起但 Dynu 注册页不可达（{detail}）"
        logger.success(f"VPNGate Dynu 校验通过: {detail}")

    _pin_bypass_routes(bypass, gateway)
    logger.success(f"VPNGate 已连接: {node['country']} {node['ip']} → 出口 {ip}"
                   f"（ping={node['ping']}ms 会话={node['sessions']}）")
    return True, ip


def prepare_pool(nodes: int = 100, countries: Optional[list] = None,
                 min_valid: int = 3, max_validate: int = 12,
                 timeout: int = 45, pool_rounds: int = 4) -> list[dict]:
    """Fetch -> TCP precheck -> connect-validate, before registration starts.

    Repeats the whole pool fetch up to `pool_rounds` times while zero nodes
    validate. Returns as soon as at least one node passes (or `min_valid`
    nodes are collected); only after every round is empty does the caller
    fall back to WARP.
    """
    import random

    rounds = max(1, pool_rounds or _int(_env("VPNGATE_POOL_ROUNDS", "4"), 4))
    target = max(1, min_valid)

    for pool_round in range(1, rounds + 1):
        raw = fetch_nodes(nodes, countries)
        pool = speed_test(raw)
        if not pool:
            logger.warning(f"VPNGate 第 {pool_round}/{rounds} 轮筛选: "
                           f"0 个可连节点，重新拉取")
            time.sleep(5)
            continue

        random.shuffle(pool)
        limit = len(pool) if max_validate <= 0 else min(len(pool), max_validate)
        logger.info(f"VPNGate 第 {pool_round}/{rounds} 轮筛选: 候选 {len(pool)} 个，"
                    f"最多验证 {limit} 个，目标 {target} 个可用")
        validated: list[dict] = []
        for index, node in enumerate(pool[:limit], 1):
            logger.info(f"VPNGate 筛选 {index}/{limit}: {node['country']} {node['ip']}")
            ok, info = connect(node, timeout=timeout)
            if ok:
                node["exit"] = info
                validated.append(node)
                logger.success(f"VPNGate 可用节点 {len(validated)}: "
                               f"{node['country']} {node['ip']} → {info}")
            else:
                logger.warning(f"VPNGate 不可用: {info}")
            disconnect()
            if len(validated) >= target:
                break
            time.sleep(1)

        if validated:
            logger.success(f"VPNGate 第 {pool_round}/{rounds} 轮筛选完成: "
                           f"{len(validated)} 个可用节点")
            return validated
        logger.warning(f"VPNGate 第 {pool_round}/{rounds} 轮筛选完成: "
                       f"0 个可用节点，重新拉取")
        time.sleep(5)

    logger.error(f"VPNGate 连续 {rounds} 轮筛选均为 0 个可用节点")
    return []


def bring_up(nodes: int = 100, countries: Optional[list] = None,
             attempts: int = 12, timeout: int = 45) -> tuple[bool, str]:
    import random

    if _env("VPNGATE_ENABLED", "1").lower() in ("0", "false", "no", "off"):
        return False, "VPNGate 已禁用"
    if sys.platform != "win32":
        return False, "VPNGate/OpenVPN 目前只支持 Windows runner"
    if not openvpn_path():
        return False, "未找到 openvpn"

    min_nodes = max(1, _int(_env("VPNGATE_MIN_NODES", "10"), 10))
    fetch_rounds = max(1, _int(_env("VPNGATE_FETCH_ROUNDS", "4"), 4))
    pool: list[dict] = []
    for round_index in range(1, fetch_rounds + 1):
        raw = fetch_nodes(nodes, countries)
        pool = speed_test(raw)
        if len(pool) >= min_nodes or round_index >= fetch_rounds:
            break
        logger.warning(f"VPNGate 可连节点仅 {len(pool)} 个（< {min_nodes}），"
                       f"重新拉取（第 {round_index}/{fetch_rounds} 轮）")
        time.sleep(5)
    if not pool:
        return False, "VPNGate 节点池为空（TCP 预筛全部失败）"

    random.shuffle(pool)
    limit = min(len(pool), max(1, attempts))
    logger.info(f"VPNGate 候选节点 {len(pool)} 个（已打乱），"
                f"开始逐个连接 + Dynu 校验，本次最多试 {limit} 个")
    for index, node in enumerate(pool[:limit], 1):
        logger.info(f"VPNGate 尝试 {index}/{limit}: {node['country']} {node['ip']}")
        ok, info = connect(node, timeout=timeout)
        if ok:
            return True, info
        logger.warning(f"VPNGate 节点失败: {info}")
        disconnect()
        time.sleep(2)
    return False, f"VPNGate 候选 {limit} 个节点全部失败"


class VpngateEgress:
    """One OpenVPN tunnel shared by all lanes.

    The app uses proxy="" (direct) because the tunnel is IP-level. On repeated
    Dynu/Google blocks the controller disconnects and moves to the next
    validated node.
    """

    def __init__(
        self,
        *,
        nodes: int = 100,
        countries: str = "",
        min_valid: int = 1,
        max_validate: int = 6,
        timeout: int = 45,
        pool_rounds: int = 2,
        rotate_after: int = 3,
    ) -> None:
        self.nodes = nodes
        self.countries = [
            c.strip().upper()
            for c in countries.replace(";", ",").split(",")
            if c.strip()
        ] or None
        self.min_valid = max(1, min_valid)
        self.max_validate = max(1, max_validate)
        self.timeout = timeout
        self.pool_rounds = max(1, pool_rounds)
        self.rotate_after = max(1, rotate_after)
        self.pool: list[dict] = []
        self.index = 0
        self.node: Optional[dict] = None
        self.exit_ip = ""
        self.failures = 0
        self._lock = threading.Lock()

    def prepare(self) -> bool:
        pool = prepare_pool(
            nodes=self.nodes,
            countries=self.countries,
            min_valid=self.min_valid,
            max_validate=self.max_validate,
            timeout=self.timeout,
            pool_rounds=self.pool_rounds,
        )
        if not pool:
            logger.error("VPNGate 没有可用节点")
            return False
        self.pool = pool
        self.index = 0
        return self._connect_next()

    def _connect_next(self) -> bool:
        while self.index < len(self.pool):
            node = self.pool[self.index]
            self.index += 1
            logger.warning(
                f"VPNGate 使用节点 {self.index}/{len(self.pool)}: "
                f"{node['country']} {node['ip']}"
            )
            ok, info = connect(node, timeout=self.timeout)
            if ok:
                self.node = node
                self.exit_ip = info
                self.failures = 0
                logger.success(f"VPNGate 出口就绪: {info}")
                return True
            logger.warning(f"VPNGate 节点连接失败: {info}")
            disconnect()
        return False

    def proxy_for(self, wid: int | None = None) -> str:
        return ""

    def current_proxy(self) -> str:
        return ""

    def note_failure(self, exc: BaseException, wid: int | None = None) -> None:
        from warp_egress import needs_warp

        if not needs_warp(exc):
            return
        with self._lock:
            self.failures += 1
            logger.warning(
                f"VPNGate 出口失败计数 {self.failures}/{self.rotate_after}: "
                f"{type(exc).__name__}: {str(exc)[:160]}"
            )
            if self.failures < self.rotate_after:
                return
            self.failures = 0
        self.rotate()

    def rotate(self) -> bool:
        with self._lock:
            logger.warning("VPNGate 更换节点")
            self.node = None
            self.exit_ip = ""
            disconnect()
            return self._connect_next()

    def close(self) -> None:
        disconnect()

    def label(self) -> str:
        return f"VPNGate {self.exit_ip or '(connecting)'}"


def main(argv: Optional[list[str]] = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog="python vpngate_egress.py")
    parser.add_argument("--up", action="store_true", help="建立 VPNGate 出口")
    parser.add_argument("--down", action="store_true", help="断开 VPNGate")
    parser.add_argument("--nodes", type=int, default=int(_env("VPNGATE_NODES", "100") or 100))
    parser.add_argument("--attempts", type=int,
                        default=int(_env("VPNGATE_ATTEMPTS", "12") or 12))
    parser.add_argument("--countries", default=_env("VPNGATE_COUNTRIES"))
    parser.add_argument("--timeout", type=int, default=int(_env("VPNGATE_TIMEOUT", "45") or 45))
    args = parser.parse_args(argv)

    if args.down:
        disconnect()
        print("vpngate down")
        return 0
    countries = [c.strip().upper() for c in args.countries.replace(";", ",").split(",")
                 if c.strip()] or None
    ok, info = bring_up(args.nodes, countries, args.attempts, args.timeout)
    if ok:
        print(f"PROXY_SERVER=direct")
        print(f"VPNGATE_EXIT_IP={info}")
        return 0
    logger.error(f"VPNGate 不可用: {info}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
