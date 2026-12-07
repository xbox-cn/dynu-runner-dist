"""Upload domains to the mail.niceidc.cn short-domain pool."""
from __future__ import annotations

import time
from typing import Iterable

import requests

URL = "https://mail.minecraft.fashion/api/v1/short/domains"
DEFAULT_API_KEY = "tms_rRQ_SmsInHHRdEKzRrNUbTFqmnQcdbj5GyVqZxahgL8"


class UploadError(RuntimeError):
    pass


def upload_domains(
    domains: Iterable[str],
    api_key: str = DEFAULT_API_KEY,
    *,
    timeout: float = 30.0,
    retries: int = 3,
) -> dict:
    normalized = sorted({str(d).strip().lower().rstrip(".") for d in domains if str(d).strip()})
    if not normalized:
        return {"added": 0, "duplicates": 0, "limited": 0, "invalid": [], "invalid_count": 0}
    if len(normalized) > 5000:
        raise UploadError("single upload max 5000")
    last = None
    session = requests.Session()
    session.trust_env = False
    session.proxies = {}
    for attempt in range(1, retries + 1):
        try:
            r = session.post(
                URL,
                headers={
                    "X-API-Key": api_key.strip(),
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                json={"domains": normalized},
                timeout=timeout,
            )
        except requests.RequestException as exc:
            last = exc
            if attempt < retries:
                time.sleep(attempt * 2)
                continue
            raise UploadError(str(exc)) from exc
        if r.status_code in (429, 500, 502, 503, 504):
            last = f"{r.status_code} {r.text[:200]}"
            if attempt < retries:
                delay = r.headers.get("Retry-After")
                time.sleep(min(float(delay) if delay and delay.isdigit() else attempt * 2, 30))
                continue
            raise UploadError(last)
        if r.status_code == 401:
            raise UploadError("short-domain API key rejected (401)")
        if r.status_code == 403:
            raise UploadError("short-domain API key lacks short.domains.manage (403)")
        if r.status_code >= 400:
            raise UploadError(f"HTTP {r.status_code}: {r.text[:500]}")
        data = r.json()
        data["submitted_domains"] = normalized
        return data
    raise UploadError(str(last))
