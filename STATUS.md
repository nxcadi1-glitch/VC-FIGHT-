# STATUS — newulimate (TOXIC RELAY, Railway)
- ## 2026-12-31 — v1.4  (bot "started" then hung forever after `Starting TOXIC RELAY bot...`)
  - Root cause A (hang): `Account.start()` called `user.start()` — when a saved session is
    expired/unauthorized Telethon asks for the phone number on stdin, which blocks forever
    inside a container (no TTY) → startup never reached `bot.start()`.
    Fix: `connect()` + `is_user_authorized()` check, no interactive prompt, 45/30/60s timeouts.
  - Root cause B (hang): `bot.start()` / Telegram RPC had no timeout, so a half-open
    connection left the process alive-but-silent (Railway showed "Active", no error).
    Fix: 3 attempts × 60s timeout for `bot.start()`, 20s timeout for SetBotCommands,
    DNS diagnostic line, `SystemExit(1)` on failure so Railway restarts the container.
  - New order: **bot starts first**, userbot sessions load afterwards in the background
    (`_load_accounts_bg`) — the bot is reachable even if a session is slow/dead.
  - New: `_bot_connection_watchdog()` pings `get_me()` every 60s (25s timeout);
    3 failures in a row → exit(1) → Railway restarts.
  - Blocking pymongo calls moved to `asyncio.to_thread` so the health server never stalls.
  - Fixed `_ereply()` infinite recursion (`return await _ereply(...)` → `return await event.reply(...)`).
    Before this fix every reply raised RecursionError, so the bot answered nothing.
  - Startup log now shows each step: mongo, health, DNS, bot attempt, connected, ready.
- ## 2026-12-31 — v1.3
- Bottom reply keyboard (Telegram ReplyKeyboardMarkup, persistent + resize), same style as the reference screenshot, works in DM and groups:
  - Row: 🚀 HELP / MENU
  - 🟢 VC JOIN · 🔴 VC LEAVE
  - 🖥️ SCREEN SHARE · 🌓 SCREEN OFF
  - 🎵 MUSIC MODE · ⚔️ FIGHT MODE
  - 🔥 HOT MODE · ✨ CLEAR LOUD
  - 🔇 MUTE · 🔊 UNMUTE
  - 👤 ACCOUNTS · 📊 STATUS
  - Row: 🎛️ CONTROL PANEL
  - Every bot reply re-attaches the keyboard (helper `_ereply`), so the keyboard shows in groups too. When the bot is added to a group it posts the menu + keyboard (ChatAction handler).
  - VC JOIN flow: press button -> pick account (inline buttons if more than one) -> send target chat id -> relay starts. `/cancel` aborts.
  - SCREEN SHARE / SCREEN OFF buttons call screenshare_start / screenshare_stop.
  - New commands: `/screen [account]`, `/screenoff`, `/cancel`.
  - Bot command list registered via SetBotCommandsRequest (appears in the "/" menu).
- Fancy UI font applied to ALL bot text (replies, menu, FX panel, inline button labels, callback toasts):
  UPPERCASE -> math bold (A-Z), lowercase -> small caps (a-z), digits -> bold digits; same style as the sample font 𝐍 x ᴄ  𝐀 ᴅ ɪ.
  HTML tags, entities (&lt;) and URLs are left untouched. Incoming text is de-fancified (`_de_fancy`) so fancy-copied commands and button texts still work.
- NOTE for groups: Telegram privacy mode is ON by default, so the bot only receives commands/replies in groups. Either make the bot an admin in the group, or BotFather -> /setprivacy -> Disable (then re-add the bot to the group). Otherwise bottom-keyboard presses in groups are not delivered to the bot.

- ## 2026-12-31 — v1.2
- Prefix changed: PREFIX default `$` → `/` (newulimate.py, .env.example); removed duplicate slash-menu handler; /login now goes to login flow; cmd parsing strips @botname.

- ## 2026-12-31 — v1.1
- Fix: ImportError cannot import name 'PyTgCalls' from 'pytgcalls'
  - Root cause: wrong package name in requirements.txt (`pytgcalls` = legacy v1 pkg, no PyTgCalls); correct package is `py-tgcalls`.
  - Pinned: py-tgcalls==2.3.3, ntgcalls>=2.2.5,<3.0.0.
  - Dockerfile: `--prefer-binary` + build-time import self-test.
  - Verified in clean venv (Python 3.12): all imports + PyTgCalls(client) construction pass; ntgcalls 2.2.5 cp311 manylinux wheel exists for python:3.11-slim.
  - Not run: the bot itself was not executed here (needs Telegram creds/network); user must redeploy and check Railway logs.
