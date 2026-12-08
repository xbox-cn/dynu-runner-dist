"""Create Dynu free accounts + free DDNS hosts + MX + short-domain upload."""
from __future__ import annotations

import argparse
import json
import os
import random
import string
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dynu_api import DynuAPI, DynuAPIError
from egress_chain import EgressChain
from signup import DynuPanelDown, create_account, verify_login_get_key
from upload import DEFAULT_API_KEY, upload_domains
from ur_egress import UREgress
from vpngate_egress import VpngateEgress
from warp_egress import WarpEgress

PROXY = "http://127.0.0.1:7897"
FREE_DOMAINS = [
    "accesscam.org",
    "camdvr.org",
    "ddnsgeek.com",
    "freeddns.org",
    "gleeze.com",
    "kozow.com",
    "ooguy.com",
]
MX_HOST = "mx.minecraft.fashion"
MX_PRIORITY = 10
DEFAULT_MAX_HOSTS = 4
PLACEHOLDER_IPV4 = "1.2.3.4"
_save_lock = threading.Lock()


def random_prefix(n: int = 10) -> str:
    first = random.choice(string.ascii_lowercase)
    rest = "".join(random.choices(string.ascii_lowercase + string.digits, k=n - 1))
    return first + rest


def find_domain(api: DynuAPI, name: str) -> dict | None:
    for item in api.dns_list():
        if (item.get("name") or "").lower() == name.lower():
            return item
    return None


def create_host(api: DynuAPI, base_domain: str, mx_host: str = MX_HOST, mx_priority: int = MX_PRIORITY, max_tries: int = 12) -> dict:
    for attempt in range(1, max_tries + 1):
        name = f"{random_prefix()}.{base_domain}"
        try:
            api.add_dns(name, PLACEHOLDER_IPV4)
        except DynuAPIError as exc:
            print(f"  add {name} failed: {exc}", flush=True)
            continue
        item = find_domain(api, name)
        if not item:
            print(f"  add {name} ok but not listed", flush=True)
            continue
        domain_id = int(item["id"])
        mx_ok = False
        for mx_try in range(3):
            try:
                api.add_mx(domain_id, mx_host, mx_priority, 300, "")
                mx_ok = True
                break
            except DynuAPIError as exc:
                print(f"  mx {name} try {mx_try + 1}: {exc}", flush=True)
                time.sleep(1)
        records = api.records(domain_id)
        mx_records = [r for r in records if r.get("recordType") == "MX"]
        if not mx_ok and not mx_records:
            print(f"  mx {name} failed", flush=True)
        return {
            "name": name,
            "id": domain_id,
            "mx_ok": mx_ok or bool(mx_records),
            "mx": mx_records,
        }
    raise RuntimeError(f"could not create host under {base_domain}")


def create_hosts(
    api: DynuAPI,
    *,
    max_hosts: int = DEFAULT_MAX_HOSTS,
    free_domains: list[str] | None = None,
    upload_key: str = DEFAULT_API_KEY,
    mx_host: str = MX_HOST,
    mx_priority: int = MX_PRIORITY,
) -> list[dict]:
    limits = api.limits()
    remaining = 0
    for item in limits:
        if item.get("domainType") == "ThirdLevel":
            remaining = int(item.get("remainingCount") or 0)
            break
    count = min(max_hosts, remaining)
    print(f"[hosts] remaining={remaining} create={count}", flush=True)
    if count <= 0:
        return []

    available = set(api.toplevel())
    domains = [d for d in (free_domains or FREE_DOMAINS) if d in available]
    if not domains:
        raise RuntimeError(f"none of the requested domains are available: {free_domains}")
    print(f"[hosts] free domains in use: {domains}", flush=True)

    # Spread the hosts across different base domains.
    chosen = random.sample(domains, k=min(count, len(domains)))
    while len(chosen) < count:
        chosen.append(random.choice(domains))

    hosts: list[dict] = []
    for base in chosen:
        host = create_host(api, base, mx_host, mx_priority)
        hosts.append(host)
        print(f"[hosts] {host['name']} mx_ok={host['mx_ok']}", flush=True)

    uploaded = 0
    for host in hosts:
        try:
            result = upload_domains([host["name"]], upload_key)
            host["upload"] = result
            if result.get("added") or result.get("duplicates"):
                uploaded += 1
            print(f"[upload] {host['name']} {json.dumps(result, ensure_ascii=False)}", flush=True)
        except Exception as exc:
            host["upload"] = {"error": str(exc)}
            print(f"[upload] {host['name']} FAILED {exc}", flush=True)
    print(f"[hosts] uploaded={uploaded}/{len(hosts)}", flush=True)
    return hosts


