# STATUS — newulimate (TOXIC RELAY — VOICE PRO, Railway)
- ## 2026-12-31 — v3.0  (bottom keyboard ONLY — inline buttons removed)
  - **All inline keyboards removed.** No `Button.inline`, no `CallbackQuery` handler,
    no `ui:` callbacks. Every screen is a normal message + a **bottom reply keyboard**
    (ReplyKeyboardMarkup, persistent/resize). Pressing a bottom button = plain text,
    mapped back to its action through `ui_keymap` (per chat+user) + `_NAV_FALLBACK`.
  - Context switches the bottom keyboard:
      * main   : HELP/MENU, VC JOIN, VC LEAVE, SCREEN SHARE, SCREEN OFF,
                 MUSIC/FIGHT/HOT/CLEAR, MUTE/UNMUTE, ACCOUNTS, STATUS,
                 VOICE ENGINE, MUTE BYPASS
      * accounts: one button per account (🟢/🔴 name), ADD ACCOUNT, MUTE BYPASS,
                 REFRESH, MENU
      * account : VC JOIN, SCREEN SHARE, MUTE BYPASS, TOGGLE MUTE, LOGOUT, ACCOUNTS
      * bypass  : hide / speaker / auto-unmute / relay-via toggles, APPLY HIDE NOW,
                 BACK, MENU
      * voice   : tabs 🎙 VOICE / 🎼 TONE / 🌀 EFFECTS, one button per setting
                 (label + live value), 🛡 Limiter, 🎯 PRESETS, MENU
      * param   : ➖ LESS / ➕ MORE (one step), ✏️ SET EXACT (text input),
                 BACK, PRESETS
      * prompts : ❌ CANCEL  (login wizard, VC JOIN target, SET EXACT)
  - LOGOUT now asks confirmation via bottom keyboard (✅ YES, LOGOUT / ❌ NO).
  - `ui_show()` keeps the chat clean: the previous panel message is deleted after a new
    screen is sent (best effort; ignored if Telegram refuses).
  - Voice engine unchanged = fight_v9 PRO code exactly (Audio Studio): EQ/clarity,
    denoise, auto-loudness (agc), compressor, volume, drive/overdrive, echo + delay,
    reverb, stereo width, limiter; presets clear/loud/extreme/max/bass/hall/flat;
    mode buttons music->bass, fight->extreme, hot->max, clear->clear.
    Constants aliased to the original names (audio_config / DEFAULT_AUDIO /
    AUDIO_LIMITS / PRESETS).
  - Still no slash commands (`/start` only opens the menu).
  - Verified with the local mock harness: 65 checks pass (main/accounts/account/bypass
    screens, voice tabs + param screens + ➖/➕ + SET EXACT + presets + limiter,
    VC JOIN flow, add-account wizard + cancel, logout confirm + removal, mode/mute/
    status buttons, no label collisions in any keyboard, zero inline button code).
    Real Telegram run still happens on Railway.

- ## 2026-12-31 — v2.0  (MERGED: v1.5 bot + fight_v9 PRO voice engine + mute bypass)
  - Audio: old FX chain (process_pcm / glitch / LIMIT_BYPASS caps / FX panel) removed.
    New `VoiceProcessor` (from Audio Forwarder v9 PRO):
    EQ/clarity -> denoise -> auto-loudness -> compressor -> volume -> drive -> echo ->
    reverb -> width -> limiter. One processor per account+source.
  - New `voice_cfg` + `VOICE_LIMITS` + `VOICE_PRESETS` (clear/loud/extreme/max/bass/hall/flat),
    persisted in MongoDB state as `voice_settings`. Bottom-keyboard modes map to presets:
    music->bass, fight->extreme, hot->max, clear->clear.
  - New UI: `🎚 VOICE ENGINE` panel (3 pages: Voice / Tone / Effects, ➖/➕ per setting,
    Limiter toggle, Presets page). `🎛️ FX PANEL` button and bottom-keyboard
    `🎛️ CONTROL PANEL` label are gone (label is now `🎚️ VOICE ENGINE`).
  - New per-account `🛡 MUTE BYPASS` (from v9 PRO):
      * 🔀 speaker track — send_frame on Device.SPEAKER (auto-fallback to MICROPHONE)
      * 🛡 auto-unmute — Telethon raw UpdateGroupCallParticipants watch -> call.unmute()
      * 🔁 relay via helper — helper account joins targets, frames sent via its PyTgCalls
      * 🕵️ account hide — channels.EditAdminRequest with anonymous=True (+ 'Apply hide now')
    Persisted in MongoDB state as `bypass_settings`; applied when accounts load/login.
  - Frame handler: uses v9 `mix_frames` (sum, no /N drop), drops silence frames,
    respects `is_muted` (MUTE now really pauses audio, UNMUTE resumes).
  - Removed ~700 lines of dead slash-command code after the v1.5 disabled-return.
  - Removed old mute_audio loop / _load_mute_audio_pcm / _MUTE_AUDIO_CACHE.
  - requirements.txt: + scipy>=1.11.0 (EQ filters; engine also works without it).
  - Tested with local mock harness (58 checks) + extra bypass tests: all pass.
  - Real Telegram run: redeploy on Railway with the new zip.

# STATUS — newulimate (TOXIC RELAY, Railway)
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
