# TOXIC RELAY — Railway + MongoDB build

## Fix log (2026-12-31) — `ImportError: cannot import name 'PyTgCalls'`

- **Cause:** `requirements.txt` asked for `pytgcalls>=2.2.0`, but the PyTgCalls v2/v3 library is published on PyPI as **`py-tgcalls`** (with a hyphen). The package named `pytgcalls` is the old v1 package (latest 2.1.0, uses `tgcalls`) and has no `PyTgCalls` class — that is why the import crashed at line 31.
- **Fix:** dependency switched to `py-tgcalls==2.3.3` + `ntgcalls>=2.2.5,<3.0.0` (matches the 2.x API this code uses: `MediaStream`, `RecordStream`, `StreamFrames`, `send_frame`, `tg_filters.stream_frame`, `Device`, `Direction`, `ExternalMedia`, `AudioParameters`).
- **Dockerfile:** installs with `--prefer-binary` (uses the prebuilt ntgcalls wheel instead of compiling) and runs an import self-test during build, so a dependency problem fails at build time instead of at runtime.
- No change to `newulimate.py`.

## What changed in this version

1. **Voice limit bypass / raised limits**
   - `LIMIT_BYPASS=1` (default) removes the old `50000` ceiling, the `-0.95` output clip and the `30.0` master cap.
   - Volume / Loudness / Bass / Treble can go up to `400000` (8x), Gain up to ±30 dB.
   - DSP chain now drives hard into saturation and brickwalls at full scale (0 dBFS) instead of dropping to 0.95/tanh.
   - AGC ceiling raised, per-target gain cap raised from 3.0 to 8.0, FX panel buttons step 2500.
   - Command cooldown (`RATE_WINDOW`) default is now `0` (off). Set `RATE_WINDOW=2` to restore.
   - Set `LIMIT_BYPASS=0` to go back to the old caps.

2. **MongoDB storage**
   - Userbot sessions are read/written to MongoDB (`sessions` collection, `_id = account name`).
   - `sudo_users` list is stored in the `state` collection.
   - If MongoDB is not configured/unreachable, it automatically falls back to the local `./data/sessions.json` file — bot still runs.
   - New command: `$db` → shows current storage backend (MongoDB or file) + limit status.

3. **Railway ready**
   - `Dockerfile` (python:3.11-slim + ffmpeg), `railway.json`, `requirements.txt`.
   - Health endpoint on `$PORT` (default 8080) for Railway health checks.
   - No local disk dependency: sessions/sudo live in MongoDB.

## Deploy on Railway (step by step)

1. Push this folder to a GitHub repo (or use `railway up` from this folder).
2. Railway → **New Project → Deploy from GitHub repo**.
3. Add a database: **New → Database → MongoDB** (or use MongoDB Atlas free cluster).
4. Open the bot service → **Variables**, add:

   | Key | Value |
   |---|---|
   | `API_ID` | your api id |
   | `API_HASH` | your api hash |
   | `BOT_TOKEN` | bot token from BotFather |
   | `OWNER_ID` | your telegram user id |
   | `MONGO_URL` | `mongodb://...` (from Railway Mongo service, reference variable `${{Mongo.MONGO_URL}}`) |
   | `LIMIT_BYPASS` | `1` |
   | `PREFIX` | `/` |

5. Deploy. Logs should show:
   `🗄️ storage: MongoDB toxic_relay · limit_bypass=ON`
   `🩺 health server listening on :8080`
   `🟢 Bot ready! Accounts: N`
6. Login userbot accounts from the bot UI: send `/start` → **👤 ACCOUNTS** → **➕ ADD ACCOUNT** → send name → phone (with country code) → the code Telegram sends → 2FA password if the account has one.
   Session string goes straight into MongoDB, so it survives redeploys.
7. Use: **🎙️ VC JOIN** → pick account → send target chat id. Everything else is on the button menu (**🎛️ FX PANEL**, modes, mute, screen share, status).


