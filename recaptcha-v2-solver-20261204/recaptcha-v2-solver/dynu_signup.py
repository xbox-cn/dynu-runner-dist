#!/usr/bin/env python3
"""Solve Dynu's reCAPTCHA and submit the signup form in the SAME Camoufox
browser session. Dynu rejects tokens minted in a different browser, so the
solve and the form submit must share one context.

Input is a JSON file with:
  email, first, last, username, password

Output is one JSON line on stdout:
  {"success": bool, "status": int, "url": str, "error": str}
"""
from __future__ import annotations

import argparse
import json
import sys
import time

from audio_solver import AudioSolver

DYNU_SITEKEY = "6LdtERwTAAAAAPQ1tk7JzjGrdI-hYGI1xe2b1LdZ"
DYNU_SIGNUP_URL = "https://www.dynu.com/en-US/ControlPanel/CreateAccount"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--payload", required=True)
    ap.add_argument("--proxy", default="")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--timeout", type=int, default=150)
    args = ap.parse_args()

    payload = json.loads(open(args.payload, "r", encoding="utf-8").read())
    result = {"success": False, "status": 0, "url": "", "error": ""}
    try:
        with AudioSolver(headless=args.headless, proxy=args.proxy or None) as solver:
            page = solver.browser.new_page()
            page.set_default_timeout(45000)
            page.goto(DYNU_SIGNUP_URL, wait_until="domcontentloaded")
            page.wait_for_selector("#Firstname", timeout=30000)
            page.locator("#Firstname").fill(payload["first"])
            page.locator("#Lastname").fill(payload["last"])
            page.locator("#Username").fill(payload["username"])
            page.locator("#Password").fill(payload["password"])
            page.locator("#ConfirmPassword").fill(payload["password"])
            page.locator("#EmailAddress").fill(payload["email"])
            page.locator("#ConfirmEmailAddress").fill(payload["email"])
            # Solve on the real Dynu page, not a routed local template, so the
            # token belongs to this page/session.
            token = solver._solve_audio(page, args.timeout)
            page.evaluate(
                "(t) => { document.querySelectorAll('[name=\"g-recaptcha-response\"]')"
                ".forEach(el => el.value = t); }",
                token,
            )

            posts = []

            def on_response(response):
                if response.request.method == "POST" and "CreateAccount" in response.url:
                    try:
                        body = response.text()
                    except Exception:
                        body = ""
                    posts.append({"status": response.status, "body": body[:4000]})

            page.on("response", on_response)
            page.locator("#mainForm button[type=submit]").first.click()
            page.wait_for_timeout(12000)
            body = page.inner_text("body")
            alert = page.evaluate(
                "({e: document.querySelector('#divErrorAlertText')?.innerText || '',"
                " s: document.querySelector('#divSuccessAlertText')?.innerText || '',"
                " i: document.querySelector('#divInformationAlertText')?.innerText || ''})"
            )
            joined = (body + " " + json.dumps(alert) + " " + json.dumps(posts)).lower()
            result.update(
                status=posts[-1]["status"] if posts else 0,
                url=page.url,
                error=(
                    "invalid recaptcha"
                    if "invalid recaptcha" in joined
                    else (alert.get("e") or "")
                ),
            )
            if "invalid recaptcha" in joined:
                result["success"] = False
            elif "verification email has been sent" in joined or "verifyyouraccount" in page.url.lower():
                result["success"] = True
            else:
                result["error"] = result["error"] or body[:500]
            page.close()
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if result["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
