"""Temporary mailbox via mail.minecraft.fashion.

Short-domain mode uses POST /api/v1/short/addresses and the server-selected
ipv64 category; long mode uses POST /api/v1/addresses with an explicit domain.
"""
from __future__ import annotations

import random
import string
import time
from typing import Any

import requests


class MailError(RuntimeError):
    pass


class TempMail:
    def __init__(
        self,
        base: str = "https://mail.minecraft.fashion/api/v1",
        domain: str = "*.jsip.us",
        timeout: float = 20.0,
        short: bool = False,
    ):
        self.base = base.rstrip("/")
        self.domain = domain
        self.timeout = timeout
        self.short = short
        self.s = requests.Session()
        # Mailbox traffic is always direct. Only the registration/browser/API
        # path is allowed to use the selected egress proxy.
        self.s.trust_env = False
        self.s.proxies = {}
        self.email: str | None = None
        self.token: str | None = None
        self.domain_name: str | None = None
        self.category: str | None = None

    def _request(self, method: str, url: str, **kwargs):
        last = None
        for attempt in range(1, 4):
            try:
                return self.s.request(method, url, timeout=self.timeout, **kwargs)
            except requests.RequestException as exc:
                last = exc
                if attempt < 3:
                    print(f"[mail] {method} {url} retry {attempt}/3: {type(exc).__name__}", flush=True)
                    time.sleep(attempt)
        raise MailError(f"{method} {url} failed: {type(last).__name__}: {last}") from last

    def create(self, prefix: str = "dynu") -> tuple[str, str]:
        if self.short:
            r = self._request("POST", f"{self.base}/short/addresses", json={})
            if r.status_code >= 400:
                raise MailError(f"create short address -> {r.status_code}: {r.text[:300]}")
            data = r.json()
            self.email, self.token = data["email"], data["token"]
            self.domain_name = data.get("domain")
            self.category = data.get("category")
            print(
                f"[mail] short address={self.email} domain={self.domain_name} "
                f"category={self.category}",
                flush=True,
            )
            return self.email, self.token

        name = prefix + "".join(random.choices(string.ascii_lowercase + string.digits, k=9))
        domain = self.domain
        if domain.startswith("*."):
            domain = "".join(random.choices(string.ascii_lowercase + string.digits, k=8)) + domain[1:]
        r = self._request(
            "POST",
            f"{self.base}/addresses",
            json={"username": name, "domain": domain},
        )
        if r.status_code >= 400:
            raise MailError(f"create address -> {r.status_code}: {r.text[:300]}")
        data = r.json()
        self.email, self.token = data["email"], data["token"]
        self.domain_name = data.get("domain") or self.email.split("@", 1)[-1]
        self.category = data.get("category")
        return self.email, self.token

    def inbox(self) -> list[dict[str, Any]]:
        if not self.token:
            raise MailError("mailbox not created")
        if self.short:
            url = f"{self.base}/short/{self.token}/emails?page=1&per_page=50"
        else:
            url = f"{self.base}/{self.token}/emails"
        r = self._request("GET", url)
        if r.status_code >= 400:
            raise MailError(f"inbox -> {r.status_code}: {r.text[:300]}")
        return r.json().get("emails", [])

    def message(self, message_id: str) -> dict[str, Any]:
        if not self.token:
            raise MailError("mailbox not created")
        if self.short:
            url = f"{self.base}/short/{self.token}/emails/{message_id}"
        else:
            url = f"{self.base}/{self.token}/emails/{message_id}"
        r = self._request("GET", url)
        if r.status_code >= 400:
            raise MailError(f"message -> {r.status_code}: {r.text[:300]}")
        return r.json()

    def wait_for(self, subject_contains: str = "dynu", timeout: float = 180.0) -> dict[str, Any]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            for item in self.inbox():
                subject = (item.get("subject") or "").lower()
                if subject_contains.lower() in subject:
                    return self.message(item["id"])
            time.sleep(3)
        raise MailError(f"verification mail timeout; last inbox={self.inbox()[:3]}")
