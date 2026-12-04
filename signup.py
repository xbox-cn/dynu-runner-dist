"""Create one Dynu free account (reCAPTCHA v2 via local solver)."""
from __future__ import annotations

import json
import random
import re
import string
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

from captcha_v2 import DYNU_SIGNUP_URL, DYNU_SITEKEY, solve_v2
from mailbox import TempMail

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
PROXY = "http://127.0.0.1:7897"
FIRST = ["Lukas", "Felix", "Jonas", "Max", "Paul", "Leon", "Finn", "Elias"]
LAST = ["Schmidt", "Weber", "Fischer", "Meyer", "Wagner", "Becker", "Hoffmann"]


def make_account() -> dict:
    username = "dynu" + "".join(random.choices(string.ascii_lowercase + string.digits, k=10))
    password = "".join(random.choices(string.ascii_letters + string.digits, k=12))
    return {
        "first": random.choice(FIRST),
        "last": random.choice(LAST),
        "username": username,
        "password": password,
    }


def parse_verification_link(text: str) -> str | None:
    import re
    m = re.search(r"https://www\.dynu\.com/controlpanel/verify\?token=[A-Za-z0-9]+", text or "", re.I)
    return m.group(0) if m else None


def verify_login_get_key(account: dict, proxy: str = PROXY, headless: bool = True) -> str:
    """Open the verification link, log in, reveal and return the API key."""
    link = account.get("verification_link")
    if not link:
        raise RuntimeError("missing verification link")
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=CHROME,
            headless=headless,
            proxy=_playwright_proxy(proxy),
            ignore_default_args=["--enable-automation", "--enable-unsafe-swiftshader"],
            args=["--disable-blink-features=AutomationControlled", "--no-first-run", "--no-default-browser-check"],
        )
        page = browser.new_page()
        page.set_default_timeout(60000)
        page.goto(link, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(3000)
        body = page.inner_text("body")
        if "has been verified" not in body and "verified" not in body.lower():
            print("[verify] page", page.url, body[:500].replace("\n", " | "), flush=True)
        page.goto("https://www.dynu.com/en-US/ControlPanel/Login", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(1500)
        page.locator("#Username").fill(account["username"])
        page.locator("#Password").fill(account["password"])
        page.locator("button[name='SubmitButton'][value='Login']").click()
        page.wait_for_timeout(4000)
        if "/ControlPanel/Login" in page.url:
            raise RuntimeError("Dynu login failed: " + page.inner_text("body")[:500])
        page.goto("https://www.dynu.com/en-US/ControlPanel/APICredentials", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(2500)
        view = page.locator("tr:has-text('API Key') a[title='View']").first
        if not view.count():
            raise RuntimeError("API key View action not found")
        view.click()
        page.wait_for_timeout(2000)
        text = page.inner_text("body")
        import re
        m = re.search(r"API-Key:\s*([A-Za-z0-9]+)", text)
        if not m:
            raise RuntimeError("API key not revealed: " + text[-800:])
        key = m.group(1)
        browser.close()
        return key


def _playwright_proxy(proxy: str | None):
    return {"server": proxy} if proxy else None


def open_signup(page) -> None:
    last = ""
    for attempt in range(1, 6):
        try:
            page.goto(DYNU_SIGNUP_URL, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_selector("#Firstname", timeout=20000)
            return
        except Exception as exc:
            last = f"{type(exc).__name__}: {exc}"
            print(f"[signup] page retry {attempt}/5: {last}; url={page.url}", flush=True)
            title = ""
            try:
                title = page.title()
                print("[signup] title:", title, flush=True)
            except Exception:
                pass
            if "login" in (title or "").lower():
                raise RuntimeError(f"signup page blocked: {title}") from exc
            if attempt >= 2 and any(
                marker in last.upper()
                for marker in (
                    "ERR_CONNECTION_TIMED_OUT",
                    "ERR_CONNECTION_CLOSED",
                    "ERR_CONNECTION_RESET",
                    "ERR_TUNNEL_CONNECTION_FAILED",
                )
            ):
                raise RuntimeError("signup page unavailable: " + last) from exc
            page.wait_for_timeout(3000 + attempt * 2000)
    raise RuntimeError("signup page unavailable: " + last)


def create_account(proxy: str = PROXY, headless: bool = False, captcha_mode: str = "audio") -> dict:
    mail = TempMail()
    email, mail_token = mail.create()
    acct = make_account()
    print(f"[signup] email={email} user={acct['username']}", flush=True)

    cap = solve_v2(
        sitekey=DYNU_SITEKEY,
        url=DYNU_SIGNUP_URL,
        mode=captcha_mode,
        proxy=proxy,
        headless=False,
    )
    print(f"[signup] captcha {cap['mode']} {cap['elapsed']}s token={len(cap['token'])}", flush=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=CHROME,
            headless=headless,
            proxy=_playwright_proxy(proxy),
            ignore_default_args=["--enable-automation", "--enable-unsafe-swiftshader"],
            args=["--disable-blink-features=AutomationControlled", "--no-first-run", "--no-default-browser-check"],
        )
        page = browser.new_page()
        page.set_default_timeout(45000)
        open_signup(page)
        page.wait_for_timeout(1000)
        page.locator("#Firstname").fill(acct["first"])
        page.locator("#Lastname").fill(acct["last"])
        page.locator("#Username").fill(acct["username"])
        page.locator("#Password").fill(acct["password"])
        page.locator("#ConfirmPassword").fill(acct["password"])
        page.locator("#EmailAddress").fill(email)
        page.locator("#ConfirmEmailAddress").fill(email)
        page.evaluate(
            """(t) => {
                document.querySelectorAll('[name="g-recaptcha-response"]').forEach(el => el.value = t);
            }""",
            cap["token"],
        )
        data = page.eval_on_selector(
            "#mainForm",
            "f => Object.fromEntries(new FormData(f).entries())",
        )
        data["SubmitButton"] = "Submit"
        data["g-recaptcha-response"] = cap["token"]
        resp = page.request.post("https://www.dynu.com" + page.get_attribute("#mainForm", "action"), form=data)
        print(f"[signup] POST {resp.status} {resp.url}", flush=True)
        text = resp.text()
        print("[signup] body", text[:1200].replace("\n", " | "), flush=True)
        Path("dynu_signup_response.html").write_text(text, encoding="utf-8")
        time.sleep(2)
        browser.close()

    result = {
        "email": email,
        "mail_token": mail_token,
        **acct,
        "post_status": resp.status,
        "post_url": resp.url,
    }
    try:
        msg = mail.wait_for("dynu", timeout=240)
        result["mail_subject"] = msg.get("subject")
        result["mail_html"] = msg.get("body_html") or ""
        result["mail_plain"] = msg.get("body_plain") or ""
        result["verification_link"] = parse_verification_link(
            (msg.get("body_plain") or "") + chr(10) + (msg.get("body_html") or "")
        )
    except Exception as exc:
        result["mail_error"] = str(exc)
    return result


if __name__ == "__main__":
    out = create_account()
    print(json.dumps({k: v for k, v in out.items() if k not in ("mail_html", "mail_plain")}, ensure_ascii=False, indent=2))