def save_record(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with _save_lock:
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def run_one(
    *,
    proxy: str = PROXY,
    headless: bool = False,
    captcha_mode: str = "audio",
    max_hosts: int = DEFAULT_MAX_HOSTS,
    upload_key: str = DEFAULT_API_KEY,
    mx_host: str = MX_HOST,
    mx_priority: int = MX_PRIORITY,
    out_dir: Path = Path("out"),
) -> dict:
    print("=" * 60, flush=True)
    account = create_account(proxy=proxy, headless=headless, captcha_mode=captcha_mode)
    if not account.get("verification_link"):
        raise RuntimeError(
            "no Dynu verification link: "
            f"subject={account.get('mail_subject')!r} "
            f"mail_error={account.get('mail_error')!r}"
        )
    print(f"[flow] verify {account['email']}", flush=True)
    api_key = verify_login_get_key(account, proxy=proxy, headless=True)
    print(f"[flow] api key {api_key[:6]}...{api_key[-4:]}", flush=True)
    api = DynuAPI(api_key, proxy=proxy)
    hosts = create_hosts(api, max_hosts=max_hosts, upload_key=upload_key, mx_host=mx_host, mx_priority=mx_priority)
    record = {
        "email": account["email"],
        "mail_token": account["mail_token"],
        "username": account["username"],
        "password": account["password"],
        "api_key": api_key,
        "verification_link": account["verification_link"],
        "hosts": hosts,
        "mx_host": mx_host,
        "mx_priority": mx_priority,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    save_record(out_dir / "accounts.jsonl", record)
    for host in hosts:
        save_record(out_dir / "domains.jsonl", {
            "domain": host["name"],
            "mx": mx_host,
            "priority": mx_priority,
            "email": account["email"],
            "upload": host.get("upload"),
        })
    return record


def account_complete(rec: dict, max_hosts: int) -> bool:
    expected = min(max_hosts, DEFAULT_MAX_HOSTS)
    hosts = rec.get("hosts") or []
    if len(hosts) < expected:
        return False
    for host in hosts:
        up = host.get("upload") or {}
        if not (up.get("added") or up.get("duplicates")):
            return False
    return True


def lane_worker(lane: int, args, out: Path, egress=None, stop=None) -> dict:
    target = args.count
    max_attempts = args.max_attempts or target * 4
    successes = 0
    attempts = 0
    while successes < target and attempts < max_attempts:
        if stop is not None and stop.is_set():
            break
        attempts += 1
        proxy = egress.begin_attempt(lane) if egress else args.proxy
        print(f"[w{lane}] attempt {attempts}/{max_attempts} success={successes}/{target} proxy={proxy or 'direct'}", flush=True)
        if args.account_delay > 0:
            time.sleep(random.uniform(0, args.account_delay))
        failed = None
        try:
            rec = run_one(
                proxy=proxy,
                headless=args.headless,
                captcha_mode=args.captcha_mode,
                max_hosts=args.max_per_account,
                upload_key=args.upload_key,
                mx_host=args.mx,
                mx_priority=args.mx_priority,
                out_dir=out,
            )
            if account_complete(rec, args.max_per_account):
                successes += 1
                print(f"[w{lane}] OK {rec['email']} hosts={len(rec['hosts'])} success={successes}/{target}", flush=True)
            else:
                print(f"[w{lane}] PARTIAL {rec['email']} hosts={len(rec['hosts'])}", flush=True)
        except DynuPanelDown as exc:
            print(f"[w{lane}] STOP {type(exc).__name__}: {exc}", flush=True)
            if stop is not None:
                stop.set()
            break
        except Exception as exc:
            failed = exc
            print(f"[w{lane}] FAILED {type(exc).__name__}: {exc}", flush=True)
        finally:
            if egress:
                egress.end_attempt(lane)
        if failed is not None and egress:
            egress.note_failure(failed, lane)
    return {"lane": lane, "successes": successes, "attempts": attempts, "target": target}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--accounts", type=int, default=1, help="legacy serial total when --count is 0")
    ap.add_argument("--workers", type=int, default=1, help="concurrent lanes")
    ap.add_argument("--count", type=int, default=0, help="successful accounts per lane (0 = legacy --accounts)")
    ap.add_argument("--max-attempts", type=int, default=0, help="attempts per lane (default count*4)")
    ap.add_argument("--solver-cooldown", type=float, default=0.0, help="0 = concurrent; >0 serializes solves with cooldown")
    ap.add_argument("--account-delay", type=float, default=0.0, help="max random delay before each account attempt")
    ap.add_argument("--proxy", default=PROXY, help='proxy URL, "" for direct')
    ap.add_argument("--egress", choices=["auto", "chain", "warp", "vpngate", "ur", "direct"], default="auto", help="auto=local-first/WARP; chain=direct->WARP->VPNGate->UR; warp=WARP; vpngate=OpenVPN; ur=URnetwork SOCKS5; direct")
    ap.add_argument("--warp-fallback", action="store_true", help="start on the local IP; switch to WARP after the first rate limit")
    ap.add_argument("--warp-core", default="awg", help="WARP protocol chain start: awg / masque-h2 / wg / masque")
    ap.add_argument("--warp-port", type=int, default=7890, help="local mixed-port for the fallback WARP egress")
    ap.add_argument("--warp-script", default="scripts/setup_egress.ps1", help="path to setup_egress.ps1")
    ap.add_argument("--vpngate-nodes", type=int, default=100, help="VPNGate nodes to fetch")
    ap.add_argument("--vpngate-countries", default="", help="VPNGate country whitelist, comma separated")
    ap.add_argument("--vpngate-min-valid", type=int, default=1)
    ap.add_argument("--vpngate-validate-max", type=int, default=6)
    ap.add_argument("--vpngate-timeout", type=int, default=45)
    ap.add_argument("--vpngate-pool-rounds", type=int, default=2)
    ap.add_argument("--ur-instances", type=int, default=3)
    ap.add_argument("--ur-base-port", type=int, default=9101)
    ap.add_argument("--ur-locations", default="United States,Germany,United Kingdom,Canada,France,Netherlands,Japan,Singapore")
    ap.add_argument("--ur-probe-retries", type=int, default=2)
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--captcha-mode", choices=["audio", "image", "auto"], default="audio")
    ap.add_argument("--max-per-account", type=int, default=DEFAULT_MAX_HOSTS)
    ap.add_argument("--upload-key", default=DEFAULT_API_KEY)
    ap.add_argument("--mx", default=MX_HOST)
    ap.add_argument("--mx-priority", type=int, default=MX_PRIORITY)
    ap.add_argument("--out-dir", default="out")
    args = ap.parse_args()

    os.environ["DYNU_SOLVER_COOLDOWN"] = str(args.solver_cooldown)
    out = Path(args.out_dir)
    if args.egress == "direct":
        args.proxy = ""

    egress = None
    need_prepare = False
    if args.egress == "chain":
        egress = EgressChain(
            warp_core=args.warp_core,
            warp_port=args.warp_port,
            warp_script=args.warp_script,
            vpngate_nodes=args.vpngate_nodes,
            vpngate_countries=args.vpngate_countries,
            vpngate_validate_max=args.vpngate_validate_max,
            vpngate_pool_rounds=args.vpngate_pool_rounds,
            ur_instances=args.ur_instances,
            ur_base_port=args.ur_base_port,
            ur_locations=args.ur_locations,
            ur_probe_retries=args.ur_probe_retries,
        )
        need_prepare = True
    elif args.egress == "vpngate":
        egress = VpngateEgress(
            nodes=args.vpngate_nodes,
            countries=args.vpngate_countries,
            min_valid=args.vpngate_min_valid,
            max_validate=args.vpngate_validate_max,
            timeout=args.vpngate_timeout,
            pool_rounds=args.vpngate_pool_rounds,
        )
        need_prepare = True
    elif args.egress == "ur":
        egress = UREgress(
            instances=args.ur_instances,
            base_port=args.ur_base_port,
            locations=args.ur_locations,
            probe_retries=args.ur_probe_retries,
        )
        need_prepare = True
    elif args.egress == "warp" and not args.proxy:
        egress = WarpEgress(core=args.warp_core, port=args.warp_port, script=args.warp_script)
        need_prepare = True
    elif args.egress == "auto" and args.warp_fallback and not args.proxy:
        egress = WarpEgress(core=args.warp_core, port=args.warp_port, script=args.warp_script)
    elif args.warp_fallback and args.proxy:
        print("[warp] explicit --proxy set; WARP fallback disabled", flush=True)

    if need_prepare and egress is not None:
        if not egress.prepare():
            print(f"[egress] {args.egress} prepare failed", flush=True)
            return 2

    try:
        if args.count > 0:
            workers = max(1, min(16, args.workers))
            label = egress.label() if egress else (args.proxy or "direct")
            print(f"[ga] workers={workers} count={args.count} max_attempts={args.max_attempts or args.count * 4} egress={label}", flush=True)
            stop = threading.Event()
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(lane_worker, i + 1, args, out, egress, stop) for i in range(workers)]
                results = [f.result() for f in futures]
            successes = sum(r["successes"] for r in results)
            target = sum(r["target"] for r in results)
            attempts = sum(r["attempts"] for r in results)
            print(f"\nSUMMARY workers={workers} target={target} successes={successes} attempts={attempts}", flush=True)
            print("LANES " + json.dumps(results, ensure_ascii=False), flush=True)
            return 0 if successes == target else 1

        ok = 0
        for i in range(1, args.accounts + 1):
            print(f"\n### account {i}/{args.accounts}", flush=True)
            proxy = egress.proxy_for(0) if egress else args.proxy
            try:
                rec = run_one(
                    proxy=proxy,
                    headless=args.headless,
                    captcha_mode=args.captcha_mode,
                    max_hosts=args.max_per_account,
                    upload_key=args.upload_key,
                    mx_host=args.mx,
                    mx_priority=args.mx_priority,
                    out_dir=out,
                )
                ok += 1
                print(f"### account {i} done: {rec['email']} hosts={len(rec['hosts'])}", flush=True)
            except DynuPanelDown as exc:
                print(f"### STOP: {type(exc).__name__}: {exc}", flush=True)
                break
            except Exception as exc:
                print(f"### account {i} FAILED: {type(exc).__name__}: {exc}", flush=True)
                if egress:
                    egress.note_failure(exc, 0)
        print(f"\nSUMMARY ok={ok}/{args.accounts}", flush=True)
        return 0 if ok == args.accounts else 1
    finally:
        if egress is not None:
            egress.close()


if __name__ == "__main__":
    raise SystemExit(main())