## UI update (v1.3) — bottom keyboard + fancy font

- Bottom persistent reply keyboard (ReplyKeyboardMarkup, resize + persistent), shown in DM and in groups:
  `🚀 HELP / MENU` · `🟢 VC JOIN` / `🔴 VC LEAVE` · `🖥️ SCREEN SHARE` / `🌓 SCREEN OFF` ·
  `🎵 MUSIC MODE` / `⚔️ FIGHT MODE` · `🔥 HOT MODE` / `✨ CLEAR LOUD` ·
  `🔇 MUTE` / `🔊 UNMUTE` · `👤 ACCOUNTS` / `📊 STATUS` · `🎛️ CONTROL PANEL`
- Every bot reply re-attaches the keyboard (helper `_ereply`), so it also appears in groups.
  When the bot is added to a group, it posts the menu + keyboard (`ChatAction` handler).
- Button actions:
  - `🟢 VC JOIN` -> choose account (inline picker if more than one) -> send the target chat id -> relay starts.
  - `🔴 VC LEAVE` -> relay off in the current chat.
  - `🖥️ SCREEN SHARE` / `🌓 SCREEN OFF` -> start/stop screenshare (also `/screen [account]`, `/screenoff`).
  - `🎵 / ⚔️ / 🔥 / ✨` -> same as `/music`, `/fight`, `/hot`, `/cleanloud`.
  - `🔇 / 🔊` -> mute/unmute all accounts. `👤 ACCOUNTS` -> `/accounts`. `📊 STATUS` -> `/status`.
  - `🎛️ CONTROL PANEL` -> FX panel with inline buttons.
  - `/cancel` -> abort a pending VC JOIN prompt.
- Fancy UI font on ALL bot text (messages, menu, FX panel, inline button labels, toasts):
  uppercase -> math bold, lowercase -> small caps, digits -> bold digits (style of the sample font).
  HTML tags, `&lt;` entities and URLs are not touched; incoming text is normalised back, so
  fancy-copied commands and bottom-keyboard button texts still work.

### Group usage (important)

Telegram Privacy Mode is enabled by default for bots: in groups a bot only receives commands
and replies. Bottom-keyboard button presses are plain text, so to make them work in a group
do ONE of these:

1. Make the bot an **admin** in the group (bots that are admins receive all messages), or
2. BotFather -> `/setprivacy` -> select the bot -> **Disable** (then remove and re-add the bot
   to the group for the change to take effect).

Then send `/start` (or any command) in the group — the bottom keyboard appears.

## Command prefix

- All commands now use a slash instead of a dollar sign: `/relay`, `/fx`, `/fight`, `/login`, `/status` ...
- If you set the `PREFIX` variable in Railway it must stay `/`.

## Notes

- `/db` shows whether MongoDB is actually connected.
- Environment variables are read from Railway Variables, `load_dotenv()` is only for local runs.

## v1.4 — startup hang fix (2026-12-31)

Symptom: Railway log stops right after `🚀 Starting TOXIC RELAY bot...` (no error, service stays "Active").

Fixes:
- `Account.start()` no longer calls `user.start()` (which waits for a phone number on stdin
  when a stored session is invalid -> hangs forever in a container). It now connects,
  checks `is_user_authorized()`, and raises a clear error if the session is dead.
- The bot itself starts FIRST with a 60s timeout and 3 retries; userbot accounts are loaded
  afterwards in the background.
- `SetBotCommandsRequest` is wrapped in a 20s timeout (failure is non-fatal).
- New `_bot_connection_watchdog()`: pings Telegram every 60s; after 3 failed pings it exits
  with code 1 so Railway restarts the container.
- Startup now logs every step: mongo, health server, DNS check, bot attempt, connected, ready.
- Fixed `_ereply()` recursive call (was calling itself -> RecursionError on every reply).


