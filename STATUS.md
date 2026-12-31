# STATUS — newulimate (TOXIC RELAY — VOICE PRO v4.0, Railway)
- ## 2027-01-01 — v4.0  (v1.5 UI + Audio Studio voice engine + /approve)
  - Base = v1.5 (inline-button UI + bottom keyboard). Audio engine = v3.0's Audio Studio.
  - **Removed (old voice stuff):** `fx` dict + LIMITS + `_apply_fx_change` + `_apply_glitch`,
    old `process_pcm` (glitch/ringmod/pitch/ultra-loud chain), old voice presets
    (robot/deep/chipmunk/demon/echo_king), `voice_preset`/`pitch_semitones`/`ultra_loud`/
    `low_latency`/`max_loud` keys, mute_audio loop (`_load_mute_audio_pcm`,
    `_MUTE_AUDIO_CACHE`, `acc.mute_audio_pcm/_mute_pos`), FX PANEL UI + `fx_callback`,
    and the whole ~700-line dead slash-command block behind the disabled `return`.
  - **Added (voice engine, from v3.0):** `biquad_sos`, `ramp`, `RingDelay`, `VoiceProcessor`,
    `mix_frames`, `process_pcm` (per account+source processor), `voice_cfg`,
    `VOICE_LIMITS`, `VOICE_DEFAULTS`, `VOICE_PRESETS`, `VOICE_PAGES`, `MODE_PRESET`,
    `_save_voice` / `_load_voice` (Mongo `state` → `voice_settings`), `apply_voice_preset`, `vadj`.
  - **UI (inline buttons, v1.5 style):** main menu button `🎚️ VOICE ENGINE` (`ui:voice`),
    pages `ui:vpage:<page>`, params `ui:vparam:<key>`, `ui:vadj:<key>:±step`,
    `ui:vset:<key>` (pending text input), `ui:vlim`, `ui:vpresets`, `ui:vpr:<preset>`.
    Bottom keyboard `🎛️ CONTROL PANEL` → `🎚️ VOICE ENGINE`; `panel` nav action → voice panel.
  - Mode buttons (MUSIC/FIGHT/HOT/CLEAR) now map to presets: bass / extreme / max / clear.
  - MUTE now pauses relay audio (frame handler returns early), UNMUTE resumes.
  - Frame handler uses `mix_frames` (sum, no /N drop) + silence skip.
  - **Added `/approve` access control:** `/approve` (reply | id | @username), `/unapprove`,
    `/deny`, `/approved`, `/pending`. Unapproved `/start` → request saved + owner gets a
    message with ✅ APPROVE / ❌ DENY inline buttons (`apr:ok:<uid>` / `apr:no:<uid>`).
    `approved_users` + `pending_users` persisted in Mongo `state`.
    `_is_authorized` now also allows `approved_users`.
  - `SetBotCommandsRequest` now lists `/start /help /approve /unapprove /approved /pending`.
  - requirements.txt: + `scipy>=1.11.0` (EQ/clarity filters; engine still works without it).
  - **Verification:** `py_compile` OK + AST undefined-name scan clean. NOT executed here
    (no Telegram credentials/network in sandbox) — deploy on Railway and check logs.

- ## 2026-12-31 — v1.5  (slash commands removed, UI-button-only)
  - `controller` now returns right after `/start` (which opens the button menu) — every `/xxx`
    command is dead. `SetBotCommandsRequest(commands=[])` clears the "/" command list.
  - New inline UI: `_ui_main_kb` / `_ui_accounts_kb` / `_ui_account_kb`, `ui_callback` handles
    all `ui:*` callbacks (menu, accounts, acc detail, add account, logout, mtoggle, vjoin, vleave,
    screen, screenoff, modes, mute/unmute, status, fx, cancel).
  - Login wizard is button-driven: ACCOUNTS → ➕ ADD ACCOUNT → name → phone → code → 2FA, with
    ❌ CANCEL on every step and plain-text input (no `/phone` `/otp` `/2fa`).
  - Plot: `ui_pending[(chat_id, user_id)]` holds the pending input state; `nav_handler` processes
    it before the bottom-keyboard mapping.
  - FX panel "Close" replaced by "⬅️ MENU" (goes back to main menu instead of deleting the message).
  - Verified with a mocked harness (`.venv` + fake Telegram objects): menu, accounts, add-account
    wizard incl. 2FA, vjoin, all mode/mute/status/fx buttons, bottom keyboard, cancel, and
    slash-command rejection all pass. Real Telegram run still happens on Railway.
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
