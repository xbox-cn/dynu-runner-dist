"""Dynu API v2 client (minimal, for host + MX management)."""
from __future__ import annotations

import json
from typing import Any

import requests

BASE = "https://api.dynu.com/v2"


class DynuAPIError(RuntimeError):
    pass


class DynuAPI:
    def __init__(self, api_key: str, proxy: str | None = "http://127.0.0.1:7897", timeout: float = 30.0):
        self.api_key = api_key.strip()
        self.timeout = timeout
        self.s = requests.Session()
        self.s.trust_env = False
        if proxy:
            self.s.proxies = {"http": proxy, "https": proxy}
        self.s.headers.update({
            "accept": "application/json",
            "API-Key": self.api_key,
            "User-Agent": "dynu-reg/1.0",
        })

    def _req(self, method: str, path: str, **kwargs) -> Any:
        url = BASE + path
        r = self.s.request(method, url, timeout=self.timeout, **kwargs)
        if r.status_code == 401:
            raise DynuAPIError("Dynu API key rejected (401)")
        if r.status_code >= 400:
            raise DynuAPIError(f"{method} {path} -> {r.status_code}: {r.text[:500]}")
        if not r.content:
            return None
        try:
            return r.json()
        except ValueError:
            return r.text

    def ping(self) -> Any:
        return self._req("GET", "/dns")

    def dns_list(self) -> list[dict]:
        data = self._req("GET", "/dns")
        if isinstance(data, dict):
            return data.get("domains") or data.get("dns") or []
        return data or []

    def limits(self) -> list[dict]:
        data = self._req("GET", "/dns/limit")
        if isinstance(data, dict):
            return data.get("limits") or data.get("dnsLimits") or [data]
        return data or []

    def toplevel(self) -> list[dict]:
        data = self._req("GET", "/dns/toplevel")
        if isinstance(data, dict):
            return data.get("toplevel") or data.get("topLevels") or []
        return data or []

    def add_dns(self, name: str, ipv4: str, ttl: int = 120) -> dict:
        payload = {
            "name": name,
            "ipv4Address": ipv4,
            "ttl": ttl,
            "ipv4": True,
            "ipv6": False,
        }
        return self._req("POST", "/dns", json=payload)

    def get_dns(self, domain_id: int) -> dict:
        return self._req("GET", f"/dns/{domain_id}")

    def delete_dns(self, domain_id: int) -> Any:
        return self._req("DELETE", f"/dns/{domain_id}")

    def record_limits(self, domain_id: int) -> Any:
        return self._req("GET", f"/dns/{domain_id}/limit")

    def records(self, domain_id: int) -> list[dict]:
        data = self._req("GET", f"/dns/{domain_id}/record")
        if isinstance(data, dict):
            return data.get("dnsRecords") or data.get("records") or []
        return data or []

    def add_mx(self, domain_id: int, host: str, priority: int = 10, ttl: int = 300, node: str = "") -> dict:
        payload = {
            "nodeName": node,
            "recordType": "MX",
            "ttl": ttl,
            "state": True,
            "host": host,
            "priority": priority,
        }
        return self._req("POST", f"/dns/{domain_id}/record", json=payload)

    def add_a(self, domain_id: int, ipv4: str, node: str = "@", ttl: int = 120) -> dict:
        payload = {
            "nodeName": node,
            "recordType": "A",
            "ttl": ttl,
            "state": True,
            "ipv4Address": ipv4,
        }
        return self._req("POST", f"/dns/{domain_id}/record", json=payload)


if __name__ == "__main__":
    import sys
    print(json.dumps(DynuAPI(sys.argv[1]).limits(), ensure_ascii=False, indent=2))
