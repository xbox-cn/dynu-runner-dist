"""Temporary mailbox via mail.minecraft.fashion (jsip.us)."""
from __future__ import annotations

import random
import string
import time
from typing import Any

import requests


class MailError(RuntimeError):
    pass


class TempMail:
    def __init__(self, base: str = "https://mail.minecraft.fashion/api/v1", domain: str = "jsip.us", timeout: float = 20.0):
        self.base = base.rstrip("/")
        self.domain = domain
        self.timeout = timeout
        self.s = requests.Session()
        # Mailbox traffic is always direct. Only the registration/browser/API
        # path is allowed to use the selected egress proxy.
        self.s.trust_env = False
        self.s.proxies = {}
        self.email: str | None = None
        self.token: str | None = None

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
        name = prefix + "".join(random.choices(string.ascii_lowercase + string.digits, k=9))
        r = self._request(
            "POST",
            f"{self.base}/addresses",
            json={"username": name, "domain": self.domain},
        )
        if r.status_code >= 400:
            raise MailError(f"create address -> {r.status_code}: {r.text[:300]}")
        data = r.json()
        self.email, self.token = data["email"], data["token"]
        return self.email, self.token

    def inbox(self) -> list[dict[str, Any]]:
        if not self.token:
            raise MailError("mailbox not created")
        r = self._request("GET", f"{self.base}/{self.token}/emails")
        if r.status_code >= 400:
            raise MailError(f"inbox -> {r.status_code}: {r.text[:300]}")
        return r.json().get("emails", [])

    def message(self, message_id: str) -> dict[str, Any]:
        if not self.token:
            raise MailError("mailbox not created")
        r = self._request("GET", f"{self.base}/{self.token}/emails/{message_id}")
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
