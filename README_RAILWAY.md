# TOXIC RELAY — Railway + MongoDB build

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
   | `PREFIX` | `$` |

5. Deploy. Logs should show:
   `🗄️ storage: MongoDB toxic_relay · limit_bypass=ON`
   `🩺 health server listening on :8080`
   `🟢 Bot ready! Accounts: N`
6. Login userbot accounts once via bot: `$login <name>` → `$phone +91...` → `$otp 12345` → `$2fa <pass>`.
   Session string goes straight into MongoDB, so it survives redeploys.
7. Use: `$relay <account> <target>` then `$fx` panel / `$fight` / `$hot` / `$volume 400000`.

## Notes

- `$db` shows whether MongoDB is actually connected.
- Environment variables are read from Railway Variables, `load_dotenv()` is only for local runs.
