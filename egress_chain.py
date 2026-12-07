"""Sequential egress chain: direct -> WARP -> VPNGate -> UR.

The first rate-limit/signup-block failure advances to the next provider. A
provider that cannot be prepared is skipped immediately. The chain starts
direct because the fixed same-browser signup path works there.
"""
from __future__ import annotations

import threading
import time

from ur_egress import UREgress
from vpngate_egress import VpngateEgress
from warp_egress import WarpEgress, needs_warp

ORDER = ("direct", "warp", "vpngate", "ur")


class EgressChain:
    def __init__(
        self,
        *,
        warp_core: str = "awg",
        warp_port: int = 7890,
        warp_script: str = "scripts/setup_egress.ps1",
        vpngate_nodes: int = 100,
        vpngate_countries: str = "",
        vpngate_validate_max: int = 4,
        vpngate_pool_rounds: int = 2,
        ur_instances: int = 3,
        ur_base_port: int = 9101,
        ur_locations: str = (
            "United States,Germany,United Kingdom,Canada,France,"
            "Netherlands,Japan,Singapore"
        ),
        ur_probe_retries: int = 2,
    ) -> None:
        self.mode = "direct"
        self.index = 0
        self.proxy = ""
        self.warp = None
        self.vpngate = None
        self.ur = None
        self.switching = False
        self.exhausted = False
        self.active: set[int] = set()
        self._lock = threading.RLock()
        self._ready = threading.Event()
        self._ready.set()
        self._warp_core = warp_core
        self._warp_port = warp_port
        self._warp_script = warp_script
        self._vpngate_nodes = vpngate_nodes
        self._vpngate_countries = vpngate_countries
        self._vpngate_validate_max = vpngate_validate_max
        self._vpngate_pool_rounds = vpngate_pool_rounds
        self._ur_instances = ur_instances
        self._ur_base_port = ur_base_port
        self._ur_locations = ur_locations
        self._ur_probe_retries = ur_probe_retries

    def prepare(self) -> bool:
        print("[chain] egress=direct (failover: WARP -> VPNGate -> UR)", flush=True)
        return True

    def _wait(self) -> None:
        if self.switching:
            self._ready.wait(timeout=900)

    def _proxy_locked(self, wid: int | None = None) -> str:
        if self.mode == "ur" and self.ur is not None:
            return self.ur.proxy_for(wid)
        if self.mode == "warp" and self.warp is not None:
            return self.warp.proxy_for(wid)
        return ""

    def begin_attempt(self, wid: int) -> str:
        while True:
            self._ready.wait(timeout=900)
            with self._lock:
                if not self.switching:
                    self.active.add(wid)
                    return self._proxy_locked(wid)
            time.sleep(0.2)

    def end_attempt(self, wid: int) -> None:
        with self._lock:
            self.active.discard(wid)

    def proxy_for(self, wid: int | None = None) -> str:
        self._wait()
        return self._proxy_locked(wid)

    def current_proxy(self) -> str:
        return self.proxy_for(0)

    def note_failure(self, exc: BaseException, wid: int | None = None) -> None:
        if self.exhausted:
            return
        if self.mode == "ur" and self.ur is not None:
            self.ur.note_failure(exc, wid)
            return
        if not needs_warp(exc):
            return
        with self._lock:
            if self.switching:
                return
            target = ORDER[min(self.index + 1, len(ORDER) - 1)]
            if target == self.mode:
                return
            self.switching = True
            self._ready.clear()
        try:
            # Let in-flight registrations finish on the current egress before
            # tearing it down. A lane that has already submitted the signup
            # may still be waiting for mail / creating hosts.
            deadline = time.time() + 420
            while True:
                with self._lock:
                    remaining = set(self.active)
                if not remaining:
                    break
                if time.time() >= deadline:
                    print(f"[chain] switch wait timeout; active lanes={sorted(remaining)}", flush=True)
                    break
                time.sleep(0.5)
            print(f"[chain] active lanes drained; switching to {target}", flush=True)
            self._advance(target)
        finally:
            self.switching = False
            self._ready.set()

    def _advance(self, target: str) -> None:
        print(f"[chain] switch {self.mode} -> {target}: preparing", flush=True)
        if target == "warp":
            try:
                self.warp = WarpEgress(
                    core=self._warp_core,
                    port=self._warp_port,
                    script=self._warp_script,
                )
                if self.warp.prepare():
                    self.mode = "warp"
                    self.index = ORDER.index("warp")
                    self.proxy = self.warp.proxy
                    print(f"[chain] active=WARP {self.proxy}", flush=True)
                    return
            except Exception as exc:
                print(f"[chain] WARP prepare failed: {type(exc).__name__}: {exc}", flush=True)
            self.index = ORDER.index("vpngate")
            return self._advance("vpngate")

        if target == "vpngate":
            if self.warp is not None:
                self.warp.close()
                self.warp = None
            try:
                self.vpngate = VpngateEgress(
                    nodes=self._vpngate_nodes,
                    countries=self._vpngate_countries,
                    min_valid=1,
                    max_validate=self._vpngate_validate_max,
                    pool_rounds=self._vpngate_pool_rounds,
                )
                if self.vpngate.prepare():
                    self.mode = "vpngate"
                    self.index = ORDER.index("vpngate")
                    self.proxy = ""
                    print(f"[chain] active=VPNGate {self.vpngate.label()}", flush=True)
                    return
            except Exception as exc:
                print(f"[chain] VPNGate prepare failed: {type(exc).__name__}: {exc}", flush=True)
            self.index = ORDER.index("ur")
            return self._advance("ur")

        if target == "ur":
            if self.vpngate is not None:
                self.vpngate.close()
                self.vpngate = None
            try:
                self.ur = UREgress(
                    instances=self._ur_instances,
                    base_port=self._ur_base_port,
                    locations=self._ur_locations,
                    probe_retries=self._ur_probe_retries,
                )
                if self.ur.prepare():
                    self.mode = "ur"
                    self.index = ORDER.index("ur")
                    self.proxy = self.ur.current_proxy()
                    print(f"[chain] active=UR {self.ur.label()}", flush=True)
                    return
            except Exception as exc:
                print(f"[chain] UR prepare failed: {type(exc).__name__}: {exc}", flush=True)
            self.exhausted = True
            self.mode = "direct"
            self.index = len(ORDER) - 1
            self.proxy = ""
            print("[chain] all providers failed; staying direct (chain exhausted)", flush=True)

    def label(self) -> str:
        if self.mode == "ur" and self.ur:
            return f"chain=UR {self.ur.label()}"
        if self.mode == "vpngate" and self.vpngate:
            return f"chain=VPNGate {self.vpngate.label()}"
        if self.mode == "warp" and self.warp:
            return f"chain=WARP {self.warp.proxy}"
        return "chain=direct"

    def close(self) -> None:
        for item in (self.ur, self.vpngate, self.warp):
            try:
                if item is not None:
                    item.close()
            except Exception:
                pass
