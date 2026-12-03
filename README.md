# dynu-runner-dist

Public runtime code for the Dynu free-account registration runner.

The workflow template is `public.yml`. Copy it to your repository's
`.github/workflows/register.yml`; it pulls this repository at runtime and needs
no PAT or secrets.

## Defaults

- `job_count`: 256
- `workers`: 5 concurrent lanes per job
- `count`: 15 successful accounts per lane
- per job: 5 × 15 = 75 accounts; each account up to 4 free DDNS hosts
- per job domains: up to 300

## Requirements

- Windows runner with system Chrome
- Python 3.12
- The workflow installs torch/ultralytics/camoufox and downloads the v2 solver
  browser + whisper model. A `solver` job prepares a shared cache once per run
  so the 256 register jobs do not each download 1.5 GB.

## Files

- `dynu_flow.py` — lane worker / account flow
- `signup.py` — Dynu signup, email verification, login, API key
- `captcha_v2.py` — local reCAPTCHA v2 solver wrapper
- `mailbox.py` — temp mailbox
- `dynu_api.py` — Dynu API v2
- `upload.py` — mail.minecraft.fashion short-domain upload
- `recaptcha-v2-solver-20261204/recaptcha-v2-solver` — solver source

## Notes

- Dynu free account limit is 4 third-level hosts (confirmed via `/v2/dns/limit`).
- MX default: `10 mx.minecraft.fashion`.
- Import default: `https://mail.minecraft.fashion/api/v1/short/domains`.
- If the runner IP is blocked by Dynu or Google, pass a `proxy` input.
