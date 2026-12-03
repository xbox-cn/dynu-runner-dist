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

## 分发说明（不需要 PAT）

`public.yml` 直接复制到目标仓库的 `.github/workflows/register.yml` 即可：

- 运行时从公开仓库 `xbox-cn/dynu-runner-dist` 拉代码
- 只使用 GitHub Actions 默认的 `GITHUB_TOKEN`（contents: read）
- 不需要 PAT、Deploy Key 或任何 Secret

不要把 PAT 写进 README、代码或 workflow。公开仓库中的 PAT 会被 GitHub
secret scanning 自动撤销，而且任何看到 README 的人都能使用它。

只有“从私有源码仓库拉代码”的变体才需要凭据，ipv64 对应做法是
Deploy Key + `MAIN_REPO_TOKEN` Secret，而不是把 PAT 放 README。
