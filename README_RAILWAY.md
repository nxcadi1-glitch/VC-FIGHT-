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
6. Login userbot accounts once via bot: `/login <name>` → `/phone +91...` → `/otp 12345` → `/2fa <pass>`.
   Session string goes straight into MongoDB, so it survives redeploys.
7. Use: `/relay <account> <target>` then `/fx` panel / `/fight` / `/hot` / `/volume 400000`.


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
