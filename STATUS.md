# STATUS — newulimate (TOXIC RELAY, Railway)

- ## 2026-12-31 — v1.2
- Prefix changed: PREFIX default `$` → `/` (newulimate.py, .env.example); removed duplicate slash-menu handler; /login now goes to login flow; cmd parsing strips @botname.

- ## 2026-12-31 — v1.1
- Fix: ImportError cannot import name 'PyTgCalls' from 'pytgcalls'
  - Root cause: wrong package name in requirements.txt (`pytgcalls` = legacy v1 pkg, no PyTgCalls); correct package is `py-tgcalls`.
  - Pinned: py-tgcalls==2.3.3, ntgcalls>=2.2.5,<3.0.0.
  - Dockerfile: `--prefer-binary` + build-time import self-test.
  - Verified in clean venv (Python 3.12): all imports + PyTgCalls(client) construction pass; ntgcalls 2.2.5 cp311 manylinux wheel exists for python:3.11-slim.
  - Not run: the bot itself was not executed here (needs Telegram creds/network); user must redeploy and check Railway logs.