## UI update (v1.5) — slash commands removed, everything is buttons

- **All slash commands are disabled.** `/login`, `/phone`, `/otp`, `/2fa`, `/relay`, `/fx`, `/accounts`, `/logout`, `/mute`, … do nothing now.
  Only `/start` still works (Telegram's Start button sends it) and it opens the button menu.
- The `/` command list is cleared (`SetBotCommandsRequest(commands=[])`), so the bot's "/" menu appears empty.
- Inline button main menu (sent by `🚀 HELP / MENU` on the bottom keyboard, or `/start`):
  - 🎙️ VC JOIN · 🔴 VC LEAVE
  - 🖥️ SCREEN SHARE · 🌓 SCREEN OFF
  - 🎵 MUSIC · ⚔️ FIGHT · 🔥 HOT · ✨ CLEAR
  - 🔇 MUTE · 🔊 UNMUTE
  - 👤 ACCOUNTS · 🎛️ FX PANEL
  - 📊 STATUS · 🔄 REFRESH
- **ACCOUNTS** page: one button per account (🟢/🔴 name). Tap an account → its own controls
  (VC JOIN / SCREEN SHARE / TOGGLE MUTE / LOGOUT). **➕ ADD ACCOUNT** starts the login wizard:
  - Step 1/4 — send the account name
  - Step 2/4 — send the phone number with country code (`+91…`)
  - Step 3/4 — send the login code
  - Step 4/4 — 2FA password (only if that account has 2FA on)
  Every step has a ❌ CANCEL button; nothing is typed as a command, just plain text when the bot asks.
- The persistent bottom reply keyboard is unchanged and still works (it opens the same inline menus).
- Sessions/sudo storage, audio FX, screen share and relay logic are untouched from v1.4.


## v2.0 (2026-12-31) — MERGED BOT: TOXIC RELAY — VOICE PRO

Do bot ek ho gaye: ye bot (buttons / bottom keyboard / MongoDB sessions / screen share /
startup guard) + Audio Forwarder v9 PRO (voice engine + mute bypass).

### 1) Voice engine (naya, v9 PRO se)
- Purana FX chain hata diya, uski jagah clean voice pipeline:
  `mix -> EQ/clarity -> denoise -> auto-loudness -> compressor -> volume -> drive ->
   echo -> reverb -> width -> limiter`
- Default already MAX loud (Loudness 1000%, Auto-Loud 5, Compressor 5, Limiter ON) —
  chhoti/quiet awaaz bhi upar uthti hai aur pause ke baad dabti nahi.
- **🎚 VOICE ENGINE** button (main menu me):
  - 3 pages: `🎙 Voice` (Loudness, Auto Loudness, Clarity, Denoise, Compressor) ·
    `🎼 Tone` (Bass, Treble, Stereo width) · `🌀 Effects` (Echo, Echo delay, Reverb, Overdrive)
  - har setting ke aage `➖` / `➕` buttons (change turant sab accounts pe live)
  - `🛡 Limiter: ON/OFF`
  - `🎯 Presets`: Clear Voice · Loud · Extreme · MAX VOICE · Bass Boost · Echo Hall · Flat
- Bottom keyboard ke mode buttons ab inhi presets ko lagate hain:
  `MUSIC MODE -> Bass Boost` · `FIGHT MODE -> Extreme` · `HOT MODE -> MAX VOICE` ·
  `CLEAR LOUD -> Clear Voice`
- Settings MongoDB `state` collection me `voice_settings` ke naam se save hoti hain.

### 2) 🛡 MUTE BYPASS (per account, v9 PRO se)
Account par tap karo -> **🛡 MUTE BYPASS** (ya main menu ka 🛡 MUTE BYPASS button):
- **🔀 Speaker track** — audio SPEAKER (screen-share) track se jata hai, group ka mic-mute
  is par lagta hi nahi. (Library me speaker track na ho to apne aap microphone pe fallback.)
- **🛡 Auto-Unmute** — group jab mute kare (Telegram ke group-call updates se turant pata
  chalta hai) aur account ke paas *Manage Video Chats* right ho, to khud ko wapas unmute.
- **🔁 Relay via** — audio kisi doosre account (helper) se nikalti hai. Helper ko target
  group me member hona chahiye. Toggle dabate hi helper target calls me join ho jata hai.
- **🕵️ Account hide** — target group me account ko **anonymous admin** bana deta hai
  (naam ki jagah group dikhta hai). "Apply hide now" sab targets pe lagata hai.
- Screen par live status: group-muted?, hide ON/OFF, speaker ON/OFF, auto-unmute hits,
  relay helper, bypass se bheje gaye frames.
- Settings `bypass_settings` ke naam se save hoti hain, restart pe wapas lag jati hain.

### 3) Saaf-suthra code + samajhne layak UI
- 700+ line ka dead slash-command code hata diya (bot pehle se button-only tha).
- `LIMIT_BYPASS`, `FX_HARD_CAP`, `GAIN_MAX`, purane FX sliders / glitch / ringmod /
  mute_audio wala purana `process_pcm` — sab hata diya. Ek hi audio engine hai.
- **🔇 MUTE** ab kuch karta hai: audio pause ho jati hai, **🔊 UNMUTE** se wapas chalu.
- Bottom keyboard: `🎛️ CONTROL PANEL` -> `🎚️ VOICE ENGINE` (wahi voice panel kholta hai).

### Changed files
- `newulimate.py` — merged bot (v2.0)
- `requirements.txt` — added `scipy>=1.11.0` (EQ/clarity filters)
- `README_RAILWAY.md`, `STATUS.md` — updated

### Tested
- Local mock harness (58 checks): all menu/voice buttons, presets, per-setting +/- limits,
  PCM pipeline (loud + silence), frame sending on MICROPHONE vs SPEAKER device, pause on
  mute, helper relay routing, unmute, anonymous-admin request, mute-watch raw update,
  bottom keyboard navigation.
- Real Telegram run still happens on Railway after redeploy.


## UI update (v3.0) — bottom keyboard only (no inline buttons)

- Every inline button / callback is gone. All menus are driven by the **bottom reply keyboard**.
- The keyboard changes with the screen:
  - **Main**: HELP / MENU · VC JOIN · VC LEAVE · SCREEN SHARE · SCREEN OFF · MUSIC/FIGHT/HOT/CLEAR ·
    MUTE / UNMUTE · ACCOUNTS · STATUS · VOICE ENGINE · MUTE BYPASS
  - **ACCOUNTS**: each account (🟢/🔴 name) · ADD ACCOUNT · MUTE BYPASS · REFRESH · MENU
  - **Account**: VC JOIN · SCREEN SHARE · MUTE BYPASS · TOGGLE MUTE · LOGOUT · ACCOUNTS
  - **MUTE BYPASS**: Account hide · Speaker track · Auto-Unmute · Relay via · Apply hide now · BACK
  - **VOICE ENGINE**: 🎙 VOICE / 🎼 TONE / 🌀 EFFECTS tabs · one button per setting with its live value ·
    🛡 Limiter · 🎯 PRESETS · MENU
  - **Setting**: ➖ LESS / ➕ MORE (one step) · ✏️ SET EXACT (send a number) · BACK · PRESETS
  - **Prompts** (add account / VC JOIN target / SET EXACT): ❌ CANCEL
- Voice engine stays exactly the fight_v9 PRO engine (Audio Studio):
  EQ/clarity, denoise, auto loudness, compressor, volume, overdrive, echo, reverb,
  stereo width, limiter + presets (clear / loud / extreme / MAX / bass / hall / flat).
- LOGOUT asks for confirmation (✅ YES, LOGOUT / ❌ NO).
- The previous panel message is removed when the next screen is sent, so the chat stays clean.
