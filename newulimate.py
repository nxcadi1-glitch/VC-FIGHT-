"""
TOXIC RELAY — MAX LOUD (controlled) + CONTINUOUS AUDIO + CRASH-PROOF
+ RAID + VOICE PRESETS + PER-TARGET GAIN + AUTO-REJOIN + RATE LIMIT
+ LIVE BYPASS + MUTE LOOP + OUTPUT MODES
"""
import asyncio
import io
import json
import math
import os
import re
import shlex
import subprocess
import tempfile
import logging
import time
from array import array
from collections import deque
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor as _SSThreadPool

from dotenv import load_dotenv
load_dotenv()

import numpy as np

from telethon import TelegramClient, events
from telethon.sessions import StringSession
from telethon.tl.custom import Button

from pytgcalls import PyTgCalls
from pytgcalls import filters as tg_filters

from pytgcalls.types import (
    Device,
    Direction,
    ExternalMedia,
    MediaStream,
    RecordStream,
    StreamFrames,
)

from pytgcalls.types.raw import AudioParameters

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

try:
    from pytgcalls.types.raw import (
        Stream as _SSRawStream,
        VideoStream as _SSRawVideoStream,
        VideoParameters as _SSVideoParameters,
        AudioStream as _SSRawAudioStream,
    )
    from ntgcalls import MediaSource as _SSMediaSource
    SS_RAW_OK = True
except Exception:
    SS_RAW_OK = False


# ============================================================
# CONFIG
# ============================================================

_API_ID_RAW = os.getenv("API_ID", "31020344").strip()
try:
    API_ID = int(_API_ID_RAW)
except ValueError:
    raise SystemExit(f"API_ID must be an integer, got {_API_ID_RAW!r}")
API_HASH = os.getenv("API_HASH", "cde17ed2d61a4927b06173e0410eed51")
BOT_TOKEN = os.getenv("BOT_TOKEN", "9078565299:AAEkgTnRVKwo2xGxgSSw7MGJziJogK1TRI0")

OWNER_IDS = {
    int(_oid)
    for _oid in re.split(r"[,\s]+", os.getenv("OWNER_ID", "8673810421").strip())
    if _oid.lstrip("-").isdigit()
}
OWNER_ID = min(OWNER_IDS) if OWNER_IDS else 0

PHONE = os.getenv("PHONE_NUMBER", "").strip()
PREFIX = os.getenv("PREFIX", "/")

SESSIONS_FILE = os.getenv("SESSIONS_FILE", "./data/sessions.json")
SS_DIR = os.getenv("SS_DIR", os.path.join(tempfile.gettempdir(), "classy_screenshare"))

if not API_ID or not API_HASH or not BOT_TOKEN:
    raise SystemExit("Missing API_ID, API_HASH or BOT_TOKEN")

Path(SESSIONS_FILE).parent.mkdir(parents=True, exist_ok=True)
Path(SS_DIR).mkdir(parents=True, exist_ok=True)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
ss_log = logging.getLogger("ss")

# ============================================================
# PRETTY FONT + BOTTOM KEYBOARD UI  (v1.3)
# Fancy style: UPPERCASE -> bold math, lowercase -> small caps
# (same style as:  𝐍 x ᴄ ፝֟፝֟ 𝐀 ᴅ ɪ )
# ============================================================
_FANCY_UP = {chr(c): chr(0x1D400 + (c - 65)) for c in range(65, 91)}
_FANCY_LOW = {
    "a": "\u1d00", "b": "\u0299", "c": "\u1d04", "d": "\u1d05", "e": "\u1d07",
    "f": "\ua730", "g": "\u0262", "h": "\u029c", "i": "\u026a", "j": "\u1d0a",
    "k": "\u1d0b", "l": "\u029f", "m": "\u1d0d", "n": "\u0274", "o": "\u1d0f",
    "p": "\u1d18", "q": "q", "r": "\u0280", "s": "\ua731", "t": "\u1d1b",
    "u": "\u1d1c", "v": "\u1d20", "w": "\u1d21", "x": "x", "y": "\u028f",
    "z": "\u1d22",
}
_FANCY_DIG = {str(d): chr(0x1D7CE + d) for d in range(10)}
_FANCY_MAP = {**_FANCY_UP, **_FANCY_LOW, **_FANCY_DIG}
_REV_FANCY = {v: k for k, v in _FANCY_MAP.items() if v != k}
for _i in range(26):
    _REV_FANCY[chr(0x1D41A + _i)] = chr(97 + _i)   # bold lowercase too
    _REV_FANCY[chr(0x1D434 + _i)] = chr(65 + _i)   # math italic uppercase


def fstr(text):
    """Plain text -> fancy UI font."""
    if text is None:
        return ""
    return "".join(_FANCY_MAP.get(ch, ch) for ch in str(text))


def _de_fancy(text):
    """Fancy UI font -> plain ASCII (so fancy commands / button text still work)."""
    if not text:
        return ""
    return "".join(_REV_FANCY.get(ch, ch) for ch in str(text))


_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
_ENTITY_RE = re.compile(r"&(?:[a-zA-Z]+|#\d+|#x[0-9a-fA-F]+);")
_URL_RE = re.compile(r"https?://\S+")


def fancy_html(text):
    """Fancy font for message text; keeps HTML tags, entities and URLs untouched."""
    if text is None:
        return ""
    s = str(text)
    out = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "<":
            m = _HTML_TAG_RE.match(s, i)
            if m:
                out.append(m.group(0))
                i = m.end()
                continue
        if ch == "&":
            m = _ENTITY_RE.match(s, i)
            if m:
                out.append(m.group(0))
                i = m.end()
                continue
        if ch == "h" and (s.startswith("http://", i) or s.startswith("https://", i)):
            m = _URL_RE.match(s, i)
            if m:
                out.append(m.group(0))
                i = m.end()
                continue
        out.append(_FANCY_MAP.get(ch, ch))
        i += 1
    return "".join(out)


# ---- UI: bottom reply keyboard only (NO inline buttons / NO slash commands) ----
NAV_BUTTONS = [
    [("🚀 HELP / MENU",)],
    [("🟢 VC JOIN",), ("🔴 VC LEAVE",)],
    [("🖥️ SCREEN SHARE",), ("🌓 SCREEN OFF",)],
    [("🎵 MUSIC MODE",), ("⚔️ FIGHT MODE",)],
    [("🔥 HOT MODE",), ("✨ CLEAR LOUD",)],
    [("🔇 MUTE",), ("🔊 UNMUTE",)],
    [("👤 ACCOUNTS",), ("📊 STATUS",)],
    [("🎛️ CONTROL PANEL",)],
]

_NAV_MAP = {
    "help menu": "help", "help": "help", "menu": "help", "start": "help",
    "vc join": "vjoin", "join": "vjoin",
    "vc leave": "vleave", "leave": "vleave",
    "screen share": "screen",
    "screen off": "screenoff",
    "music mode": "music", "music": "music",
    "fight mode": "fight", "fight": "fight",
    "hot mode": "hot", "hot": "hot",
    "clear loud": "clear", "clear": "clear",
    "mute": "mute",
    "unmute": "unmute",
    "accounts": "accounts", "add account": "acc_add",
    "status": "status",
    "control panel": "panel", "panel": "panel", "control": "panel",
}

# (chat_id, user_id) -> {"kind": "vjoin"|"addname"|"addphone"|"addotp"|"add2fa", ...}
ui_pending = {}
# Reply-keyboard routing for every formerly-inline control.
_reply_actions = {}
_last_bot_message = {}


def _norm_button_text(value):
    value = _de_fancy(value or "").lower()
    value = value.replace("\ufe0f", "").replace("\u200d", "")
    return re.sub(r"\s+", " ", value).strip()


def _inline_rows_to_reply(rows, event=None):
    """Convert every legacy inline-button row to a reply keyboard and retain its action."""
    from telethon.tl import types as _tl
    converted, actions = [], {}
    for row in rows or []:
        out_row = []
        for item in row:
            # Telethon Button.inline returns a Button wrapper around a TL callback button.
            raw = getattr(item, "button", None) or item
            label = (getattr(item, "text", None) or getattr(raw, "text", None)
                     or getattr(item, "label", None))
            data = (getattr(item, "data", None) or getattr(raw, "data", None))
            if label is None:
                continue
            label = str(label)
            # Use Telethon's public Button.text factory; KeyboardButton itself is
            # an abstract TL constructor in newer Telethon builds.
            from telethon import Button as _Button
            out_row.append(_Button.text(fstr(label)).button)
            if data is not None:
                if isinstance(data, bytes):
                    data = data.decode("utf-8", "ignore")
                actions[_norm_button_text(label)] = str(data)
        if out_row:
            converted.append(_tl.KeyboardButtonRow(buttons=out_row))
    if event is not None:
        _reply_actions[(event.chat_id, event.sender_id)] = actions
    return _tl.ReplyKeyboardMarkup(rows=converted, resize=True, single_use=False,
                                   selective=False, persistent=True)


class _ReplyActionEvent:
    """Adapts a reply-keyboard text press to the existing callback handlers."""
    def __init__(self, source, data):
        self.source = source
        self.data = data.encode() if isinstance(data, str) else data
        self.chat_id = source.chat_id
        self.sender_id = source.sender_id
        self.message = source.message
        self.client = source.client

    async def edit(self, text, buttons=None, parse_mode=None, **kwargs):
        # Reply-keyboard buttons cannot edit a message; replace the previous bot
        # response with a fresh one while preserving the existing callback flow.
        return await _ereply(self.source, text, buttons=buttons, parse_mode=parse_mode, **kwargs)

    async def answer(self, *args, **kwargs):
        return None

    async def delete(self):
        key = (self.chat_id, self.sender_id)
        mid = _last_bot_message.pop(key, None)
        if mid:
            try:
                await self.client.delete_messages(self.chat_id, [mid])
            except Exception:
                pass


def _kb_button(label):
    """Create a real Telethon reply-keyboard button via its public factory."""
    try:
        from telethon import Button as _Button
        return _Button.text(fstr(label)).button
    except Exception:
        return None


def _main_keyboard():
    from telethon.tl import types as _tl
    rows = []
    for row in NAV_BUTTONS:
        btns = []
        for (label,) in row:
            b = _kb_button(label)
            if b is not None:
                btns.append(b)
        if btns:
            rows.append(_tl.KeyboardButtonRow(btns))
    try:
        return _tl.ReplyKeyboardMarkup(
            rows=rows, resize=True, single_use=False, selective=False, persistent=True
        )
    except TypeError:
        return _tl.ReplyKeyboardMarkup(
            rows=rows, resize=True, single_use=False, selective=False
        )


async def _ereply(event, text, **kw):
    """Send a clean bot response and keep every control on the bottom keyboard."""
    try:
        text = fancy_html(text)
    except Exception:
        pass
    buttons = kw.get("buttons")
    if isinstance(buttons, (list, tuple)):
        kw["buttons"] = _inline_rows_to_reply(buttons, event)
    elif buttons is None:
        kw["buttons"] = _main_keyboard()
        _reply_actions[(event.chat_id, event.sender_id)] = {}
    key = (event.chat_id, event.sender_id)
    previous = _last_bot_message.get(key)
    if previous:
        try:
            await event.client.delete_messages(event.chat_id, [previous])
        except Exception:
            pass
    sent = await event.reply(text, **kw)
    try:
        _last_bot_message[key] = sent.id
    except Exception:
        pass
    return sent


def _nav_key(raw):
    t = _de_fancy(raw or "").lower()
    t = re.sub(r"[^a-z0-9]+", " ", t).strip()
    return _NAV_MAP.get(t)


def _apply_preset(kind):
    base = {
        "volume": FX_TOP, "gain": 50000.0, "loudness": FX_TOP,
        "bass": FX_TOP, "treble": FX_TOP,
        "voiceboost": "on",
        "echo": "off", "echo_delay": 50000, "echo_decay": 1.0,
        "reverb": "off", "reverb_room": 50000, "reverb_damp": 1.0,
        "glitch": "off", "glitch_intensity": 50000, "glitch_rate": 50000,
        "mode": "normal",
        "voice_preset": "off", "pitch_semitones": 0.0,
        "ultra_loud": True, "low_latency": True, "max_loud": True,
    }
    if kind == "music":
        base["mode"] = "music"
    elif kind == "fight":
        base["mode"] = "fight"
    elif kind == "clear":
        base["max_loud"] = False
    fx.update(base)


# ============================================================
# BUTTON UI — main menu / accounts / login / controls (reply keyboard only)
# ============================================================

def _btn(label, data):
    return Button.inline(fstr(label), data.encode())


def _cancel_row(data="ui:cancel"):
    return [_btn("❌ CANCEL", data)]


def _ui_main_text():
    relays = sum(len(t) for acc in accounts.values() for t in acc.relay_targets.values())
    return (
        "🎙️ <b>TOXIC RELAY — MAX LOUD</b>\n\n"
        f"👤 Accounts: <b>{len(accounts)}</b>   🎧 Relays: <b>{relays}</b>\n"
        f"🎵 Mode: <b>{str(fx.get('mode', 'normal')).upper()}</b>   🔊 Vol: <b>{fx['volume']:g}</b>\n\n"
        "Neeche ke buttons se sab kuch control hota hai — koi command type karne ki zaroorat nahi."
    )


def _ui_main_kb():
    return [
        [_btn("🎙️ VC JOIN", "ui:vjoin"), _btn("🔴 VC LEAVE", "ui:vleave")],
        [_btn("🖥️ SCREEN SHARE", "ui:screen"), _btn("🌓 SCREEN OFF", "ui:screenoff")],
        [_btn("🎵 MUSIC", "ui:mode:music"), _btn("⚔️ FIGHT", "ui:mode:fight")],
        [_btn("🔥 HOT", "ui:mode:hot"), _btn("✨ CLEAR", "ui:mode:clear")],
        [_btn("🔇 MUTE", "ui:mute"), _btn("🔊 UNMUTE", "ui:unmute")],
        [_btn("👤 ACCOUNTS", "ui:accounts"), _btn("🎛️ FX PANEL", "ui:fx")],
        [_btn("📊 STATUS", "ui:status"), _btn("🔄 REFRESH", "ui:menu")],
    ]


def _ui_status_text():
    lines = ["📊 <b>STATUS</b>", "", f"👤 Accounts: <b>{len(accounts)}</b>"]
    for name, acc in accounts.items():
        st = "🟢" if acc.started else "🔴"
        nrel = sum(len(t) for t in acc.relay_targets.values())
        lines.append(f"{st} <code>{name}</code> · relays {nrel} {'🔇' if acc.is_muted else '🔊'}")
    lines.append("")
    lines.append(f"🎵 Mode: <b>{fx.get('mode', 'normal')}</b>")
    lines.append(f"🎧 Output: <b>{fx.get('output_mode', 'normal')}</b>")
    lines.append(f"🔊 UltraLoud: <b>{fx.get('ultra_loud', True)}</b>")
    lines.append(f"💥 MaxLoud: <b>{fx.get('max_loud', True)}</b>")
    lines.append(f"⚡ LowLatency: <b>{fx.get('low_latency', True)}</b>")
    lines.append(f"👑 SUDO users: <b>{len(sudo_users)}</b>")
    return "\n".join(lines)


def _ui_accounts_text():
    if not accounts:
        return (
            "👤 <b>ACCOUNTS</b>\n\n"
            "📭 Abhi koi account login nahi hai.\n\n"
            "Neeche ➕ ADD ACCOUNT dabao — naam, phone, code sab button flow me pucha jayega."
        )
    lines = ["👤 <b>ACCOUNTS</b>", ""]
    for name, acc in accounts.items():
        st = "🟢" if acc.started else "🔴"
        uid = acc.me.id if acc.me else "?"
        nrel = sum(len(t) for t in acc.relay_targets.values())
        lines.append(
            f"{st} <code>{name}</code> · ID <code>{uid}</code> · relays {nrel} "
            f"{'🔇' if acc.is_muted else '🔊'}"
        )
    lines.append("")
    lines.append("Kisi account pe tap karke uske controls kholo.")
    return "\n".join(lines)


def _ui_accounts_kb():
    rows = []
    for name, acc in accounts.items():
        st = "🟢" if acc.started else "🔴"
        rows.append([_btn(f"{st} {name}", f"ui:acc:{name}")])
    rows.append([_btn("➕ ADD ACCOUNT", "ui:acc_add")])
    rows.append([_btn("🔄 REFRESH", "ui:accounts"), _btn("⬅️ MENU", "ui:menu")])
    return rows


def _ui_account_text(name):
    acc = _account_by_name(name)
    if not acc:
        return f"❌ Account <code>{name}</code> nahi mila."
    st = "🟢 online" if acc.started else "🔴 offline"
    uid = acc.me.id if acc.me else "?"
    nrel = sum(len(t) for t in acc.relay_targets.values())
    return (
        f"👤 <b>{name}</b>\n\n"
        f"Status: <b>{st}</b>\n"
        f"User ID: <code>{uid}</code>\n"
        f"Relays: <b>{nrel}</b>\n"
        f"Audio: <b>{'🔇 muted' if acc.is_muted else '🔊 unmuted'}</b>"
    )


def _ui_account_kb(name):
    return [
        [_btn("🎙️ VC JOIN", f"ui:vjoin:{name}"), _btn("🖥️ SCREEN SHARE", f"ui:screen:{name}")],
        [_btn("🔊 TOGGLE MUTE", f"ui:mtoggle:{name}")],
        [_btn("🚪 LOGOUT", f"ui:logout:{name}")],
        [_btn("⬅️ ACCOUNTS", "ui:accounts")],
    ]


async def _ui_prompt_vjoin(event, name):
    ui_pending[(event.chat_id, event.sender_id)] = {"kind": "vjoin", "acc": name}
    await _ereply(
        event,
        "🎙️ <b>VC JOIN</b>\n\n"
        f"Account: <code>{name}</code>\n"
        f"Source chat: <code>{event.chat_id}</code>\n\n"
        "🎯 Target chat ka ID bhejo (e.g. <code>-1001234567890</code>)",
        buttons=[_cancel_row()],
        parse_mode="html",
    )


async def _ui_vjoin_start(event):
    if not accounts:
        await _ereply(
            event,
            "📭 Koi account login nahi hai.\nPehle ➕ ADD ACCOUNT dabao.",
            buttons=[[_btn("➕ ADD ACCOUNT", "ui:acc_add")], [_btn("⬅️ MENU", "ui:menu")]],
            parse_mode="html",
        )
        return
    if len(accounts) == 1:
        name = next(iter(accounts))
        acc = accounts[name]
        if not acc.started:
            await _ereply(event, f"❌ account <code>{name}</code> offline hai", parse_mode="html")
            return
        await _ui_prompt_vjoin(event, name)
        return
    rows = [[_btn(name, f"ui:vjoin:{name}")] for name in accounts]
    rows.append([_btn("⬅️ MENU", "ui:menu")])
    await _ereply(event, "🎙️ <b>VC JOIN</b>\n\nAccount choose karo:", buttons=rows, parse_mode="html")


async def _ui_vleave(chat_id):
    results = []
    any_left = False
    for name, acc in accounts.items():
        if chat_id in acc.relay_targets:
            r = await acc.relay_off(chat_id)
            results.append(f"{name}: {r}")
            any_left = True
    return "\n".join(results) if any_left else "ℹ️ is chat par koi relay active nahi hai"


async def _ui_screen_start(chat_id, acc):
    try:
        ok, err = await screenshare_start(chat_id, acc)
    except Exception as e:
        ok, err = False, f"{type(e).__name__}: {e}"
    return ok, err


async def _ui_screen_off(chat_id):
    try:
        return await screenshare_stop(chat_id)
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


async def _ui_screen_start_flow(event):
    if not accounts:
        await _ereply(
            event,
            "📭 Koi account login nahi hai.\nPehle ➕ ADD ACCOUNT dabao.",
            buttons=[[_btn("➕ ADD ACCOUNT", "ui:acc_add")], [_btn("⬅️ MENU", "ui:menu")]],
            parse_mode="html",
        )
        return
    if len(accounts) == 1:
        name = next(iter(accounts))
        acc = accounts[name]
        if not acc.started:
            await _ereply(event, f"❌ account <code>{name}</code> offline hai", parse_mode="html")
            return
        ok, err = await _ui_screen_start(event.chat_id, acc)
        await _ereply(
            event,
            ("🖥️ <b>SCREEN SHARE ON</b>" if ok else f"❌ screen share failed: {err}"),
            buttons=_ui_main_kb(),
            parse_mode="html",
        )
        return
    rows = [[_btn(name, f"ui:screen:{name}")] for name in accounts]
    rows.append([_btn("⬅️ MENU", "ui:menu")])
    await _ereply(event, "🖥️ <b>SCREEN SHARE</b>\n\nAccount choose karo:", buttons=rows, parse_mode="html")


# ---- account add (button flow: name -> phone -> code -> 2FA) ----

async def _ui_add_prompt_name(event):
    ui_pending[(event.chat_id, event.sender_id)] = {"kind": "addname"}
    await _ereply(
        event,
        "➕ <b>ADD ACCOUNT</b>\n\n"
        "<b>Step 1/4</b> — Account ka naam bhejo\n"
        "Sirf a-z, 0-9, _ , - · 2 se 32 characters\n\n"
        "Example: <code>acc1</code>",
        buttons=[_cancel_row()],
        parse_mode="html",
    )


async def _ui_add_prompt_phone(event, name):
    ui_pending[(event.chat_id, event.sender_id)] = {"kind": "addphone", "name": name}
    await _ereply(
        event,
        f"➕ <b>ADD ACCOUNT — {name}</b>\n\n"
        "<b>Step 2/4</b> — 📞 Phone number bhejo\n"
        "Country code ke saath, bina space\n\n"
        "Example: <code>+91XXXXXXXXXX</code>",
        buttons=[_cancel_row()],
        parse_mode="html",
    )


async def _ui_add_prompt_otp(event, name, phone):
    ui_pending[(event.chat_id, event.sender_id)] = {"kind": "addotp", "name": name}
    await _ereply(
        event,
        f"➕ <b>ADD ACCOUNT — {name}</b>\n\n"
        "<b>Step 3/4</b> — 🔐 Code bhejo\n"
        f"Telegram ne <code>{phone}</code> pe code bheja hai (5 digits)\n\n"
        "Example: <code>12345</code>",
        buttons=[_cancel_row()],
        parse_mode="html",
    )


async def _ui_add_prompt_2fa(event, name):
    ui_pending[(event.chat_id, event.sender_id)] = {"kind": "add2fa", "name": name}
    await _ereply(
        event,
        f"➕ <b>ADD ACCOUNT — {name}</b>\n\n"
        "<b>Step 4/4</b> — 🔐 2FA password bhejo\n"
        "Ye aapke Telegram account ka 2-step password hai (code nahi).",
        buttons=[_cancel_row()],
        parse_mode="html",
    )


def _ui_clear_pending(key):
    st = ui_pending.pop(key, None)
    uid = key[1] if key else None
    if uid is not None:
        p = pending_logins.pop(uid, None)
        if p:
            try:
                cl = p.get("client")
                if cl is not None and cl.is_connected():
                    asyncio.create_task(cl.disconnect())
            except Exception:
                pass
    return st


# ---- callback handler for every "ui:" button ----

async def ui_callback(event, raw):
    parts = raw.split(":")
    act = parts[1] if len(parts) > 1 else ""
    arg = ":".join(parts[2:]) if len(parts) > 2 else ""
    cid = event.chat_id or (event.message.chat_id if event.message else None)
    uid = event.sender_id
    key = (cid, uid)

    async def show(text, kb, toast=None):
        try:
            await event.edit(fancy_html(text), buttons=kb, parse_mode="html")
        except Exception:
            pass
        try:
            await event.answer(fstr(toast) if toast else "")
        except Exception:
            pass

    if act == "noop":
        await event.answer()
        return

    if act == "menu":
        ui_pending.pop(key, None)
        await show(_ui_main_text(), _ui_main_kb())
        return

    if act == "cancel":
        _ui_clear_pending(key)
        await show("❌ cancelled\n\n" + _ui_main_text(), _ui_main_kb(), toast="cancelled")
        return

    if act == "status":
        await show(
            _ui_status_text(),
            [[_btn("🔄 REFRESH", "ui:status"), _btn("⬅️ MENU", "ui:menu")]],
        )
        return

    if act == "accounts":
        await show(_ui_accounts_text(), _ui_accounts_kb())
        return

    if act == "acc":
        name = arg
        if not _account_by_name(name):
            await show(_ui_accounts_text(), _ui_accounts_kb(), toast="account not found")
            return
        await show(_ui_account_text(name), _ui_account_kb(name))
        return

    if act == "acc_add":
        await show(
            "➕ <b>ADD ACCOUNT</b>\n\n"
            "<b>Step 1/4</b> — Account ka naam bhejo\n"
            "Sirf a-z, 0-9, _ , - · 2 se 32 characters\n\n"
            "Example: <code>acc1</code>",
            [_cancel_row()],
        )
        ui_pending[key] = {"kind": "addname"}
        return

    if act == "logout":
        name = arg
        acc = accounts.pop(name, None)
        if not acc:
            await show(_ui_accounts_text(), _ui_accounts_kb(), toast="not found")
            return
        try:
            await acc.relay_off_all()
        except Exception:
            pass
        try:
            await acc.stop()
        except Exception:
            pass
        data = _session_load()
        data.pop(name, None)
        _session_save(data)
        await show(f"✅ <code>{name}</code> logged out\n\n" + _ui_accounts_text(),
                   _ui_accounts_kb(), toast="logged out")
        return

    if act == "mtoggle":
        name = arg
        acc = _account_by_name(name)
        if not acc:
            await show(_ui_accounts_text(), _ui_accounts_kb(), toast="not found")
            return
        acc.is_muted = not acc.is_muted
        await show(_ui_account_text(name), _ui_account_kb(name),
                   toast=f"{'muted' if acc.is_muted else 'unmuted'}")
        return

    if act == "vjoin":
        if arg:
            acc = _account_by_name(arg)
            if not acc or not acc.started:
                await show("❌ account available nahi hai", _ui_main_kb(), toast="not available")
                return
            ui_pending[key] = {"kind": "vjoin", "acc": arg}
            await show(
                "🎙️ <b>VC JOIN</b>\n\n"
                f"Account: <code>{arg}</code>\n"
                f"Source chat: <code>{cid}</code>\n\n"
                "🎯 Target chat ka ID bhejo (e.g. <code>-1001234567890</code>)",
                [_cancel_row()],
            )
            return
        if not accounts:
            await show("📭 Koi account login nahi hai.\n\n➕ ADD ACCOUNT dabao.",
                       [[_btn("➕ ADD ACCOUNT", "ui:acc_add")], [_btn("⬅️ MENU", "ui:menu")]])
            return
        if len(accounts) == 1:
            name = next(iter(accounts))
            if not accounts[name].started:
                await show(f"❌ account <code>{name}</code> offline hai", _ui_main_kb())
                return
            ui_pending[key] = {"kind": "vjoin", "acc": name}
            await show(
                "🎙️ <b>VC JOIN</b>\n\n"
                f"Account: <code>{name}</code>\n"
                f"Source chat: <code>{cid}</code>\n\n"
                "🎯 Target chat ka ID bhejo (e.g. <code>-1001234567890</code>)",
                [_cancel_row()],
            )
            return
        rows = [[_btn(name, f"ui:vjoin:{name}")] for name in accounts]
        rows.append([_btn("⬅️ MENU", "ui:menu")])
        await show("🎙️ <b>VC JOIN</b>\n\nAccount choose karo:", rows)
        return

    if act == "vleave":
        txt = await _ui_vleave(cid)
        await show(txt, _ui_main_kb(), toast="left")
        return

    if act == "screen":
        if arg:
            acc = _account_by_name(arg)
            if not acc or not acc.started:
                await show("❌ account available nahi hai", _ui_main_kb(), toast="not available")
                return
            ok, err = await _ui_screen_start(cid, acc)
            await show(
                "🖥️ <b>SCREEN SHARE</b>\n\n"
                f"Account: <code>{arg}</code>\n"
                + ("✅ Started" if ok else f"❌ Failed: {err}"),
                _ui_main_kb(),
                toast="started" if ok else "failed",
            )
            return
        if not accounts:
            await show("📭 Koi account login nahi hai.\n\n➕ ADD ACCOUNT dabao.",
                       [[_btn("➕ ADD ACCOUNT", "ui:acc_add")], [_btn("⬅️ MENU", "ui:menu")]])
            return
        if len(accounts) == 1:
            name = next(iter(accounts))
            acc = accounts[name]
            if not acc.started:
                await show(f"❌ account <code>{name}</code> offline hai", _ui_main_kb())
                return
            ok, err = await _ui_screen_start(cid, acc)
            await show(
                ("🖥️ <b>SCREEN SHARE ON</b>" if ok else f"❌ screen share failed: {err}"),
                _ui_main_kb(),
                toast="started" if ok else "failed",
            )
            return
        rows = [[_btn(name, f"ui:screen:{name}")] for name in accounts]
        rows.append([_btn("⬅️ MENU", "ui:menu")])
        await show("🖥️ <b>SCREEN SHARE</b>\n\nAccount choose karo:", rows)
        return

    if act == "screenoff":
        ok, err = await _ui_screen_off(cid)
        await show(
            ("🛑 <b>SCREEN SHARE OFF</b>" if ok else "ℹ️ screen share chal raha hi nahi tha"),
            _ui_main_kb(),
            toast="stopped" if ok else "not running",
        )
        return

    if act == "mode":
        kind = arg if arg in ("music", "fight", "hot", "clear") else "hot"
        _apply_preset(kind)
        label = {
            "music": "🎵 MUSIC MODE — MAX LOUD",
            "fight": "⚔️ FIGHT MODE — MAX LOUD",
            "hot": "🔥 HOT PRESET — MAX LOUD",
            "clear": "✨ CLEAR PRESET",
        }[kind]
        await show(label + "\n\n" + _ui_main_text(), _ui_main_kb(), toast=kind)
        return

    if act == "mute":
        for a in accounts.values():
            a.is_muted = True
        await show(f"🔇 all muted ({len(accounts)}) — audio continues\n\n" + _ui_main_text(),
                   _ui_main_kb(), toast="muted")
        return

    if act == "unmute":
        for a in accounts.values():
            a.is_muted = False
        await show(f"🔊 all unmuted ({len(accounts)})\n\n" + _ui_main_text(),
                   _ui_main_kb(), toast="unmuted")
        return

    if act == "fx":
        await show(_fx_panel_text(), _fx_panel())
        return

    await event.answer()


# ---- plain-text handler: pending inputs (target id / account add) + bottom keyboard ----

async def nav_handler(event):
    raw = (event.raw_text or "").strip()
    if not raw or raw.startswith(PREFIX):
        return
    chat_id = event.chat_id
    uid = event.sender_id
    key = (chat_id, uid)
    txt = _de_fancy(raw).strip()

    # Route dynamically generated reply-keyboard buttons to their original actions.
    action = _reply_actions.get(key, {}).get(_norm_button_text(raw))
    if action:
        adapter = _ReplyActionEvent(event, action)
        if action.startswith("ui:"):
            await ui_callback(adapter, action)
        elif action.startswith(("fx:", "fxt:")) or action in ("fx_noop", "fx_refresh", "fx_reset", "fx_close"):
            await fx_callback(adapter)
        return

    pend = ui_pending.get(key)
    if pend:
        if not _is_authorized(uid):
            return
        kind = pend.get("kind")

        if kind == "vjoin":
            nums = re.findall(r"-?\d+", txt)
            if not nums:
                await _ereply(event, "🎯 Numeric chat ID bhejo (e.g. <code>-1001234567890</code>)",
                              buttons=[_cancel_row()], parse_mode="html")
                return
            ui_pending.pop(key, None)
            acc = _account_by_name(pend.get("acc", ""))
            if not acc or not acc.started:
                await _ereply(event, f"❌ account <code>{pend.get('acc')}</code> available nahi hai",
                              buttons=_ui_main_kb(), parse_mode="html")
                return
            targets = [int(x) for x in nums]
            result = await acc.relay_on(chat_id, None, targets=targets)
            await _ereply(event, result, buttons=_ui_main_kb(), parse_mode="html")
            return

        if kind == "addname":
            name = re.sub(r"[^A-Za-z0-9_\-]", "", txt).lower()
            if not name or len(name) < 2 or len(name) > 32:
                await _ereply(event, "❌ Naam galat hai.\nSirf a-z, 0-9, _ , - · 2-32 characters.\nDobara bhejo:",
                              buttons=[_cancel_row()], parse_mode="html")
                return
            if name in accounts:
                await _ereply(event, f"❌ <code>{name}</code> pehle se hai.\nDusra naam bhejo, ya usko pehle LOGOUT karo.",
                              buttons=[_cancel_row()], parse_mode="html")
                return
            await _ui_add_prompt_phone(event, name)
            return

        if kind == "addphone":
            phone = re.sub(r"[\s\-()]", "", txt)
            if not re.fullmatch(r"\+?\d{7,15}", phone):
                await _ereply(event, "❌ Phone galat hai. Country code ke saath bhejo.\nExample: <code>+91XXXXXXXXXX</code>",
                              buttons=[_cancel_row()], parse_mode="html")
                return
            name = pend.get("name")
            st = {
                "name": name, "phone": phone,
                "client": TelegramClient(StringSession(), API_ID, API_HASH),
                "stage": "phone_sent",
            }
            pending_logins[uid] = st
            cl = st["client"]
            try:
                if not cl.is_connected():
                    await asyncio.wait_for(cl.connect(), timeout=45)
                sent = await asyncio.wait_for(cl.send_code_request(phone), timeout=45)
                st["phone_code_hash"] = sent.phone_code_hash
            except Exception as e:
                pending_logins.pop(uid, None)
                ui_pending.pop(key, None)
                await _ereply(event,
                              f"❌ Code request failed: {type(e).__name__}: {e}\n\n"
                              "Dobara try karo — ➕ ADD ACCOUNT dabao.",
                              buttons=[[_btn("➕ ADD ACCOUNT", "ui:acc_add")], [_btn("⬅️ MENU", "ui:menu")]],
                              parse_mode="html")
                return
            await _ui_add_prompt_otp(event, name, phone)
            return

        if kind == "addotp":
            code = re.sub(r"\D", "", txt)
            if not code:
                await _ereply(event, "🔐 Sirf digits bhejo (code).", buttons=[_cancel_row()], parse_mode="html")
                return
            res = await _login_code(uid, code)
            st = pending_logins.get(uid)
            if st is None:
                ui_pending.pop(key, None)
                await _ereply(event, res, buttons=_ui_accounts_kb(), parse_mode="html")
                return
            if st.get("stage") == "password":
                await _ui_add_prompt_2fa(event, st.get("name", pend.get("name", "")))
                return
            await _ereply(event, res, buttons=[_cancel_row()], parse_mode="html")
            return

        if kind == "add2fa":
            res = await _login_password(uid, txt)
            st = pending_logins.get(uid)
            if st is None:
                ui_pending.pop(key, None)
                await _ereply(event, res, buttons=_ui_accounts_kb(), parse_mode="html")
                return
            await _ereply(event, res + "\n\nDobara password bhejo:", buttons=[_cancel_row()], parse_mode="html")
            return

        return

    act = _nav_key(raw)
    if not act:
        return
    if not _is_authorized(uid):
        return

    if act == "help":
        await _ereply(event, _ui_main_text(), buttons=_ui_main_kb(), parse_mode="html")
        return

    if act == "panel":
        await _ereply(event, _fx_panel_text(), buttons=_fx_panel(), parse_mode="html")
        return

    if act == "vjoin":
        await _ui_vjoin_start(event)
        return

    if act == "vleave":
        txt = await _ui_vleave(chat_id)
        await _ereply(event, txt, buttons=_ui_main_kb(), parse_mode="html")
        return

    if act == "screen":
        await _ui_screen_start_flow(event)
        return

    if act == "screenoff":
        ok, err = await _ui_screen_off(chat_id)
        await _ereply(
            event,
            ("🛑 <b>SCREEN SHARE OFF</b>" if ok else f"ℹ️ screen share chal raha hi nahi tha"),
            buttons=_ui_main_kb(),
            parse_mode="html",
        )
        return

    if act in ("music", "fight", "hot", "clear"):
        _apply_preset(act)
        label = {
            "music": "🎵 <b>MUSIC MODE — MAX LOUD</b>",
            "fight": "⚔️ <b>FIGHT MODE — MAX LOUD</b>",
            "hot": "🔥 <b>HOT PRESET — MAX LOUD</b>",
            "clear": "✨ <b>CLEAR PRESET</b>",
        }[act]
        await _ereply(event, label, buttons=_ui_main_kb(), parse_mode="html")
        return

    if act == "mute":
        for a in accounts.values():
            a.is_muted = True
        await _ereply(event, f"🔇 all muted ({len(accounts)}) — audio continues",
                      buttons=_ui_main_kb(), parse_mode="html")
        return

    if act == "unmute":
        for a in accounts.values():
            a.is_muted = False
        await _ereply(event, f"🔊 all unmuted ({len(accounts)})", buttons=_ui_main_kb(), parse_mode="html")
        return

    if act == "accounts":
        await _ereply(event, _ui_accounts_text(), buttons=_ui_accounts_kb(), parse_mode="html")
        return

    if act == "acc_add":
        await _ui_add_prompt_name(event)
        return

    if act == "status":
        await _ereply(event, _ui_status_text(), buttons=_ui_main_kb(), parse_mode="html")
        return


# ---- MongoDB (Railway / cloud friendly storage) ----
MONGO_URL = (
    os.getenv("MONGO_URL")
    or os.getenv("MONGODB_URI")
    or os.getenv("MONGO_URI")
    or ""
).strip()
if not MONGO_URL:
    _db_url = os.getenv("DATABASE_URL", "").strip()
    if _db_url.lower().startswith("mongodb"):
        MONGO_URL = _db_url
MONGO_DB_NAME = os.getenv("MONGO_DB", "toxic_relay")
MONGO_SESSIONS_COL = os.getenv("MONGO_SESSIONS_COL", "sessions")
MONGO_STATE_COL = os.getenv("MONGO_STATE_COL", "state")

try:
    from pymongo import MongoClient
    _MONGO_LIB_OK = True
except Exception:
    MongoClient = None
    _MONGO_LIB_OK = False

_mongo_client = None
_mongo_bad = False


def _mongo_db():
    """Return the MongoDB database handle, or None when Mongo is not configured."""
    global _mongo_client, _mongo_bad
    if _mongo_bad or not MONGO_URL or not _MONGO_LIB_OK:
        return None
    try:
        if _mongo_client is None:
            _mongo_client = MongoClient(
                MONGO_URL,
                serverSelectionTimeoutMS=8000,
                connectTimeoutMS=8000,
                socketTimeoutMS=15000,
                retryWrites=True,
                maxPoolSize=10,
            )
        return _mongo_client[MONGO_DB_NAME]
    except Exception as e:
        ss_log.warning("mongo connect failed: %s", e)
        _mongo_bad = True
        return None


def _mongo_ok():
    db = _mongo_db()
    if db is None:
        return False
    try:
        db.command("ping")
        return True
    except Exception as e:
        ss_log.warning("mongo ping failed: %s", e)
        return False


DSP_EXECUTOR = _SSThreadPool(max_workers=4)

# ============================================================
# GLOBALS
# ============================================================

bot = None
accounts: dict = {}
pending_logins: dict = {}
sudo_users = set()
watchdog_task = None
WATCHDOG_INTERVAL = int(os.getenv("WATCHDOG_INTERVAL", "30"))
rate_limit = {}
# $fight spam protection — LIMIT_BYPASS=1 (default) turns the cooldown off
RATE_WINDOW = float(os.getenv("RATE_WINDOW", "0"))
_MUTE_AUDIO_CACHE = {"pcm": None, "mtime": 0}

# ============================================================
# AUDIO
# ============================================================

SAMPLE_RATE = 48000
CHANNELS = 2
FX_SCALE = 50000.0
GAIN_DB_SCALE = 5000.0

# ---- LIMIT BYPASS ----
# 1 = uncapped loudness chain (default), 0 = original 50000 caps
LIMIT_BYPASS = os.getenv("LIMIT_BYPASS", "1").strip().lower() not in (
    "0", "false", "off", "no", "disabled"
)
FX_HARD_CAP = float(os.getenv("FX_HARD_CAP", "400000" if LIMIT_BYPASS else "50000"))
GAIN_MAX = float(os.getenv("GAIN_MAX", "150000" if LIMIT_BYPASS else "50000"))
MAX_MASTER = float(os.getenv("MAX_MASTER", "400" if LIMIT_BYPASS else "30"))
MAX_TARGET_GAIN = float(os.getenv("MAX_TARGET_GAIN", "8" if LIMIT_BYPASS else "3"))
FX_STEP = 2500 if LIMIT_BYPASS else 500
FX_TOP = FX_HARD_CAP if LIMIT_BYPASS else 50000.0
AGC_MAX = 90.0 if LIMIT_BYPASS else 40.0

# ============================================================
# FX SETTINGS
# ============================================================

fx = {
    "volume": FX_TOP,
    "gain": 50000.0,
    "loudness": FX_TOP,
    "bass": FX_TOP,
    "treble": FX_TOP,
    "voiceboost": "on",
    "echo": "off",
    "echo_delay": 50000,
    "echo_decay": 1.0,
    "reverb": "off",
    "reverb_room": 50000,
    "reverb_damp": 1.0,
    "glitch": "off",
    "glitch_intensity": 50000,
    "glitch_rate": 50000,
    "mode": "normal",
    "voice_preset": "off",
    "pitch_semitones": 0.0,
    "output_mode": "normal",
    "ultra_loud": True,
    "low_latency": True,
    "max_loud": True,
}

VOICE_PRESETS = {
    "robot":    {"pitch": 0,  "bass": 20000, "treble": 40000, "ringmod": True},
    "deep":     {"pitch": -4, "bass": 50000, "treble": 25000, "ringmod": False},
    "chipmunk": {"pitch": 6,  "bass": 10000, "treble": 50000, "ringmod": False},
    "demon":    {"pitch": -6, "bass": 50000, "treble": 30000, "ringmod": False},
    "echo_king":{"pitch": 0,  "bass": 30000, "treble": 35000, "ringmod": False, "echo": True},
}

LIMITS = {
    "volume":           (0,      FX_HARD_CAP, FX_STEP),
    "gain":             (-GAIN_MAX, GAIN_MAX, FX_STEP),
    "loudness":         (0,      FX_HARD_CAP, FX_STEP),
    "bass":             (0,      FX_HARD_CAP, FX_STEP),
    "treble":           (0,      FX_HARD_CAP, FX_STEP),
    "echo_delay":       (50,     50000, 200),
    "echo_decay":       (0.0,    5.0,   0.05),
    "reverb_room":      (0,      FX_HARD_CAP, FX_STEP),
    "reverb_damp":      (0.0,    5.0,   0.05),
    "glitch_intensity": (0,      50000, 500),
    "glitch_rate":      (0,      50000, 500),
}


# ============================================================
# HELPERS
# ============================================================

def clamp(value, low, high):
    return max(low, min(high, value))


def new_dsp_state():
    return {
        "low": [0.0, 0.0],
        "high_lp": [0.0, 0.0],
        "pres_lp": [0.0, 0.0],
        "de_lp": [0.0, 0.0],
        "air_lp": [0.0, 0.0],
        "rms": 0.08,
        "echo_buf_0": None, "echo_buf_1": None,
        "echo_idx_0": 0, "echo_idx_1": 0,
        "rev_buf_0_0": None, "rev_buf_0_1": None, "rev_buf_0_2": None,
        "rev_buf_1_0": None, "rev_buf_1_1": None, "rev_buf_1_2": None,
        "rev_idx_0_0": 0, "rev_idx_0_1": 0, "rev_idx_0_2": 0,
        "rev_idx_1_0": 0, "rev_idx_1_1": 0, "rev_idx_1_2": 0,
    }


def _fmt_val(key, val):
    if key in ("echo_decay", "reverb_damp"):
        return f"{float(val):.2f}"
    if key == "gain":
        return f"{float(val)/GAIN_DB_SCALE:+g} dB"
    return f"{float(val):g}"


def _apply_fx_change(key, delta):
    if key not in LIMITS:
        return None
    lo, hi, _step = LIMITS[key]
    cur = fx.get(key)
    if cur is None:
        cur = lo
    new = cur + delta
    new = max(lo, min(hi, new))
    if isinstance(cur, int) and not isinstance(cur, bool):
        new = int(round(new))
    else:
        new = round(float(new), 2)
    fx[key] = new
    return new


def _session_load():
    """Load userbot sessions — MongoDB first, JSON file as fallback."""
    db = _mongo_db()
    if db is not None:
        try:
            col = db[MONGO_SESSIONS_COL]
            out = {}
            for doc in col.find({}):
                name = doc.get("_id")
                s = doc.get("session")
                if name and s:
                    out[str(name)] = s
            if not out:
                # one-time migration: import old local sessions.json into Mongo
                try:
                    with open(SESSIONS_FILE) as f:
                        legacy = json.load(f) or {}
                except Exception:
                    legacy = {}
                if isinstance(legacy, dict) and legacy:
                    for name, sess in legacy.items():
                        if not sess:
                            continue
                        col.update_one(
                            {"_id": str(name)},
                            {"$set": {"session": sess, "updated_at": time.time()}},
                            upsert=True,
                        )
                        out[str(name)] = sess
                    ss_log.info("mongo: migrated %d session(s) from %s", len(out), SESSIONS_FILE)
            ss_log.info("mongo: loaded %d session(s)", len(out))
            return out
        except Exception as e:
            ss_log.warning("mongo session load failed (file fallback): %s", e)
    try:
        with open(SESSIONS_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def _session_save(data):
    """Persist userbot sessions — MongoDB first, JSON file as fallback."""
    db = _mongo_db()
    if db is not None:
        try:
            col = db[MONGO_SESSIONS_COL]
            names = [str(n) for n in data.keys()]
            for name, session_str in data.items():
                if not session_str:
                    continue
                col.update_one(
                    {"_id": str(name)},
                    {"$set": {"session": session_str, "updated_at": time.time()}},
                    upsert=True,
                )
            if names:
                col.delete_many({"_id": {"$nin": names}})
            else:
                col.delete_many({})
            return
        except Exception as e:
            ss_log.warning("mongo session save failed (file fallback): %s", e)
    try:
        Path(SESSIONS_FILE).parent.mkdir(parents=True, exist_ok=True)
        with open(SESSIONS_FILE, "w") as f:
            json.dump(data, f, indent=2)
    except Exception as e:
        ss_log.warning("sessions save failed: %s", e)


def _state_load(key, default=None):
    """Load a small state document (e.g. sudo list) from MongoDB."""
    db = _mongo_db()
    if db is None:
        return default
    try:
        doc = db[MONGO_STATE_COL].find_one({"_id": key})
        if not doc:
            return default
        return doc.get("value", default)
    except Exception as e:
        ss_log.warning("mongo state load failed (%s): %s", key, e)
        return default


def _state_save(key, value):
    db = _mongo_db()
    if db is None:
        return False
    try:
        db[MONGO_STATE_COL].update_one(
            {"_id": key},
            {"$set": {"value": value, "updated_at": time.time()}},
            upsert=True,
        )
        return True
    except Exception as e:
        ss_log.warning("mongo state save failed (%s): %s", key, e)
        return False


def _sudo_load():
    stored = _state_load("sudo_users", [])
    if isinstance(stored, list):
        for uid in stored:
            try:
                sudo_users.add(int(uid))
            except Exception:
                pass
    return sudo_users


def _sudo_save():
    _state_save("sudo_users", sorted(int(u) for u in sudo_users))


# ============================================================
# GLITCH
# ============================================================

def _apply_glitch(y, st, ch):
    mode = fx.get("glitch", "off")
    if mode == "off":
        return y
    try:
        intensity = fx.get("glitch_intensity", 0) / FX_SCALE
        rate = fx.get("glitch_rate", 0) / FX_SCALE

        if mode == "stutter":
            if np.random.random() < rate:
                hold_len = max(1, int(y.size * 0.3 * intensity))
                hold_len = min(hold_len, y.size)
                if hold_len < y.size:
                    y[-hold_len:] = y[-hold_len - 1]
            return y

        if mode == "bitcrush":
            bits = max(2, min(16, int(16 - 12 * intensity)))
            step = 2.0 ** (bits - 1)
            return np.round(y * step) / step

        if mode == "pitch":
            factor = 1.0 + intensity * 0.5
            if factor <= 1.001:
                return y
            idx = np.arange(0, y.size, factor).astype(int)
            idx = idx[idx < y.size]
            out = np.zeros_like(y)
            if idx.size > 0:
                out[:idx.size] = y[idx]
                if idx.size < y.size:
                    out[idx.size:] = out[idx.size - 1]
            return out

        if mode == "ringmod":
            freq = 30.0 + 200.0 * intensity
            t = np.arange(y.size) / SAMPLE_RATE
            mod = np.sin(2 * np.pi * freq * t).astype(np.float32)
            return y * mod

        if mode == "distort":
            drive = 1.0 + intensity * 20.0
            return np.tanh(y * drive) * 0.8

        if mode == "random":
            if np.random.random() < 0.4:
                choices = ["stutter", "bitcrush", "pitch", "ringmod", "distort"]
                chosen = choices[np.random.randint(0, len(choices))]
                old = fx["glitch"]
                fx["glitch"] = chosen
                try:
                    out = _apply_glitch(y, st, ch)
                finally:
                    fx["glitch"] = old
                return out
            return y
    except Exception:
        return y
    return y


# ============================================================
# DSP — MAX LOUD (controlled, no harsh clipping)
# ============================================================

def process_pcm(pcm: bytes, source: int) -> bytes:
    if not pcm:
        return pcm
    try:
        usable = len(pcm) - (len(pcm) % 2)
        if usable == 0:
            return pcm
        samples = np.frombuffer(pcm[:usable], dtype=np.int16).astype(np.float32) / 32768.0
        if samples.size == 0:
            return pcm
        acc = _account_for_source(source)
        if acc is None:
            return pcm
        st = acc.dsp_states.get(source)
        if st is None:
            st = new_dsp_state()
            acc.dsp_states[source] = st
        mode = fx.get("mode", "normal")

        if fx.get("low_latency", True):
            fx["echo"] = "off"
            fx["reverb"] = "off"

        frame_rms = float(np.sqrt(np.mean(samples * samples)))
        st["rms"] = st["rms"] * 0.90 + frame_rms * 0.10

        volume = max(0.0, fx["volume"]) / FX_SCALE
        loudness = max(0.0, fx["loudness"]) / FX_SCALE
        gain_db = fx["gain"] / GAIN_DB_SCALE

        try:
            gain_linear = 10.0 ** (gain_db / 20.0)
        except OverflowError:
            gain_linear = float("inf") if gain_db > 0 else 0.0

        voice_agc = 1.0
        if fx["voiceboost"] == "on":
            if mode == "music":
                voice_agc = clamp(0.70 / max(st["rms"], 0.004), 6.0, AGC_MAX)
            elif mode == "fight":
                voice_agc = clamp(0.70 / max(st["rms"], 0.003), 8.0, AGC_MAX * 1.3)
            else:
                voice_agc = clamp(0.65 / max(st["rms"], 0.004), 5.0, AGC_MAX)

        ultra_boost = 1.8 if fx.get("ultra_loud", True) else 1.0
        max_loud_boost = 3.5 if fx.get("max_loud", True) else 1.0
        master_raw = gain_linear * volume * loudness * voice_agc * ultra_boost * max_loud_boost
        master = max(0.01, min(MAX_MASTER, master_raw))

        bass_strength = max(0.0, fx["bass"]) / FX_SCALE
        treble_strength = max(0.0, fx["treble"]) / FX_SCALE

        if mode == "music":
            low_cutoff = 75.0
        elif mode == "fight":
            low_cutoff = 85.0
        else:
            low_cutoff = 80.0
        low_a = 1.0 - math.exp(-2.0 * math.pi * low_cutoff / SAMPLE_RATE)
        high_a = 1.0 - math.exp(-2.0 * math.pi * 3400.0 / SAMPLE_RATE)
        pres_a = 1.0 - math.exp(-2.0 * math.pi * 3000.0 / SAMPLE_RATE)
        de_a = 1.0 - math.exp(-2.0 * math.pi * 7000.0 / SAMPLE_RATE)
        air_a = 1.0 - math.exp(-2.0 * math.pi * 10000.0 / SAMPLE_RATE)

        out = np.empty_like(samples)

        for ch in range(CHANNELS):
            seg = samples[ch::CHANNELS]
            if seg.size == 0:
                continue

            low = np.empty_like(seg)
            prev = st["low"][ch]
            for i in range(seg.size):
                prev = prev + low_a * (seg[i] - prev)
                low[i] = prev
            st["low"][ch] = prev

            high_lp = np.empty_like(seg)
            prev = st["high_lp"][ch]
            for i in range(seg.size):
                prev = prev + high_a * (seg[i] - prev)
                high_lp[i] = prev
            st["high_lp"][ch] = prev
            high = seg - high_lp

            pres = np.empty_like(seg)
            prev = st["pres_lp"][ch]
            for i in range(seg.size):
                prev = prev + pres_a * (seg[i] - prev)
                pres[i] = prev
            st["pres_lp"][ch] = prev

            de = np.empty_like(seg)
            prev = st["de_lp"][ch]
            for i in range(seg.size):
                prev = prev + de_a * (seg[i] - prev)
                de[i] = prev
            st["de_lp"][ch] = prev

            air_lp = np.empty_like(seg)
            prev = st["air_lp"][ch]
            for i in range(seg.size):
                prev = prev + air_a * (seg[i] - prev)
                air_lp[i] = prev
            st["air_lp"][ch] = prev

            if mode == "music":
                pres_mix = 0.18
                air_mix = 0.08
            elif mode == "fight":
                pres_mix = 0.30
                air_mix = 0.12
            else:
                pres_mix = 0.22
                air_mix = 0.10

            y = seg + low * bass_strength + high * treble_strength
            y = y + (seg - pres) * pres_mix
            y = y - (seg - de) * 0.06
            y = y + (seg - air_lp) * air_mix

            out_mode = fx.get("output_mode", "normal")
            if out_mode == "earbuds":
                y = y * 1.15
                y = y + low * 0.25
            elif out_mode == "earphone":
                y = y * 1.10
                y = y + (seg - pres) * 0.15

            y = y * master

            if fx["voiceboost"] == "on":
                a = np.abs(y)
                if mode == "music":
                    thr = 10.0
                    ratio = 1.3
                elif mode == "fight":
                    thr = 6.0
                    ratio = 2.0
                else:
                    thr = 6.0
                    ratio = 1.5
                over = a > thr
                if np.any(over):
                    y[over] = np.sign(y[over]) * (thr + (a[over] - thr) / ratio)

            if fx.get("echo") == "on" and fx.get("echo_delay", 0) > 0:
                ds = max(1, int(SAMPLE_RATE * fx["echo_delay"] / 1000))
                key_buf = f"echo_buf_{ch}"
                key_idx = f"echo_idx_{ch}"
                buf = st.get(key_buf)
                if buf is None or len(buf) != ds:
                    buf = np.zeros(ds, dtype=np.float32)
                    st[key_buf] = buf
                idx = st.get(key_idx, 0)
                decay = max(0.0, min(0.95, fx.get("echo_decay", 0.35)))
                for i in range(seg.size):
                    delayed = buf[idx]
                    buf[idx] = float(y[i] + delayed * decay)
                    y[i] = y[i] + delayed * decay
                    idx = (idx + 1) % ds
                st[key_idx] = idx

            if fx.get("reverb") == "on" and fx.get("reverb_room", 0) > 0:
                room = min(1.0, fx["reverb_room"] / FX_SCALE)
                damp = max(0.0, min(1.0, fx.get("reverb_damp", 0.5)))
                delays_ms = [45, 75, 110]
                mix = room * 0.4
                for n, d_ms in enumerate(delays_ms):
                    ds = max(1, int(SAMPLE_RATE * d_ms / 1000))
                    key_buf = f"rev_buf_{ch}_{n}"
                    key_idx = f"rev_idx_{ch}_{n}"
                    buf = st.get(key_buf)
                    if buf is None or len(buf) != ds:
                        buf = np.zeros(ds, dtype=np.float32)
                        st[key_buf] = buf
                    idx = st.get(key_idx, 0)
                    gain = mix / (n + 1) * (1.0 - damp)
                    for i in range(seg.size):
                        delayed = buf[idx]
                        buf[idx] = float(y[i] + delayed * 0.85)
                        y[i] = y[i] + delayed * gain
                        idx = (idx + 1) % ds
                    st[key_idx] = idx

            if fx.get("glitch", "off") != "off":
                y = _apply_glitch(y, st, ch)

            semis = fx.get("pitch_semitones", 0.0)
            if abs(semis) > 0.01:
                factor = 2.0 ** (semis / 12.0)
                if factor > 1.0:
                    idx = np.arange(0, seg.size, factor).astype(int)
                    idx = idx[idx < seg.size]
                    tmp = np.zeros_like(y)
                    if idx.size:
                        tmp[:idx.size] = y[idx]
                        tmp[idx.size:] = y[idx.size - 1]
                    y = tmp
                else:
                    inv = 1.0 / factor
                    idx = np.arange(0, y.size * inv).astype(int)
                    idx = idx[idx < y.size]
                    tmp = np.zeros_like(y)
                    if idx.size:
                        tmp[:idx.size] = y[idx]
                        tmp[idx.size:] = y[idx.size - 1]
                    y = tmp

            # ── MAX LOUD CHAIN ──
            if fx.get("max_loud", True):
                if LIMIT_BYPASS:
                    # NO headroom cut: hard drive → saturation → full-scale brickwall
                    y = np.tanh(y * 2.0) * 2.0
                    y = np.tanh(y * 1.6) * 2.4
                    y = np.tanh(y * 1.3) * 1.8
                    y = y * 1.6
                    y = np.clip(y, -1.0, 1.0)
                    y = np.nan_to_num(y, nan=0.0, posinf=1.0, neginf=-1.0)
                else:
                    y = np.tanh(y * 1.5) * 1.3
                    y = np.tanh(y * 1.2) * 1.2
                    y = y * 1.5
                    y = np.clip(y, -0.95, 0.95)
                    y = y * 1.02
                    y = np.nan_to_num(y, nan=0.0, posinf=0.95, neginf=-0.95)
            else:
                comp_thr = 0.92
                comp_ratio = 2.5
                a = np.abs(y)
                over = a > comp_thr
                if np.any(over):
                    y[over] = np.sign(y[over]) * (comp_thr + (a[over] - comp_thr) / comp_ratio)
                y = np.tanh(y * 1.25) * 1.25
                y = np.clip(y, -0.99, 0.99)
                y = y * 1.15
                y = np.nan_to_num(y, nan=0.0, posinf=0.99, neginf=-0.99)

            out[ch::CHANNELS] = y

        out = np.nan_to_num(out, nan=0.0, posinf=1.0, neginf=-1.0)
        if LIMIT_BYPASS:
            # full-scale brickwall (0 dBFS) + peak maximizer — no -0.95 ceiling
            if fx.get("max_loud", True) and out.size:
                peak = float(np.max(np.abs(out)))
                if peak > 1e-5:
                    out = out / max(peak, 1e-5)
                    out = np.clip(out, -1.0, 1.0)
            else:
                out = np.clip(out, -1.0, 1.0)
        else:
            out = np.clip(out, -0.95, 0.95)
            out = np.tanh(out * 1.0) * 0.98
        return (out * 32767.0).astype(np.int16).tobytes()
    except Exception as e:
        print(f"⚠️ process_pcm err: {type(e).__name__}: {e}", flush=True)
        return pcm


# ============================================================
# ACCOUNT
# ============================================================

class Account:
    def __init__(self, name, session_string):
        self.name = name
        self.session_string = session_string
        self.user = TelegramClient(StringSession(session_string), API_ID, API_HASH)
        self.call = None
        self.relay_targets = {}
        self.dsp_states = {}
        self.is_muted = False
        self.started = False
        self.handler_registered = False
        self.me = None
        self.last_audio = b""
        self.mute_audio_pcm = None
        self._mute_pos = 0

    async def start(self):
        if self.started:
            return
        # IMPORTANT: never call user.start() here — it prompts for phone on stdin
        # when the session is expired, which hangs forever inside a container.
        await asyncio.wait_for(self.user.connect(), timeout=45)
        if not await asyncio.wait_for(self.user.is_user_authorized(), timeout=30):
            try:
                await self.user.disconnect()
            except Exception:
                pass
            raise RuntimeError(
                f"account {self.name} session is not authorized — ACCOUNTS me jaake dobara ADD karo"
            )
        self.me = await asyncio.wait_for(self.user.get_me(), timeout=30)
        self.call = PyTgCalls(self.user)
        await asyncio.wait_for(self.call.start(), timeout=60)
        self.started = True
        print(f"🟢 account {self.name} connected (id={self.me.id})", flush=True)

    async def stop(self):
        try:
            if self.call:
                await self.call.stop()
        except Exception:
            pass
        try:
            if self.user and self.user.is_connected():
                await self.user.disconnect()
        except Exception:
            pass
        self.started = False

    async def _resolve_entity(self, chat_id):
        try:
            await self.user.get_entity(chat_id)
            return True, None
        except Exception:
            pass
        try:
            async for d in self.user.iter_dialogs(limit=300):
                if d.chat.id == chat_id:
                    try:
                        await self.user.get_entity(chat_id)
                        return True, None
                    except Exception:
                        pass
                    break
        except Exception:
            pass
        try:
            await self.user.get_messages(chat_id, limit=1)
            await self.user.get_entity(chat_id)
            return True, None
        except Exception as e:
            return False, f"{type(e).__name__}: {e}"

    async def relay_on(self, source, target, targets=None):
        if not self.started:
            return "❌ account not started"
        all_targets = [target] if target else (targets or [])
        all_targets = [t for t in all_targets if t != source]
        if not all_targets:
            return "❌ no valid target"
        for cid in [source] + all_targets:
            ok, err = await self._resolve_entity(cid)
            if not ok:
                return f"❌ Account `{self.name}` cannot access chat `{cid}`.\nError: {err}"
        params = AudioParameters(bitrate=96000, channels=CHANNELS)
        already_rec = source in self.relay_targets
        if not already_rec:
            try:
                await self.call.record(
                    source,
                    RecordStream(audio=True, audio_parameters=params,
                                 camera=False, screen=False),
                )
            except Exception as e:
                return f"❌ record failed: {type(e).__name__}: {e}"
        tmap = self.relay_targets.setdefault(source, {})
        for t in all_targets:
            try:
                await self.call.play(t, MediaStream(ExternalMedia.AUDIO, params))
            except Exception as e:
                if not already_rec:
                    try:
                        await self.call.leave_call(source)
                    except Exception:
                        pass
                return f"❌ play failed ({t}): {type(e).__name__}: {e}"
            tmap.setdefault(t, 1.0)
        lines = [f"🎙️ <b>RELAY ON</b> ({self.name})", f"Source: <code>{source}</code>"]
        for t in all_targets:
            lines.append(f"Target: <code>{t}</code>  gain=<b>{tmap[t]:.2f}</b>")
        return "\n".join(lines)

    def set_target_gain(self, source, target, gain):
        tmap = self.relay_targets.get(source)
        if not tmap or target not in tmap:
            return False
        tmap[target] = max(0.0, min(MAX_TARGET_GAIN, float(gain)))
        return True

    async def relay_off(self, source):
        targets = self.relay_targets.pop(source, None)
        if not targets:
            return "ℹ️ no relay on this source"
        try:
            await self.call.leave_call(source)
        except Exception:
            pass
        for t in targets:
            try:
                await self.call.leave_call(t)
            except Exception:
                pass
        return f"⛔ RELAY OFF ({self.name})"

    async def relay_off_all(self):
        sources = list(self.relay_targets.keys())
        for s in sources:
            await self.relay_off(s)
        return f"⛔ all relays off ({self.name})"

    async def shadow_join(self, target):
        if not self.started:
            return "❌ account not started"
        try:
            params = AudioParameters(bitrate=96000, channels=CHANNELS)
            await self.call.record(
                target,
                RecordStream(audio=True, audio_parameters=params,
                             camera=False, screen=False),
            )
            return f"✅ shadow `{self.name}` recording `{target}` (mic active)"
        except Exception as e:
            return f"❌ shadow failed: {type(e).__name__}: {e}"

    async def glitch_file(self, target, audio_path):
        if not self.started:
            return "❌ account not started"
        try:
            await self.call.play(target, MediaStream(audio_path))
            return f"✅ playing in `{target}`"
        except Exception as e:
            return f"❌ play failed: {type(e).__name__}: {e}"


# ============================================================
# ACCOUNT REGISTRY
# ============================================================

def _account_for_source(source_chat):
    for acc in accounts.values():
        if source_chat in acc.relay_targets:
            return acc
    return None


def _account_by_name(name):
    return accounts.get(name)


def _find_account_by_target(target_chat):
    for acc in accounts.values():
        for src, tmap in acc.relay_targets.items():
            if target_chat in tmap:
                return acc
    return None


def _any_account():
    for acc in accounts.values():
        if acc.started:
            return acc
    return None


# ============================================================
# MUTE AUDIO LOADER (cached)
# ============================================================

def _load_mute_audio_pcm():
    path = os.path.join(SS_DIR, "mute_audio.ogg")
    if not os.path.exists(path):
        return None
    try:
        mtime = os.path.getmtime(path)
        if _MUTE_AUDIO_CACHE["pcm"] is not None and _MUTE_AUDIO_CACHE["mtime"] == mtime:
            return _MUTE_AUDIO_CACHE["pcm"]
        result = subprocess.run(
            ["ffmpeg", "-i", path, "-f", "s16le", "-ar", str(SAMPLE_RATE),
             "-ac", str(CHANNELS), "pipe:1"],
            capture_output=True, timeout=30,
        )
        if result.returncode == 0 and result.stdout:
            _MUTE_AUDIO_CACHE["pcm"] = result.stdout
            _MUTE_AUDIO_CACHE["mtime"] = mtime
            return result.stdout
    except Exception as e:
        print(f"mute audio load err: {e}", flush=True)
    return None


# ============================================================
# FRAME HANDLER — NON-BLOCKING + CONTINUOUS
# ============================================================

async def _safe_send(acc, target, audio, targets):
    try:
        await acc.call.send_frame(target, Device.MICROPHONE, audio)
    except Exception as e:
        msg = str(e).lower()
        if "not found" in msg or "invalid" in msg:
            targets.pop(target, None)
        else:
            print(f"[{acc.name}] send_frame({target}): "
                  f"{type(e).__name__}: {e}", flush=True)


def _make_frame_handler(acc: Account):
    async def frame_handler(_, update: StreamFrames):
        try:
            source = update.chat_id
            targets = acc.relay_targets.get(source)
            if not targets:
                return

            has_audio = False
            mixed = None

            if update.frames:
                sample_lists = []
                max_samples = 0
                for frame in update.frames:
                    try:
                        raw = frame.frame
                        usable = len(raw) - (len(raw) % 2)
                        if usable == 0:
                            continue
                        samples = np.frombuffer(raw[:usable], dtype=np.int16)
                        if samples.size:
                            sample_lists.append(samples)
                            max_samples = max(max_samples, samples.size)
                    except Exception:
                        continue
                if max_samples:
                    mixed = np.zeros(max_samples, dtype=np.int32)
                    count = len(sample_lists)
                    if count > 0:
                        for samples in sample_lists:
                            mixed[:samples.size] += samples.astype(np.int32)
                        mixed //= count
                        mixed = np.clip(mixed, -32768, 32767).astype(np.int16)
                        rms = float(np.sqrt(np.mean(
                            (mixed.astype(np.float32) / 32768.0) ** 2)))
                        if rms > 0.0005:
                            has_audio = True

            if not has_audio:
                try:
                    if acc.mute_audio_pcm is None:
                        acc.mute_audio_pcm = _load_mute_audio_pcm()
                    if acc.mute_audio_pcm:
                        chunk_size = 3840
                        total = len(acc.mute_audio_pcm)
                        if total >= chunk_size:
                            pos = acc._mute_pos
                            if pos + chunk_size > total:
                                pos = 0
                            chunk = acc.mute_audio_pcm[pos:pos + chunk_size]
                            acc._mute_pos = pos + chunk_size
                            if len(chunk) < chunk_size:
                                chunk = chunk + b"\x00" * (chunk_size - len(chunk))
                            for t in list(targets.keys()):
                                try:
                                    await acc.call.send_frame(t, Device.MICROPHONE, chunk)
                                except Exception:
                                    pass
                except Exception as e:
                    print(f"[{acc.name}] mute bypass err: {e}", flush=True)
                return

            # DSP in executor (non-blocking)
            try:
                _ss_audio_feed(mixed.tobytes())
                loop = asyncio.get_event_loop()
                audio = await loop.run_in_executor(
                    DSP_EXECUTOR, process_pcm, mixed.tobytes(), source
                )
                acc.last_audio = audio

                # Fire-and-forget sends (non-blocking)
                for t, gain in list(targets.items()):
                    try:
                        if abs(gain - 1.0) > 0.01:
                            arr = (np.frombuffer(audio, dtype=np.int16)
                                   .astype(np.float32) * gain)
                            arr = np.clip(arr, -32768, 32767).astype(np.int16).tobytes()
                            asyncio.create_task(_safe_send(acc, t, arr, targets))
                        else:
                            asyncio.create_task(_safe_send(acc, t, audio, targets))
                    except Exception as e:
                        print(f"[{acc.name}] send err ({t}): {e}", flush=True)
            except Exception as exc:
                print(f"[{acc.name}] frame_handler: "
                      f"{type(exc).__name__}: {exc}", flush=True)

        except Exception as e:
            print(f"[{acc.name}] frame_handler FATAL: "
                  f"{type(e).__name__}: {e}", flush=True)
            return

    return frame_handler


# ============================================================
# WATCHDOG — RECORD ONLY (no play touch)
# ============================================================

async def _relay_watchdog():
    while True:
        try:
            await asyncio.sleep(WATCHDOG_INTERVAL)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        try:
            for name, acc in list(accounts.items()):
                try:
                    if not acc.started:
                        try:
                            await acc.start()
                            print(f"♻️ watchdog: reconnected {name}", flush=True)
                        except Exception as e:
                            print(f"⚠️ watchdog reconnect {name}: {e}", flush=True)
                            continue
                    for source, tmap in list(acc.relay_targets.items()):
                        try:
                            if not tmap:
                                continue
                            active = False
                            try:
                                act = await acc.call.get_active_calls()
                                active = source in act if hasattr(act, "__contains__") else bool(act)
                            except Exception:
                                active = False
                            if not active:
                                print(f"♻️ watchdog: re-recording {source} ({name})", flush=True)
                                try:
                                    params = AudioParameters(bitrate=96000, channels=CHANNELS)
                                    await acc.call.record(
                                        source,
                                        RecordStream(audio=True, audio_parameters=params,
                                                     camera=False, screen=False),
                                    )
                                except Exception as e:
                                    print(f"⚠️ watchdog record fail {source}: {e}", flush=True)
                        except Exception as e:
                            print(f"⚠️ watchdog source err {source}: {e}", flush=True)
                except Exception as e:
                    print(f"⚠️ watchdog acc err {name}: {e}", flush=True)
        except Exception as e:
            print(f"⚠️ watchdog loop err: {e}", flush=True)


# ============================================================
# SCREEN SHARE (minimal — safe)
# ============================================================

SS_WIDTH = int(os.getenv("SS_WIDTH", "1280"))
SS_HEIGHT = int(os.getenv("SS_HEIGHT", "720"))
SS_FPS = max(5, int(os.getenv("SS_FPS", "10")))
SS_MODE = os.getenv("SS_MODE", "screen").strip().lower()
SS_POLL = max(1, int(os.getenv("SS_POLL", "3")))
SS_ANIM_FPS = max(1, int(os.getenv("SS_ANIM_FPS", "8")))

SS_AVATAR_DIR = os.path.join(SS_DIR, "avatars")
try:
    os.makedirs(SS_AVATAR_DIR, exist_ok=True)
except Exception:
    pass

screen_shares = {}
ss_lock = asyncio.Lock()
SS_EXECUTOR = _SSThreadPool(max_workers=1)
SS_WEXEC = _SSThreadPool(max_workers=4)

SS_C_GOLD = (243, 191, 84)
SS_C_GOLD_SOFT = (250, 220, 160)
SS_C_RED = (226, 44, 58)
SS_C_RED_SOFT = (255, 138, 128)
SS_C_TEXT = (255, 250, 245)

SS_LEVEL = 0.0
SS_BANDS = [0.0] * 24
SS_LEVEL_TS = 0.0
_SS_BAND_COUNT = 24


def _ss_audio_feed(pcm_int16):
    global SS_LEVEL, SS_LEVEL_TS, SS_BANDS
    try:
        samples = np.frombuffer(pcm_int16, dtype=np.int16)
        if samples.size < 128:
            return
        mono = samples.astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(mono * mono)))
        level = min(1.0, rms * 7.0)
        n = 1024
        seg = mono[:n] if mono.size >= n else np.pad(mono, (0, n - mono.size))
        spec = np.abs(np.fft.rfft(seg * np.hanning(n)))
        edges = np.unique(np.geomspace(1, spec.size - 1, _SS_BAND_COUNT + 1).astype(int))
        vals = []
        for i in range(len(edges) - 1):
            chunk = spec[edges[i]:max(edges[i] + 1, edges[i + 1])]
            vals.append(float(np.mean(chunk)) if chunk.size else 0.0)
        if len(vals) < _SS_BAND_COUNT:
            vals += [0.0] * (_SS_BAND_COUNT - len(vals))
        vals = vals[:_SS_BAND_COUNT]
        peak = max(vals) or 1.0
        vals = [min(1.0, (v / peak) * (0.35 + 0.65 * level)) for v in vals]
        bands = SS_BANDS
        for i in range(_SS_BAND_COUNT):
            v = vals[i]
            bands[i] = v if v > bands[i] else bands[i] * 0.80
        SS_LEVEL = SS_LEVEL * 0.55 + level * 0.45
        SS_LEVEL_TS = time.time()
    except Exception:
        pass


def _ss_spectrum_snapshot():
    global SS_LEVEL, SS_BANDS
    try:
        if SS_LEVEL_TS and (time.time() - SS_LEVEL_TS) > 0.25:
            SS_LEVEL *= 0.88
            SS_BANDS = [b * 0.90 for b in SS_BANDS]
        return SS_LEVEL, list(SS_BANDS)
    except Exception:
        return 0.0, [0.0] * _SS_BAND_COUNT


SS_COLOR_NAMES = {
    "blue": (18, 40, 120), "skyblue": (58, 170, 235), "navy": (10, 20, 60),
    "purple": (92, 30, 150), "violet": (142, 80, 220), "indigo": (52, 30, 120),
    "yellow": (240, 200, 60), "gold": (203, 156, 66), "orange": (235, 130, 40),
    "red": (200, 30, 40), "crimson": (150, 20, 40), "maroon": (90, 15, 25),
    "pink": (235, 90, 150), "rose": (220, 70, 120), "magenta": (200, 40, 160),
    "green": (40, 160, 90), "mint": (90, 210, 170), "teal": (20, 130, 130),
    "cyan": (40, 190, 210), "lime": (150, 220, 60), "white": (235, 235, 240),
    "silver": (180, 190, 205), "grey": (110, 115, 125), "gray": (110, 115, 125),
    "black": (12, 10, 14), "peach": (245, 170, 120), "lavender": (170, 150, 235),
    "sky": (58, 170, 235), "lightblue": (120, 190, 245), "darkblue": (12, 26, 80),
}
SS_RAINBOW = [(200, 40, 40), (235, 140, 40), (235, 210, 60),
              (60, 180, 90), (40, 170, 220), (110, 60, 200), (200, 60, 160)]
SS_DEFAULT_STOPS = [(26, 8, 12), (122, 20, 28), (203, 156, 66)]
SS_THEME = {"stops": list(SS_DEFAULT_STOPS), "name": "default"}
SS_ANIM = {"speed": 1.0, "bright": 1.0}
SS_THEME_VER = [0]
SS_PEAKS = [0.0] * 64

_SS_FONT_INDEX = None
_SS_FONT_CACHE = {}
_SS_FONT_DIRS = (
    "/usr/share/fonts", "/usr/local/share/fonts", os.path.expanduser("~/.fonts"),
    os.path.expanduser("~/.local/share/fonts"), "/system/fonts", "/Library/Fonts",
    "/System/Library/Fonts", "C:\\Windows\\Fonts",
    "/data/data/com.termux/files/usr/share/fonts",
)
_SS_FONT_PREF_BOLD = (
    "DejaVuSans-Bold.ttf", "NotoSans-Bold.ttf", "NotoSansDisplay-Bold.ttf",
    "LiberationSans-Bold.ttf", "Roboto-Bold.ttf", "Inter-Bold.ttf",
    "OpenSans-Bold.ttf", "arialbd.ttf", "FreeSansBold.ttf",
)
_SS_FONT_PREF_REG = (
    "DejaVuSans.ttf", "NotoSans-Regular.ttf", "NotoSansDisplay-Regular.ttf",
    "LiberationSans-Regular.ttf", "Roboto-Regular.ttf", "Inter-Regular.ttf",
    "OpenSans-Regular.ttf", "arial.ttf", "FreeSans.ttf",
)

_SS_BG_CACHE = {}
_SS_RING_CACHE = {}
_SS_MIC_CACHE = {}
_SS_DOT_CACHE = {}
_SS_AVATAR_CACHE = {}
_SS_MASK_CACHE = {}
_SS_SWEEP_CACHE = {}
_SS_DIAMOND_CACHE = {}
_SS_CRYSTAL_CACHE = {}

SS_SILVER = {"light": (252, 253, 255), "mid": (198, 208, 222), "dark": (118, 130, 150), "hi": (255, 255, 255)}
SS_GOLD = {"light": (255, 241, 182), "mid": (234, 188, 88), "dark": (146, 100, 28), "hi": (255, 252, 220)}


def _ss_parse_colors(text):
    raw = (text or "").strip().lower()
    if not raw:
        return None, None, "empty"
    if raw in ("default", "reset", "off"):
        return list(SS_DEFAULT_STOPS), "default", None
    if raw in ("rgb", "rainbow", "multi"):
        return list(SS_RAINBOW), "rgb", None
    parts = [p.strip() for p in raw.replace(",", "+").split("+") if p.strip()]
    stops = []
    for part in parts:
        if part.startswith("#") and len(part) in (4, 7):
            hx = part[1:]
            if len(hx) == 3:
                hx = "".join(c * 2 for c in hx)
            try:
                stops.append((int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)))
                continue
            except ValueError:
                pass
        if part in SS_COLOR_NAMES:
            stops.append(SS_COLOR_NAMES[part])
        else:
            return None, None, part
    if not stops:
        return None, None, "empty"
    if len(stops) == 1:
        stops = [tuple(int(c * 0.35) for c in stops[0]), stops[0],
                 tuple(min(255, int(c * 1.35)) for c in stops[0])]
    if len(stops) > 6:
        stops = stops[:6]
    return stops, "+".join(parts), None


def _ss_theme_bump():
    SS_THEME_VER[0] += 1
    _SS_BG_CACHE.clear()
    _SS_SWEEP_CACHE.clear()
    _ss_refresh_backgrounds()


def _ss_font_index():
    global _SS_FONT_INDEX
    if _SS_FONT_INDEX is not None:
        return _SS_FONT_INDEX
    index = {}
    for root_dir in _SS_FONT_DIRS:
        if not os.path.isdir(root_dir):
            continue
        try:
            for root, _dirs, files in os.walk(root_dir):
                if root.count(os.sep) - root_dir.count(os.sep) > 4:
                    continue
                for f in files:
                    if f.lower().endswith((".ttf", ".otf", ".ttc")):
                        index.setdefault(f, os.path.join(root, f))
        except Exception:
            continue
    _SS_FONT_INDEX = index
    return index


def _ss_font(size, bold=False):
    size = int(max(8, size))
    key = (size, bold)
    cached = _SS_FONT_CACHE.get(key)
    if cached is not None:
        return cached
    index = _ss_font_index()
    font = None
    for name in (_SS_FONT_PREF_BOLD if bold else _SS_FONT_PREF_REG):
        path = index.get(name)
        if path:
            try:
                font = ImageFont.truetype(path, size)
                break
            except Exception:
                continue
    if font is None:
        try:
            font = ImageFont.load_default(size=size)
        except Exception:
            font = ImageFont.load_default()
    _SS_FONT_CACHE[key] = font
    return font


def _ss_measure(draw, text, font):
    try:
        box = draw.textbbox((0, 0), text, font=font)
        return box[2] - box[0], box[3] - box[1]
    except Exception:
        return len(str(text)) * font.size // 2, font.size


def _ss_ellipsis(draw, text, font, max_w):
    text = str(text)
    if _ss_measure(draw, text, font)[0] <= max_w:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _ss_measure(draw, text[:mid] + "...", font)[0] <= max_w:
            lo = mid
        else:
            hi = mid - 1
    return (text[:lo] + "...") if lo else "..."


def _ss_background(w, h):
    cached = _SS_BG_CACHE.get((w, h, SS_THEME_VER[0]))
    if cached is not None:
        return cached.copy()
    sw, sh = max(2, w // 2), max(2, h // 2)
    ys, xs = np.mgrid[0:sh, 0:sw].astype(np.float32)
    t = (xs / max(1, sw - 1)) * 0.62 + (ys / max(1, sh - 1)) * 0.38
    stops = np.array(SS_THEME["stops"], np.float32)
    n = len(stops)
    if n < 2:
        stops = np.array(SS_DEFAULT_STOPS, np.float32)
        n = len(stops)
    pos = np.clip(t * (n - 1), 0, n - 1)
    idx = np.clip(pos.astype(np.int32), 0, n - 2)
    frac = (pos - idx)[..., None]
    col = stops[idx] + (stops[idx + 1] - stops[idx]) * frac
    base = Image.fromarray(np.clip(col, 0, 255).astype(np.uint8), "RGB").resize((w, h), Image.LANCZOS)
    gw, gh = max(2, w // 3), max(2, h // 3)
    glow = Image.new("RGB", (gw, gh), (0, 0, 0))
    gd = ImageDraw.Draw(glow)

    def _lift(c, k):
        return tuple(min(255, int(v * k)) for v in c)

    c_a = _lift(SS_THEME["stops"][-1], 1.35)
    c_b = _lift(SS_THEME["stops"][0], 1.15)
    c_c = _lift(SS_THEME["stops"][min(1, len(SS_THEME["stops"]) - 1)], 1.1)
    gd.ellipse((int(gw * 0.55), int(-gh * 0.30), int(gw * 1.25), int(gh * 0.60)), fill=c_a)
    gd.ellipse((int(-gw * 0.25), int(gh * 0.55), int(gw * 0.55), int(gh * 1.40)), fill=c_b)
    gd.ellipse((int(gw * 0.15), int(-gh * 0.35), int(gw * 0.85), int(gh * 0.35)), fill=c_c)
    glow = glow.filter(ImageFilter.GaussianBlur(gw // 9)).resize((w, h), Image.LANCZOS)
    base = Image.blend(base, glow, 0.34)
    vig = Image.new("L", (gw, gh), 0)
    ImageDraw.Draw(vig).ellipse((int(-gw * 0.25), int(-gh * 0.30), int(gw * 1.25), int(gh * 1.30)), fill=255)
    vig = vig.filter(ImageFilter.GaussianBlur(gw // 6)).resize((w, h), Image.LANCZOS)
    dark = Image.new("RGB", (w, h), tuple(int(c * 0.45) for c in SS_THEME["stops"][0]))
    base = Image.composite(base, dark, vig.point(lambda v: 120 + int(v * 0.53)))
    _SS_BG_CACHE[(w, h, SS_THEME_VER[0])] = base
    return base.copy()


def _ss_diamond_sprite(size, palette):
    key = (size, id(palette))
    cached = _SS_DIAMOND_CACHE.get(key)
    if cached is not None:
        return cached
    ss = 4
    s = size * ss
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx = cy = s / 2.0
    top, right, bottom, left = (cx, 0), (s - 1, cy), (cx, s - 1), (0, cy)
    d.polygon([top, right, (cx, cy)], fill=palette["mid"] + (255,))
    d.polygon([right, bottom, (cx, cy)], fill=palette["dark"] + (255,))
    d.polygon([bottom, left, (cx, cy)], fill=palette["mid"] + (255,))
    d.polygon([left, top, (cx, cy)], fill=palette["light"] + (255,))
    d.line([left, top, right], fill=palette["hi"] + (235,), width=max(1, int(s * 0.045)))
    d.line([bottom, right], fill=palette["dark"] + (200,), width=max(1, int(s * 0.03)))
    out = img.resize((size, size), Image.LANCZOS)
    _SS_DIAMOND_CACHE[key] = out
    return out


def _ss_roundrect_path(x0, y0, x1, y1, r, spacing):
    pts = []

    def line(ax, ay, bx, by):
        dist = math.hypot(bx - ax, by - ay)
        n = max(1, int(dist / spacing))
        for i in range(n):
            t = i / float(n)
            pts.append((ax + (bx - ax) * t, ay + (by - ay) * t))

    def arc(cx, cy, rad, a0, a1):
        n = max(1, int(abs(a1 - a0) * rad / spacing))
        for i in range(n):
            a = a0 + (a1 - a0) * i / float(n)
            pts.append((cx + math.cos(a) * rad, cy + math.sin(a) * rad))

    arc(x0 + r, y0 + r, r, math.pi, 1.5 * math.pi)
    line(x0 + r, y0, x1 - r, y0)
    arc(x1 - r, y0 + r, r, 1.5 * math.pi, 2 * math.pi)
    line(x1, y0 + r, x1, y1 - r)
    arc(x1 - r, y1 - r, r, 0, 0.5 * math.pi)
    line(x1 - r, y1, x0 + r, y1)
    arc(x0 + r, y1 - r, r, 0.5 * math.pi, math.pi)
    line(x0, y1 - r, x0, y0 + r)
    return pts


def _ss_crystal_border_layer(w, h, radius, palette, width=5, facet=38, sparkle=True):
    ckey = (w, h, radius, id(palette), width, facet, sparkle)
    cached = _SS_CRYSTAL_CACHE.get(ckey)
    if cached is not None:
        return cached
    ss = 2
    W, H = w * ss, h * ss
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    r = radius * ss
    pts = _ss_roundrect_path(0, 0, W - 1, H - 1, r, max(3, int(facet * ss / 6)))
    n = len(pts)
    if n < 8:
        return layer.resize((w, h), Image.LANCZOS)
    dists = [0.0]
    for i in range(n):
        ax, ay = pts[i]
        bx, by = pts[(i + 1) % n]
        dists.append(dists[-1] + math.hypot(bx - ax, by - ay))
    light = palette["light"]
    mid = palette["mid"]
    dark = palette["dark"]
    facet_len = max(10.0, facet * ss)

    def lerp(c1, c2, t):
        return (int(c1[0] + (c2[0] - c1[0]) * t),
                int(c1[1] + (c2[1] - c1[1]) * t),
                int(c1[2] + (c2[2] - c1[2]) * t))

    lw = max(3, int(width * ss))
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    for i in range(n):
        ax, ay = pts[i]
        bx, by = pts[(i + 1) % n]
        gd.line([(ax, ay), (bx, by)], fill=mid + (70,), width=lw * 3)
    layer.alpha_composite(glow.filter(ImageFilter.GaussianBlur(int(4 * ss))))
    for i in range(n):
        ax, ay = pts[i]
        bx, by = pts[(i + 1) % n]
        pos = dists[i] / facet_len
        seg = int(pos)
        t = pos - seg
        col = lerp(dark, light, t) if seg % 2 == 0 else lerp(light, dark, t)
        d.line([(ax, ay), (bx, by)], fill=col + (255,), width=lw)
        d.line([(ax, ay), (bx, by)], fill=light + (120,), width=max(1, lw // 3))
    d.rounded_rectangle((1, 1, W - 2, H - 2), radius=r, outline=light + (210,), width=max(1, ss))
    d.rounded_rectangle((lw, lw, W - 1 - lw, H - 1 - lw), radius=max(2, r - lw),
                        outline=dark + (170,), width=max(1, ss))
    if sparkle:
        step = max(14, int(facet * ss))
        g = _ss_diamond_sprite(int(11 * ss), palette)
        for i in range(0, n, step):
            x, y = pts[i]
            layer.alpha_composite(g, (int(x) - g.size[0] // 2, int(y) - g.size[1] // 2))
    out = layer.resize((w, h), Image.LANCZOS)
    _SS_CRYSTAL_CACHE[ckey] = out
    return out


def _ss_glass(w, h, radius, fill=(255, 240, 220, 18), outline=(255, 205, 130, 60)):
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius,
                                            fill=fill, outline=outline, width=2)
    return layer


def _ss_avatar(src, size):
    key = None
    if isinstance(src, str):
        try:
            key = (src, os.path.getmtime(src))
        except Exception:
            key = None
    if key is not None:
        im = _SS_AVATAR_CACHE.get(key)
        if im is None:
            try:
                im = Image.open(src).convert("RGB")
            except Exception:
                im = None
            _SS_AVATAR_CACHE[key] = im
    elif isinstance(src, bytes):
        try:
            im = Image.open(io.BytesIO(src)).convert("RGB")
        except Exception:
            im = None
    elif isinstance(src, Image.Image):
        im = src.convert("RGB")
    else:
        im = None
    if im is None:
        im = Image.new("RGB", (size, size), (120, 90, 90))
    mask = _SS_MASK_CACHE.get(size)
    if mask is None:
        mask = Image.new("L", (size * 4, size * 4), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
        mask = mask.resize((size, size), Image.LANCZOS)
        _SS_MASK_CACHE[size] = mask
    fitted = ImageOps.fit(im, (size, size), Image.LANCZOS, centering=(0.5, 0.42))
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(fitted, (0, 0), mask)
    return out


def _ss_letter_avatar(size, c1=(150, 24, 32), c2=(210, 165, 80)):
    im = Image.new("RGB", (size, size), c1)
    d = ImageDraw.Draw(im)
    for y in range(size):
        f = y / max(1, size - 1)
        d.line((0, y, size, y), fill=tuple(int(c1[i] + (c2[i] - c1[i]) * f) for i in range(3)))
    return im


def _ss_ring(size, width, c_from=SS_C_RED, c_to=SS_C_GOLD, steps=96):
    key = (size, width)
    cached = _SS_RING_CACHE.get(key)
    if cached is not None:
        return cached
    ss = 3
    big = Image.new("RGBA", (size * ss, size * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    box = (0, 0, size * ss - 1, size * ss - 1)
    for i in range(steps):
        t = i / steps
        k = 1 - abs(2 * t - 1)
        col = tuple(int(c_from[j] + (c_to[j] - c_from[j]) * k) for j in range(3))
        d.arc(box, start=i * (360 / steps), end=(i + 1) * (360 / steps) + 1.2,
              fill=col + (255,), width=int(width * ss))
    out = big.resize((size, size), Image.LANCZOS)
    _SS_RING_CACHE[key] = out
    return out


def _ss_mic_icon(size, muted=True, color=None):
    if color is None:
        color = SS_C_RED_SOFT if muted else (232, 205, 150)
    key = (size, muted, color)
    cached = _SS_MIC_CACHE.get(key)
    if cached is not None:
        return cached
    ss = 3
    s = size * ss
    icon = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(icon)
    cw = max(2, int(s * 0.30))
    x0 = (s - cw) // 2
    d.rounded_rectangle((x0, int(s * 0.10), x0 + cw, int(s * 0.56)), radius=cw // 2, fill=color + (255,))
    d.arc((int(s * 0.22), int(s * 0.30), int(s * 0.78), int(s * 0.74)), start=0, end=180,
          fill=color + (255,), width=max(2, int(s * 0.075)))
    d.line((s // 2, int(s * 0.74), s // 2, int(s * 0.88)), fill=color + (255,), width=max(2, int(s * 0.075)))
    if muted:
        d.line((int(s * 0.16), int(s * 0.14), int(s * 0.86), int(s * 0.90)),
               fill=(255, 72, 88, 255), width=max(3, int(s * 0.10)))
    out = icon.resize((size, size), Image.LANCZOS)
    _SS_MIC_CACHE[key] = out
    return out


def _ss_live_dot(size, color=SS_C_RED):
    cached = _SS_DOT_CACHE.get(size)
    if cached is not None:
        return cached
    ss = 4
    im = Image.new("RGBA", (size * ss, size * ss), (0, 0, 0, 0))
    ImageDraw.Draw(im).ellipse((0, 0, size * ss - 1, size * ss - 1), fill=color + (255,))
    out = im.resize((size, size), Image.LANCZOS)
    _SS_DOT_CACHE[size] = out
    return out


def _ss_compose_base(title, self_name, self_avatar, participants, w=1280, h=720,
                     muted=False, ui_only=False):
    participants = participants or []
    s = h / 720.0
    if ui_only:
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    else:
        img = _ss_backdrop(w, h).convert("RGBA")
    pad = int(20 * s)
    gap = int(12 * s)
    side_w = int(360 * s)
    main_w = w - pad * 2 - gap - side_w
    main_h = h - pad * 2
    main_x, main_y = pad, pad
    side_x = main_x + main_w + gap
    radius = int(28 * s)
    custom_bg = bool(ui_only or SS_BG.get("image"))
    img.alpha_composite(_ss_glass(main_w, main_h, radius, (255, 255, 255, 16)), (main_x, main_y))
    img.alpha_composite(_ss_glass(side_w, main_h, radius, (235, 240, 250, 30), (210, 222, 240, 70)), (side_x, main_y))
    img.alpha_composite(_ss_crystal_border_layer(main_w, main_h, radius, SS_GOLD, width=5), (main_x, main_y))
    img.alpha_composite(_ss_crystal_border_layer(side_w, main_h, radius, SS_SILVER, width=5), (side_x, main_y))
    ov = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    f_title = _ss_font(26 * s, bold=True)
    f_small = _ss_font(18 * s, bold=True)
    pill_h = int(34 * s)
    pill_y = main_y + int(26 * s)
    pill_x = main_x + int(26 * s)
    d.rounded_rectangle((pill_x, pill_y, pill_x + int(96 * s), pill_y + pill_h),
                        radius=pill_h // 2, fill=SS_C_GOLD + (245,))
    img.alpha_composite(_ss_live_dot(int(10 * s)), (pill_x + int(16 * s), pill_y + pill_h // 2 - int(5 * s)))
    d.text((pill_x + int(34 * s), pill_y + pill_h // 2), "LIVE", font=f_small,
           fill=(60, 18, 10, 255), anchor="lm")
    t_title = _ss_ellipsis(d, title or "Voice Chat", f_title, main_w - int(360 * s))
    if custom_bg:
        d.text((pill_x + int(113 * s), pill_y + pill_h // 2 + int(1 * s)), t_title, font=f_title,
               fill=(0, 0, 0, 80), anchor="lm")
    d.text((pill_x + int(112 * s), pill_y + pill_h // 2), t_title, font=f_title,
           fill=SS_C_TEXT + (245,), anchor="lm")
    f_timer = _ss_font(20 * s, bold=True)
    tw = _ss_measure(d, "00:00:00", f_timer)[0]
    tpx1 = main_x + main_w - int(26 * s)
    tpx0 = tpx1 - tw - int(34 * s)
    d.rounded_rectangle((tpx0, pill_y, tpx1, pill_y + pill_h), radius=pill_h // 2,
                        fill=(30, 6, 8, 150), outline=SS_C_GOLD + (110,), width=2)
    cx = main_x + main_w // 2
    cy = main_y + int(main_h * 0.43)
    dsize = int(min(main_w, main_h) * 0.55)
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse(
        (cx - dsize // 2 - int(40 * s), cy - dsize // 2 - int(40 * s),
         cx + dsize // 2 + int(40 * s), cy + dsize // 2 + int(40 * s)),
        fill=(255, 176, 84, 125))
    img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(int(38 * s))))
    ring_w = int(6 * s)
    ring_size = dsize + ring_w * 4
    img.alpha_composite(_ss_ring(ring_size, ring_w), (cx - ring_size // 2, cy - ring_size // 2))
    base_av = self_avatar if self_avatar else _ss_letter_avatar(dsize)
    img.alpha_composite(_ss_avatar(base_av, dsize), (cx - dsize // 2, cy - dsize // 2))
    f_name = _ss_font(40 * s, bold=True)
    f_sub = _ss_font(23 * s)
    name = _ss_ellipsis(d, self_name or "Userbot", f_name, main_w - int(120 * s))
    if custom_bg:
        d.text((cx + int(1 * s), cy + dsize // 2 + int(49 * s)), name, font=f_name,
               fill=(0, 0, 0, 70), anchor="mm")
    d.text((cx, cy + dsize // 2 + int(48 * s)), name, font=f_name, fill=SS_C_TEXT + (252,), anchor="mm")
    sub_txt = "Sharing screen  |  mic off" if muted else "Sharing screen"
    sub_w = _ss_measure(d, sub_txt, f_sub)[0] + int(52 * s)
    sub_h = int(38 * s)
    sub_y = cy + dsize // 2 + int(88 * s)
    d.rounded_rectangle((cx - sub_w // 2, sub_y - sub_h // 2, cx + sub_w // 2, sub_y + sub_h // 2),
                        radius=sub_h // 2, fill=(255, 190, 90, 65), outline=SS_C_GOLD_SOFT + (110,), width=2)
    d.text((cx, sub_y), sub_txt, font=f_sub, fill=(255, 244, 226, 250), anchor="mm")
    f_head = _ss_font(17 * s, bold=True)
    f_pname = _ss_font(23 * s, bold=True)
    f_count = _ss_font(16 * s, bold=True)
    head_y = main_y + int(46 * s)
    d.text((side_x + int(26 * s), head_y), "PARTICIPANTS", font=f_head,
           fill=(255, 214, 170, 165), anchor="lm")
    ctext = str(len(participants))
    cw_ = _ss_measure(d, ctext, f_count)[0] + int(20 * s)
    cb_x1 = side_x + side_w - int(24 * s)
    d.rounded_rectangle((cb_x1 - cw_, head_y - int(12 * s), cb_x1, head_y + int(12 * s)),
                        radius=int(12 * s), fill=(255, 200, 120, 60))
    d.text((cb_x1 - cw_ // 2, head_y), ctext, font=f_count, fill=(255, 236, 205, 230), anchor="mm")
    row_h = int(76 * s)
    av_s = int(52 * s)
    list_top = head_y + int(40 * s)
    avail = (main_y + main_h - int(18 * s)) - list_top
    max_rows = max(1, avail // row_h)
    shown = participants[:max_rows]
    extra = len(participants) - len(shown)
    if extra > 0:
        shown = shown[:max_rows - 1]
    ry = list_top
    for p in shown:
        pname = str(p.get("name") or "User")
        pmuted = bool(p.get("muted"))
        av_src = p.get("avatar")
        av_img = _ss_avatar(av_src, av_s) if av_src else _ss_avatar(_ss_letter_avatar(av_s), av_s)
        img.alpha_composite(av_img, (side_x + int(24 * s), ry))
        nm = _ss_ellipsis(d, pname, f_pname, side_w - av_s - int(96 * s))
        d.text((side_x + int(24 * s) + av_s + int(16 * s), ry + av_s // 2 - int(9 * s)),
               nm, font=f_pname, fill=SS_C_TEXT + (242,), anchor="lm")
        mic = _ss_mic_icon(int(26 * s), muted=pmuted)
        img.alpha_composite(mic, (side_x + side_w - int(44 * s), ry + av_s // 2 - int(13 * s)))
        ry += row_h
    if extra > 0:
        d.text((side_x + int(24 * s) + av_s // 2, ry + av_s // 2), "+%d more" % extra,
               font=_ss_font(21 * s, bold=True), fill=(255, 226, 190, 180), anchor="mm")
    out = Image.alpha_composite(img, ov)
    return out if ui_only else out.convert("RGB")


def _ss_sweep_sprite(size=560):
    bright = max(0.0, float(SS_ANIM.get("bright", 1.0)))
    ckey = (size, round(bright, 2))
    cached = _SS_SWEEP_CACHE.get(ckey)
    if cached is not None:
        return cached
    mask = Image.new("L", (size, size), 0)
    inset = int(size * 0.18)
    ImageDraw.Draw(mask).ellipse((inset, inset, size - 1 - inset, size - 1 - inset), fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(size // 8))
    mask = mask.point(lambda v: int(min(255, v * 0.13 * bright)))
    tint = SS_THEME["stops"][-1]
    tint = tuple(min(255, int(c * 1.15) + 30) for c in tint)
    sprite = Image.new("RGBA", (size, size), tint + (0,))
    sprite.putalpha(mask)
    _SS_SWEEP_CACHE[ckey] = sprite
    return sprite


def _ss_dim(col, v):
    k = 0.35 + 0.65 * max(0.0, min(1.0, v))
    return (int(col[0] * k), int(col[1] * k), int(col[2] * k))


def _ss_compose_tick(base, elapsed_text, phase=0, w=1280, h=720,
                     level=0.0, bands=None, muted=False, t=None, ui_only=False):
    s = h / 720.0
    bands = bands or []
    nb = len(bands) or 1
    t = time.time() if t is None else t
    if ui_only:
        bg = _ss_video_snapshot()
        img = (bg.copy() if bg is not None else _ss_backdrop(w, h))
        img.paste(base, (0, 0), base)
    else:
        img = base.copy()
    sprite = _ss_sweep_sprite()
    size = sprite.size[0]
    spd = max(0.0, float(SS_ANIM.get("speed", 1.0)))
    px = int((0.5 + 0.40 * math.sin(t * 0.23 * spd)) * w) - size // 2
    py = int((0.5 + 0.34 * math.cos(t * 0.19 * spd)) * h) - size // 2
    img.paste(sprite, (px, py), sprite)
    d = ImageDraw.Draw(img)
    amp = int(18 * s)
    n_bars = 96
    step_x = w / float(n_bars)
    bw = max(2, int(step_x * 0.62))

    def _band_at(pos):
        t2 = pos * (nb - 1)
        i0 = int(t2)
        i1 = min(nb - 1, i0 + 1)
        f = t2 - i0
        return bands[i0] * (1 - f) + bands[i1] * f

    def _noise(i):
        return (math.sin(i * 12.9898 + t * 1.7) * 43758.5453) % 1.0

    for i in range(n_bars):
        v = _band_at(i / float(max(1, n_bars - 1)))
        v = max(0.0, min(1.0, v * (0.75 + 0.45 * _noise(i))))
        hh = max(2, int(amp * (0.12 + 0.88 * v)))
        x0 = int(i * step_x)
        mixv = i / float(max(1, n_bars - 1))
        base_c = tuple(int(SS_C_GOLD[k] + (SS_C_RED_SOFT[k] - SS_C_GOLD[k]) * mixv) for k in range(3))
        col = _ss_dim(base_c, 0.55 + 0.45 * v)
        d.rectangle((x0, 0, x0 + bw, hh), fill=col)
        d.rectangle((x0, h - hh, x0 + bw, h), fill=col)
    n_bars_y = 52
    step_y = h / float(n_bars_y)
    bh = max(2, int(step_y * 0.55))
    for i in range(n_bars_y):
        v = _band_at(i / float(max(1, n_bars_y - 1)))
        v = max(0.0, min(1.0, v * (0.75 + 0.45 * _noise(i + 500))))
        hh = max(2, int(amp * (0.12 + 0.88 * v)))
        y0 = int(i * step_y)
        mixv = i / float(max(1, n_bars_y - 1))
        base_c = tuple(int(SS_C_RED_SOFT[k] + (SS_C_GOLD[k] - SS_C_RED_SOFT[k]) * mixv) for k in range(3))
        col = _ss_dim(base_c, 0.55 + 0.45 * v)
        d.rectangle((0, y0, hh, y0 + bh), fill=col)
        d.rectangle((w - hh, y0, w, y0 + bh), fill=col)
    d.rectangle((0, 0, w - 1, h - 1), outline=_ss_dim(SS_C_GOLD, 0.30), width=max(1, int(1.5 * s)))
    f_timer = _ss_font(20 * s, bold=True)
    pad = int(20 * s)
    gap = int(12 * s)
    side_w = int(360 * s)
    main_w = w - pad * 2 - gap - side_w
    main_x, main_y = pad, pad
    main_h = h - pad * 2
    pill_h = int(34 * s)
    pill_y = main_y + int(26 * s)
    tw_max = _ss_measure(d, "00:00:00", f_timer)[0]
    tpx1 = main_x + main_w - int(26 * s)
    tpx0 = tpx1 - tw_max - int(34 * s)
    d.text(((tpx0 + tpx1) // 2, pill_y + pill_h // 2), elapsed_text, font=f_timer,
           fill=(255, 232, 190), anchor="mm")
    cx = main_x + main_w // 2
    cy = main_y + int(main_h * 0.43)
    dsize = int(min(main_w, main_h) * 0.55)
    ring_w = int(6 * s)
    ring_size = dsize + ring_w * 4
    base_r = ring_size // 2 + int(5 * s)
    n_seg = 56
    reach = int(34 * s)
    step_deg = 360.0 / n_seg
    r0 = base_r
    lw = max(3, int(5 * s))
    for i in range(n_seg):
        v = bands[i % nb] if bands else 0.0
        nxt = bands[(i + 1) % nb] if bands else 0.0
        v = max(0.0, min(1.0, v * 0.70 + nxt * 0.30))
        ang = math.radians(i * step_deg - 90)
        ca, sa = math.cos(ang), math.sin(ang)
        r_out = r0 + int(reach * (0.05 + 0.95 * (v ** 1.2)))
        mixv = abs(math.sin(math.pi * i / n_seg))
        col = tuple(int(SS_C_GOLD[k] + (SS_C_RED_SOFT[k] - SS_C_GOLD[k]) * mixv) for k in range(3))
        col = _ss_dim(col, 0.45 + 0.55 * v)
        d.line((cx + ca * r0, cy + sa * r0, cx + ca * r_out, cy + sa * r_out), fill=col, width=lw)
        peak = SS_PEAKS[i] = max(v, SS_PEAKS[i % len(SS_PEAKS)] * 0.955)
        if peak > 0.12:
            rp = r0 + int(reach * (0.05 + 0.95 * (peak ** 1.2))) + max(2, int(2 * s))
            pr = max(2, int(2.4 * s))
            d.ellipse((cx + ca * rp - pr, cy + sa * rp - pr, cx + ca * rp + pr, cy + sa * rp + pr),
                      fill=_ss_dim(SS_C_GOLD_SOFT, 0.95))
    if level > 0.03:
        halo = int((14 + 26 * min(1.0, level)) * s)
        d.ellipse((cx - base_r - halo, cy - base_r - halo, cx + base_r + halo, cy + base_r + halo),
                  outline=_ss_dim(SS_C_GOLD, 0.30 + 0.5 * min(1.0, level)), width=max(1, int(2 * s)))
    if muted:
        f_mut = _ss_font(19 * s, bold=True)
        txt = "MIC OFF"
        tw = _ss_measure(d, txt, f_mut)[0] + int(30 * s)
        th = int(30 * s)
        my = pill_y
        mx1 = tpx0 - int(12 * s)
        d.rounded_rectangle((mx1 - tw, my, mx1, my + th), radius=th // 2,
                            fill=(70, 8, 12), outline=_ss_dim(SS_C_RED, 0.9), width=2)
        d.text((mx1 - tw // 2, my + th // 2), txt, font=f_mut, fill=(255, 170, 170), anchor="mm")
    return img


def _ss_encode(img):
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _ss_save_file(img, path):
    tmp_path = path + ".tmp"
    img.save(tmp_path, "PNG", compress_level=1)
    os.replace(tmp_path, path)
    return path


SS_BG = {"image": None, "video": None}
SS_BG_FILE = os.path.join(SS_DIR, "bg.json")
_SS_BG_IMG_CACHE = {}
_SS_VIDEO = {"task": None, "frame": None}


def _ss_save_bg():
    try:
        with open(SS_BG_FILE, "w") as f:
            json.dump({
                "image": SS_BG.get("image"),
                "video": SS_BG.get("video"),
                "theme": SS_THEME.get("name"),
                "stops": [list(c) for c in SS_THEME.get("stops", [])],
                "speed": SS_ANIM.get("speed", 1.0),
                "bright": SS_ANIM.get("bright", 1.0),
            }, f)
    except Exception as e:
        ss_log.debug("bg save failed: %s", e)


def _ss_load_bg():
    try:
        with open(SS_BG_FILE) as f:
            data = json.load(f) or {}
        img = data.get("image")
        vid = data.get("video")
        SS_BG["image"] = img if img and os.path.exists(img) else None
        SS_BG["video"] = vid if vid and os.path.exists(vid) else None
        stops = data.get("stops")
        if isinstance(stops, list) and len(stops) >= 2:
            SS_THEME["stops"] = [tuple(int(c) for c in s) for s in stops][:6]
            SS_THEME["name"] = data.get("theme") or "custom"
            SS_THEME_VER[0] += 1
        try:
            SS_ANIM["speed"] = float(data.get("speed", 1.0))
            SS_ANIM["bright"] = float(data.get("bright", 1.0))
        except Exception:
            pass
        return SS_BG
    except Exception:
        return SS_BG


def _ss_backdrop_image(path, w, h):
    key = (path, w, h)
    cached = _SS_BG_IMG_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        im = Image.open(path).convert("RGB")
        im = ImageOps.fit(im, (w, h), Image.LANCZOS, centering=(0.5, 0.5))
    except Exception:
        im = _ss_background(w, h)
    _SS_BG_IMG_CACHE[key] = im
    return im


def _ss_backdrop(w, h):
    if SS_BG.get("image"):
        return _ss_backdrop_image(SS_BG["image"], w, h)
    return _ss_background(w, h)


def _ss_video_snapshot():
    return _SS_VIDEO.get("frame")


async def _ss_stop_video():
    task = _SS_VIDEO.get("task")
    _SS_VIDEO["task"] = None
    _SS_VIDEO["frame"] = None
    if task:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass


async def _ss_video_reader(path):
    w = max(320, SS_WIDTH // 2)
    h = max(180, SS_HEIGHT // 2)
    interval = 1.0 / max(1, SS_ANIM_FPS)
    while SS_BG.get("video") == path:
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg", "-stream_loop", "-1", "-i", path, "-an",
                "-vf", "scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d" % (w, h, w, h),
                "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
            size = w * h * 3
            while SS_BG.get("video") == path:
                t0 = time.time()
                try:
                    buf = await proc.stdout.readexactly(size)
                except (asyncio.IncompleteReadError, ValueError):
                    break
                frame = Image.frombytes("RGB", (w, h), buf).resize((SS_WIDTH, SS_HEIGHT), Image.BILINEAR)
                _SS_VIDEO["frame"] = frame
                await asyncio.sleep(max(0.0, interval - (time.time() - t0)))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            ss_log.debug("bg video error: %s", e)
        finally:
            if proc is not None:
                try:
                    proc.kill()
                except Exception:
                    pass
        await asyncio.sleep(0.4)


async def _ss_start_video(path):
    await _ss_stop_video()
    SS_BG["video"] = path
    SS_BG["image"] = None
    _ss_save_bg()
    _SS_VIDEO["task"] = asyncio.create_task(_ss_video_reader(path))
    for info in screen_shares.values():
        info["base_key"] = None


def _ss_refresh_backgrounds():
    for info in screen_shares.values():
        info["base_key"] = None


def _ss_fmt_time(seconds):
    seconds = int(max(0, seconds))
    h, rem = divmod(seconds, 3600)
    m, sec = divmod(rem, 60)
    return "%d:%02d:%02d" % (h, m, sec) if h else "%02d:%02d" % (m, sec)


def _ss_name(user_obj):
    if user_obj is None:
        return "User"
    first = getattr(user_obj, "first_name", None) or ""
    last = getattr(user_obj, "last_name", None) or ""
    name = ("%s %s" % (first, last)).strip()
    return name or (getattr(user_obj, "username", None) or "User")


async def _ss_download_avatar(client, user_id):
    path = os.path.join(SS_AVATAR_DIR, "%s.jpg" % user_id)
    try:
        if os.path.exists(path) and (time.time() - os.path.getmtime(path)) < 6 * 3600:
            return path
    except Exception:
        pass
    try:
        photos = await client.get_profile_photos(user_id, limit=1)
        for photo in photos:
            data = await client.download_media(photo, in_memory=True)
            if data is None:
                return None
            raw = data.getvalue() if hasattr(data, "getvalue") else bytes(data)
            with open(path, "wb") as f:
                f.write(raw)
            _SS_AVATAR_CACHE.pop(path, None)
            return path
    except Exception as e:
        ss_log.debug("avatar fetch failed for %s: %s", user_id, e)
    return None


async def _ss_fetch_participants(chat_id, me=None, acc=None):
    if acc is None:
        acc = _account_for_source(chat_id) or _find_account_by_target(chat_id) or _any_account()
    if acc is None:
        return []
    user = acc.user
    muted_map = {}
    ids = []
    try:
        plist = await acc.call.get_participants(chat_id)
    except Exception:
        plist = None
    if plist:
        for p in plist:
            uid = getattr(p, "user_id", None)
            if uid and uid > 0:
                ids.append(uid)
                muted_map[uid] = bool(getattr(p, "muted", True))
    if not ids:
        try:
            async for member in user.iter_participants(chat_id, limit=12):
                uid = getattr(member, "id", None)
                if uid and uid > 0:
                    ids.append(uid)
                    muted_map.setdefault(uid, True)
        except Exception as e:
            ss_log.debug("member fallback failed: %s", e)
    my_id = getattr(me, "id", None) if me else None
    if my_id:
        ids = [my_id] + [i for i in ids if i != my_id]
    seen = set()
    ids = [i for i in ids if not (i in seen or seen.add(i))][:10]
    users_map = {}
    if ids:
        try:
            fetched = await user.get_entity(ids)
            if not isinstance(fetched, (list, tuple)):
                fetched = [fetched]
            for u in fetched:
                users_map[getattr(u, "id", None)] = u
        except Exception:
            for uid in ids:
                try:
                    users_map[uid] = await user.get_entity(uid)
                except Exception:
                    continue
    avatars = []
    for uid in ids:
        try:
            avatars.append(await _ss_download_avatar(user, uid))
        except Exception:
            avatars.append(None)
    rows = []
    for uid, av in zip(ids, avatars):
        rows.append({
            "name": _ss_name(users_map.get(uid)),
            "avatar": av if isinstance(av, str) else None,
            "muted": muted_map.get(uid, True) if uid != my_id else False,
        })
    return rows


def _ss_chat_key(chat_id):
    try:
        return abs(int(chat_id))
    except (TypeError, ValueError):
        return abs(hash(str(chat_id)))


def _ss_fifo_path(chat_id):
    return os.path.join(SS_DIR, "ss_%s.fifo" % _ss_chat_key(chat_id))


def _ss_build_cmd(source_path, live=True):
    reader = "-f image2pipe -framerate %d" % SS_FPS if live else "-loop 1 -framerate %d" % SS_FPS
    return ("ffmpeg %s -i %s -v quiet -f rawvideo -r %d -pix_fmt yuv420p -vf scale=%d:%d pipe:1"
            % (reader, shlex.quote(source_path), SS_FPS, SS_WIDTH, SS_HEIGHT))


def _ss_audio_params():
    return AudioParameters(bitrate=96000, channels=CHANNELS)


async def _ss_play(chat_id, info, acc):
    try:
        params = _SSVideoParameters(SS_WIDTH, SS_HEIGHT, SS_FPS, adjust_by_height=False)
    except Exception:
        params = None
    try:
        if params is not None:
            stream = MediaStream(info.get("source"), audio_path=ExternalMedia.AUDIO, video_parameters=params)
        else:
            stream = MediaStream(info.get("source"),
                                 audio_flags=MediaStream.Flags.IGNORE,
                                 video_flags=MediaStream.Flags.REQUIRED)
        await acc.call.play(chat_id, stream)
        return True, None
    except Exception as e:
        first_err = str(e)
        if "no active" in first_err.lower():
            return False, "No active voice chat in this group"
        ss_log.warning("screenshare failed: %s", first_err)
        return False, first_err


async def _ss_render_chat(chat_id, info, participants=None):
    parts = participants if participants is not None else info.get("participants") or []
    muted = bool(info.get("muted", False))
    ui_only = bool(SS_BG.get("video"))
    bg_tag = ("vid:" + str(SS_BG.get("video"))) if ui_only else (
        ("img:" + str(SS_BG.get("image"))) if SS_BG.get("image") else "none")
    key = (
        info.get("title"), info.get("self_name"), info.get("self_avatar"),
        tuple((p.get("name"), p.get("avatar"), bool(p.get("muted"))) for p in parts),
        SS_WIDTH, SS_HEIGHT, muted, bg_tag,
    )
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = asyncio.get_event_loop()
    if info.get("base_key") != key or info.get("base") is None:
        info["base"] = await loop.run_in_executor(
            SS_EXECUTOR, _ss_compose_base, info.get("title") or "Voice Chat",
            info.get("self_name") or "Userbot", info.get("self_avatar"), parts,
            SS_WIDTH, SS_HEIGHT, muted, ui_only,
        )
        info["base_key"] = key
    elapsed = _ss_fmt_time(time.time() - info.get("started", time.time()))
    level, bands = _ss_spectrum_snapshot()
    phase = int(time.time() * 2) % 64
    img = await loop.run_in_executor(
        SS_EXECUTOR, _ss_compose_tick, info["base"], elapsed, phase,
        SS_WIDTH, SS_HEIGHT, level, bands, muted, time.time(), ui_only,
    )
    if info.get("live", True):
        info["frame"] = await loop.run_in_executor(SS_EXECUTOR, _ss_encode, img)
    else:
        await loop.run_in_executor(SS_EXECUTOR, _ss_save_file, img, info["image"])
    return info.get("frame") or info.get("image")


async def _ss_live_loop(chat_id, info, acc):
    interval = 1.0 / max(1, SS_FPS)
    anim_every = max(1, int(round(SS_FPS / max(1, SS_ANIM_FPS))))
    poll_ticks = max(1, int(round(SS_POLL * SS_FPS))) if SS_POLL > 0 else 0
    fd = None
    tick = 0
    loop = asyncio.get_event_loop()
    try:
        while chat_id in screen_shares:
            try:
                if tick % anim_every == 0:
                    await _ss_render_chat(chat_id, info, info.get("participants"))
                if poll_ticks and tick and tick % poll_ticks == 0:
                    try:
                        parts = await _ss_fetch_participants(chat_id, info.get("me"), acc)
                        if parts:
                            info["participants"] = parts
                    except Exception as e:
                        ss_log.debug("screenshare poll error: %s", e)
                data = info.get("frame")
                if data and info.get("live", True):
                    if fd is None:
                        try:
                            fd = os.open(info["source"], os.O_WRONLY | os.O_NONBLOCK)
                            os.set_blocking(fd, True)
                        except OSError:
                            fd = None
                            await asyncio.sleep(0.05)
                            tick += 1
                            continue
                    try:
                        await loop.run_in_executor(SS_WEXEC, os.write, fd, data)
                    except Exception:
                        try:
                            os.close(fd)
                        except Exception:
                            pass
                        fd = None
                        await asyncio.sleep(0.1)
                        tick += 1
                        continue
                tick += 1
                await asyncio.sleep(interval)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                ss_log.debug("screenshare live loop error: %s", e)
                await asyncio.sleep(0.5)
    except asyncio.CancelledError:
        raise
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except Exception:
                pass


async def screenshare_start(chat_id, acc: Account, mode=None):
    if not PIL_AVAILABLE:
        return False, "Pillow not installed"
    mode = (mode or SS_MODE).lower()
    if mode not in ("screen", "camera"):
        mode = "screen"
    async with ss_lock:
        if chat_id in screen_shares:
            return False, "already running"
    image_path = os.path.join(SS_DIR, "ss_%s.png" % _ss_chat_key(chat_id))
    fifo_path = _ss_fifo_path(chat_id)
    info = {
        "chat_id": chat_id, "image": image_path, "mode": mode,
        "started": time.time(), "participants": [],
        "title": "Voice Chat", "self_name": "Userbot", "self_avatar": None,
        "task": None, "writer": None, "frame": None,
        "account": acc.name, "muted": acc.is_muted,
    }
    info["live"] = True
    try:
        if os.path.exists(fifo_path):
            os.remove(fifo_path)
        os.mkfifo(fifo_path, 0o600)
        info["source"] = fifo_path
        info["fifo"] = fifo_path
    except Exception as e:
        ss_log.warning("screenshare: fifo unavailable (%s) - static file", e)
        info["live"] = False
        info["source"] = image_path
    try:
        await acc.user.get_entity(chat_id)
    except Exception:
        return False, "Chat not found or inaccessible"
    try:
        chat = await acc.user.get_entity(chat_id)
        info["title"] = getattr(chat, "title", None) or "Voice Chat"
    except Exception:
        pass
    try:
        me = await acc.user.get_me()
        info["me"] = me
        info["self_name"] = _ss_name(me)
        info["self_avatar"] = await _ss_download_avatar(acc.user, me.id)
    except Exception as e:
        ss_log.debug("screenshare self info failed: %s", e)
    info["participants"] = [{"name": info["self_name"], "avatar": info["self_avatar"], "muted": False}]
    try:
        await _ss_render_chat(chat_id, info, info["participants"])
    except Exception as e:
        return False, "render failed: %s" % e
    screen_shares[chat_id] = info
    info["writer"] = asyncio.create_task(_ss_live_loop(chat_id, info, acc))
    ok, err = await _ss_play(chat_id, info, acc)
    if not ok:
        screen_shares.pop(chat_id, None)
        w = info.get("writer")
        if w:
            w.cancel()
            try:
                await w
            except (asyncio.CancelledError, Exception):
                pass
        for path in (info.get("image"), info.get("fifo")):
            if path:
                try:
                    os.remove(path)
                except Exception:
                    pass
        return False, err
    ss_log.info("screenshare started in %s (account=%s, mode=%s, live=%s)",
                chat_id, acc.name, mode, info["live"])
    return True, None


async def screenshare_stop(chat_id):
    info = screen_shares.pop(chat_id, None)
    if info is None:
        return False, "not running"
    for key in ("task", "writer"):
        task = info.get(key)
        if task:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
    for path in (info.get("image"), info.get("fifo")):
        if path:
            try:
                os.remove(path)
            except Exception:
                pass
    acc = _account_by_name(info.get("account", ""))
    if acc and acc.started:
        try:
            await acc.call.play(chat_id, MediaStream(ExternalMedia.AUDIO, _ss_audio_params()))
        except Exception as e:
            ss_log.debug("restore audio stream failed: %s", e)
    ss_log.info("screenshare stopped in %s", chat_id)
    return True, None


# ============================================================
# LOGIN
# ============================================================

async def _login_code(chat_id, code):
    st = pending_logins.get(chat_id)
    if not st:
        return "❌ no login in progress. ➕ ADD ACCOUNT dabao."
    client = st["client"]
    try:
        await client.sign_in(
            phone=st["phone"],
            code=code,
            phone_code_hash=st.get("phone_code_hash"),
        )
    except Exception as e:
        err = str(e)
        if "SessionPasswordNeeded" in type(e).__name__ or "PASSWORD" in err.upper():
            st["stage"] = "password"
            return (
                "🔐 <b>2FA password required</b>\n\n"
                "Apna Telegram 2FA password bhejo."
            )
        return f"❌ sign_in failed: {type(e).__name__}: {e}"
    if not await client.is_user_authorized():
        if st.get("password"):
            try:
                await client.sign_in(password=st["password"])
            except Exception as e2:
                return f"❌ password sign_in failed: {type(e2).__name__}: {e2}"
        if not await client.is_user_authorized():
            st["stage"] = "password"
            return (
                "🔐 <b>2FA password required</b>\n\n"
                "Apna Telegram 2FA password bhejo."
            )
    return await _login_finish(chat_id, st)


async def _login_password(chat_id, password):
    st = pending_logins.get(chat_id)
    if not st:
        return "❌ no login in progress."
    client = st["client"]
    st["password"] = password
    try:
        await client.sign_in(password=password)
    except Exception as e:
        return f"❌ 2fa failed: {type(e).__name__}: {e}"
    if not await client.is_user_authorized():
        return "❌ not authorized after password."
    return await _login_finish(chat_id, st)


async def _login_finish(chat_id, st):
    name = st["name"]
    client = st["client"]
    try:
        me = await client.get_me()
    except Exception as e:
        pending_logins.pop(chat_id, None)
        return f"❌ get_me failed: {type(e).__name__}: {e}"
    session_str = client.session.save()
    data = _session_load()
    data[name] = session_str
    _session_save(data)
    try:
        await client.disconnect()
    except Exception:
        pass
    acc = Account(name, session_str)
    accounts[name] = acc
    try:
        await acc.start()
    except Exception as e:
        accounts.pop(name, None)
        pending_logins.pop(chat_id, None)
        return f"⚠️ session saved but start failed: {type(e).__name__}: {e}\nRestart bot to retry."
    if not acc.handler_registered:
        acc.call.on_update(tg_filters.stream_frame(Direction.INCOMING, Device.MICROPHONE))(
            _make_frame_handler(acc))
        acc.handler_registered = True
    pending_logins.pop(chat_id, None)
    return (
        f"✅ <b>Logged in</b>\n\n"
        f"Name: `{name}`\n"
        f"User ID: `{me.id}`\n"
        f"Name: {getattr(me, 'first_name', '')} {getattr(me, 'last_name', '') or ''}\n\n"
        f"Total accounts: {len(accounts)}"
    )


# ============================================================
# FX PANEL
# ============================================================

def _fx_panel_text():
    mode = fx.get("mode", "normal")
    out = fx.get("output_mode", "normal")
    return fancy_html(
        f"🎛️ <b>FX Panel</b> — mode <b>{mode.upper()}</b> · out <b>{out}</b>\n"
        + ("🔥 <b>LIMIT BYPASS ON</b>\n" if LIMIT_BYPASS else "")
        + f"\n"
        f"🔊 Volume: <b>{fx['volume']:g}/{FX_HARD_CAP:g}</b>\n"
        f"📈 Gain: <b>{fx['gain']/GAIN_DB_SCALE:+g} dB</b>\n"
        f"💥 Loudness: <b>{fx['loudness']:g}/{FX_HARD_CAP:g}</b>\n"
        f"🎸 Bass: <b>{fx['bass']:g}/{FX_HARD_CAP:g}</b>\n"
        f"🎵 Treble: <b>{fx['treble']:g}/{FX_HARD_CAP:g}</b>\n"
        f"🎤 VoiceBoost: <b>{fx['voiceboost']}</b>\n"
        f"🌀 Echo: <b>{fx['echo']}</b>\n"
        f"🏛️ Reverb: <b>{fx['reverb']}</b>\n"
        f"⚡ Glitch: <b>{fx['glitch']}</b>\n"
        f"🔊 UltraLoud: <b>{fx.get('ultra_loud', True)}</b>\n"
        f"💥 MaxLoud: <b>{fx.get('max_loud', True)}</b>\n"
        f"⚡ LowLatency: <b>{fx.get('low_latency', True)}</b>\n"
        f"🎧 Mode: <b>{out}</b>"
    )


def _fx_panel():
    st = FX_STEP
    return [
        [Button.inline(fstr(f"🔊 {fx['volume']:g}"), b"fx_noop"),
         Button.inline("−", f"fx:volume:-{st}".encode()),
         Button.inline("+", f"fx:volume:+{st}".encode())],
        [Button.inline(fstr(f"📈 {fx['gain']/GAIN_DB_SCALE:+g}dB"), b"fx_noop"),
         Button.inline("−", f"fx:gain:-{st}".encode()),
         Button.inline("+", f"fx:gain:+{st}".encode())],
        [Button.inline(fstr(f"💥 {fx['loudness']:g}"), b"fx_noop"),
         Button.inline("−", f"fx:loudness:-{st}".encode()),
         Button.inline("+", f"fx:loudness:+{st}".encode())],
        [Button.inline(fstr(f"🎸 {fx['bass']:g}"), b"fx_noop"),
         Button.inline("−", f"fx:bass:-{st}".encode()),
         Button.inline("+", f"fx:bass:+{st}".encode())],
        [Button.inline(fstr(f"🎵 {fx['treble']:g}"), b"fx_noop"),
         Button.inline("−", f"fx:treble:-{st}".encode()),
         Button.inline("+", f"fx:treble:+{st}".encode())],
        [Button.inline(fstr(f"🎤 Boost: {fx['voiceboost'].upper()}"), b"fxt:voiceboost")],
        [Button.inline(fstr(f"⚡ UltraLoud: {fx.get('ultra_loud', True)}"), b"fxt:ultra_loud")],
        [Button.inline(fstr(f"💥 MaxLoud: {fx.get('max_loud', True)}"), b"fxt:max_loud")],
        [Button.inline(fstr(f"⚡ LowLatency: {fx.get('low_latency', True)}"), b"fxt:low_latency")],
        [Button.inline(fstr(f"🎧 Mode: {fx.get('output_mode', 'normal').upper()}"), b"fxt:outmode_cycle")],
        [Button.inline(fstr("🔄 Refresh"), b"fx_refresh"),
         Button.inline(fstr("↺ Reset"), b"fx_reset")],
        [Button.inline(fstr("⬅️ MENU"), b"ui:menu")],
    ]


GLITCH_CYCLE = ["off", "stutter", "bitcrush", "pitch", "ringmod", "distort", "random"]
OUTMODE_CYCLE = ["normal", "earbuds", "earphone"]


async def fx_callback(event):
    try:
        if not _is_authorized(event.sender_id):
            await event.answer(fstr("⛔ not authorized"), alert=True)
            return
        raw = event.data.decode() if isinstance(event.data, bytes) else event.data

        if raw.startswith("ui:"):
            await ui_callback(event, raw)
            return

        if raw == "fx_noop":
            await event.answer()
            return

        if raw == "fx_refresh":
            try:
                await event.edit(_fx_panel_text(), buttons=_fx_panel(), parse_mode="html")
            except Exception:
                pass
            await event.answer(fstr("refreshed"))
            return

        if raw == "fx_close":
            try:
                await event.delete()
            except Exception:
                pass
            await event.answer(fstr("closed"))
            return

        if raw == "fx_reset":
            fx.update({
                "volume": FX_TOP, "gain": 50000.0, "loudness": FX_TOP,
                "bass": FX_TOP, "treble": FX_TOP,
                "voiceboost": "on",
                "echo": "off", "echo_delay": 50000, "echo_decay": 1.0,
                "reverb": "off", "reverb_room": 50000, "reverb_damp": 1.0,
                "glitch": "off", "glitch_intensity": 50000, "glitch_rate": 50000,
                "mode": "normal",
                "voice_preset": "off", "pitch_semitones": 0.0,
                "output_mode": "normal",
                "ultra_loud": True,
                "low_latency": True,
                "max_loud": True,
            })
            try:
                await event.edit(_fx_panel_text(), buttons=_fx_panel(), parse_mode="html")
            except Exception:
                pass
            await event.answer(fstr("reset to MAX defaults"))
            return

        if raw.startswith("fxt:"):
            key = raw.split(":", 1)[1]
            if key == "voiceboost":
                fx["voiceboost"] = "off" if fx.get("voiceboost") == "on" else "on"
                note = f"voiceboost {fx['voiceboost']}"
            elif key == "ultra_loud":
                fx["ultra_loud"] = not fx.get("ultra_loud", True)
                note = f"ultra_loud {fx['ultra_loud']}"
            elif key == "max_loud":
                fx["max_loud"] = not fx.get("max_loud", True)
                note = f"max_loud {fx['max_loud']}"
            elif key == "low_latency":
                fx["low_latency"] = not fx.get("low_latency", True)
                note = f"low_latency {fx['low_latency']}"
            elif key == "outmode_cycle":
                cur = fx.get("output_mode", "normal")
                idx = OUTMODE_CYCLE.index(cur) if cur in OUTMODE_CYCLE else 0
                fx["output_mode"] = OUTMODE_CYCLE[(idx + 1) % len(OUTMODE_CYCLE)]
                note = f"mode {fx['output_mode']}"
            elif key == "glitch_cycle":
                cur = fx.get("glitch", "off")
                idx = GLITCH_CYCLE.index(cur) if cur in GLITCH_CYCLE else 0
                fx["glitch"] = GLITCH_CYCLE[(idx + 1) % len(GLITCH_CYCLE)]
                note = f"glitch {fx['glitch']}"
            elif key == "echo":
                fx["echo"] = "off" if fx.get("echo") == "on" else "on"
                note = f"echo {fx['echo']}"
            elif key == "reverb":
                fx["reverb"] = "off" if fx.get("reverb") == "on" else "on"
                note = f"reverb {fx['reverb']}"
            else:
                note = "?"
            try:
                await event.edit(_fx_panel_text(), buttons=_fx_panel(), parse_mode="html")
            except Exception:
                pass
            await event.answer(fstr(note))
            return

        if raw.startswith("fx:"):
            parts = raw.split(":")
            if len(parts) != 3:
                await event.answer()
                return
            key = parts[1]
            try:
                delta = float(parts[2])
            except ValueError:
                await event.answer()
                return
            new = _apply_fx_change(key, delta)
            if new is None:
                await event.answer(fstr("unknown fx"))
                return
            try:
                await event.edit(_fx_panel_text(), buttons=_fx_panel(), parse_mode="html")
            except Exception:
                pass
            await event.answer(fstr(f"{key} = {_fmt_val(key, new)}"))
            return

        await event.answer()
    except Exception as e:
        print(f"❌ fx_callback err: {type(e).__name__}: {e}", flush=True)


# ============================================================
# COMMAND CONTROLLER
# ============================================================

def _is_authorized(uid):
    if not OWNER_ID:
        return True
    return uid == OWNER_ID or uid in OWNER_IDS or uid in sudo_users


def _is_auth(event):
    return _is_authorized(event.sender_id)


async def controller(event):
    try:
        await _controller_inner(event)
    except Exception as e:
        print(f"❌ controller FATAL: {type(e).__name__}: {e}", flush=True)
        try:
            await _ereply(event, f"⚠️ Error: {type(e).__name__}: {e}")
        except Exception:
            pass


async def _controller_inner(event):
    global OWNER_ID
    sender_id = event.sender_id
    text = _de_fancy((event.raw_text or "").strip())

    now = time.time()
    last = rate_limit.get(sender_id, 0.0)
    if now - last < RATE_WINDOW:
        return
    rate_limit[sender_id] = now

    words = text.split()
    if words and words[0].lower().split("@", 1)[0] in {"/start", "/help"}:
        await _ereply(event, _ui_main_text(), buttons=_ui_main_kb(), parse_mode="html")
        return

    if not text.startswith(PREFIX):
        return

    # --- slash commands are DISABLED: everything works from UI buttons only ---
    return

    if cmd in {"music", "song", "beat"}:
        fx.update({
            "volume": FX_TOP, "gain": 50000.0, "loudness": FX_TOP,
            "bass": FX_TOP, "treble": FX_TOP,
            "voiceboost": "on",
            "echo": "off", "echo_delay": 50000, "echo_decay": 1.0,
            "reverb": "off", "reverb_room": 50000, "reverb_damp": 1.0,
            "glitch": "off", "glitch_intensity": 50000, "glitch_rate": 50000,
            "mode": "music",
            "voice_preset": "off", "pitch_semitones": 0.0,
            "ultra_loud": True, "low_latency": True, "max_loud": True,
        })
        await _ereply(event, "🎵 <b>MUSIC MODE — MAX LOUD</b>")
        return

    if cmd in {"fight", "battle", "war"}:
        fx.update({
            "volume": FX_TOP, "gain": 50000.0, "loudness": FX_TOP,
            "bass": FX_TOP, "treble": FX_TOP,
            "voiceboost": "on",
            "echo": "off", "echo_delay": 50000, "echo_decay": 1.0,
            "reverb": "off", "reverb_room": 50000, "reverb_damp": 1.0,
            "glitch": "off", "glitch_intensity": 50000, "glitch_rate": 50000,
            "mode": "fight",
            "voice_preset": "off", "pitch_semitones": 0.0,
            "ultra_loud": True, "low_latency": True, "max_loud": True,
        })
        await _ereply(event, "⚔️ <b>FIGHT MODE — MAX LOUD</b>")
        return

    if cmd in {"hot", "loud"}:
        fx.update({
            "volume": FX_TOP, "gain": 50000.0, "loudness": FX_TOP,
            "bass": FX_TOP, "treble": FX_TOP,
            "voiceboost": "on",
            "echo": "off", "echo_delay": 50000, "echo_decay": 1.0,
            "reverb": "off", "reverb_room": 50000, "reverb_damp": 1.0,
            "glitch": "off", "glitch_intensity": 50000, "glitch_rate": 50000,
            "mode": "normal",
            "voice_preset": "off", "pitch_semitones": 0.0,
            "ultra_loud": True, "low_latency": True, "max_loud": True,
        })
        await _ereply(event, "🔥 <b>HOT PRESET — MAX LOUD</b>")
        return

    if cmd == "clear":
        fx.update({
            "volume": FX_TOP, "gain": 50000.0, "loudness": FX_TOP,
            "bass": FX_TOP, "treble": FX_TOP,
            "voiceboost": "on",
            "echo": "off", "echo_delay": 50000, "echo_decay": 1.0,
            "reverb": "off", "reverb_room": 50000, "reverb_damp": 1.0,
            "glitch": "off", "glitch_intensity": 50000, "glitch_rate": 50000,
            "mode": "normal",
            "voice_preset": "off", "pitch_semitones": 0.0,
            "ultra_loud": True, "low_latency": True, "max_loud": False,
        })
        await _ereply(event, "✨ <b>CLEAR PRESET</b>")
        return

    if cmd == "cleanloud":
        fx.update({
            "volume": FX_TOP, "gain": 50000.0, "loudness": FX_TOP,
            "bass": FX_TOP, "treble": FX_TOP,
            "voiceboost": "on",
            "echo": "off", "echo_delay": 50000, "echo_decay": 1.0,
            "reverb": "off", "reverb_room": 50000, "reverb_damp": 1.0,
            "glitch": "off", "glitch_intensity": 50000, "glitch_rate": 50000,
            "mode": "normal",
            "voice_preset": "off", "pitch_semitones": 0.0,
            "ultra_loud": True, "low_latency": True, "max_loud": True,
        })
        await _ereply(event, 
            "✨ <b>MAX LOUD PRESET</b>\n\n"
            "• Volume MAX + Gain MAX\n"
            "• Ultra boost ON (1.8x)\n"
            "• Max loud ON (controlled)\n"
            "• AGC 6-40x\n"
            "• Zero delay\n"
            "• Smooth limiter (no harsh clipping)"
        )
        return

    if cmd in {"mode", "outmode"}:
        if not args:
            cur = fx.get("output_mode", "normal")
            await _ereply(event, 
                f"🎧 <b>Output Mode</b>\n\nCurrent: <b>{cur}</b>\n\n"
                f"• <code>{PREFIX}mode normal</code> — phone speaker\n"
                f"• <code>{PREFIX}mode earbuds</code> — bass + clarity\n"
                f"• <code>{PREFIX}mode earphone</code> — vocal forward\n",
                parse_mode="html",
            )
            return
        m = args[0].lower()
        if m not in ("normal", "earbuds", "earphone"):
            await _ereply(event, "❌ mode must be: normal, earbuds, earphone")
            return
        fx["output_mode"] = m
        emoji = {"normal": "📱", "earbuds": "🎧", "earphone": "🎵"}[m]
        await _ereply(event, f"{emoji} Output mode = <b>{m}</b>", parse_mode="html")
        return

    if cmd == "ultraloud":
        fx["ultra_loud"] = not fx.get("ultra_loud", True)
        state = "ON" if fx["ultra_loud"] else "OFF"
        await _ereply(event, f"🔊 Ultra Loud = <b>{state}</b>", parse_mode="html")
        return

    if cmd == "maxloud":
        fx["max_loud"] = not fx.get("max_loud", True)
        state = "ON" if fx["max_loud"] else "OFF"
        await _ereply(event, 
            f"💥 <b>MAX LOUD</b> = <b>{state}</b>\n\n"
            f"• Controlled saturation\n"
            f"• Smooth limiter (no harsh clipping)\n"
            f"• Ceiling 0.95 (safe)",
            parse_mode="html",
        )
        return

    if cmd == "lowlatency":
        fx["low_latency"] = not fx.get("low_latency", True)
        state = "ON" if fx["low_latency"] else "OFF"
        await _ereply(event, f"⚡ Low Latency = <b>{state}</b>", parse_mode="html")
        return

    if cmd == "raid":
        if len(args) < 3:
            await _ereply(event, f"Usage: {PREFIX}raid <account> <target1> <target2> ...")
            return
        name = args[0]
        acc = _account_by_name(name)
        if not acc or not acc.started:
            await _ereply(event, f"❌ account `{name}` not available")
            return
        try:
            targets = [int(x) for x in args[1:]]
        except ValueError:
            await _ereply(event, "❌ all targets must be numeric chat ids")
            return
        source = event.chat_id
        fx.update({
            "volume": FX_TOP, "gain": 50000.0, "loudness": FX_TOP,
            "bass": FX_TOP, "treble": FX_TOP,
            "voiceboost": "on",
            "echo": "off", "echo_delay": 50000, "echo_decay": 1.0,
            "reverb": "off", "reverb_room": 50000, "reverb_damp": 1.0,
            "glitch": "random", "glitch_intensity": 30000, "glitch_rate": 25000,
            "mode": "fight",
            "voice_preset": "off", "pitch_semitones": 0.0,
            "ultra_loud": True, "low_latency": True, "max_loud": True,
        })
        result = await acc.relay_on(source, None, targets=targets)

        async def _raid_stop(acc_ref, src):
            await asyncio.sleep(300)
            if src in acc_ref.relay_targets:
                try:
                    await acc_ref.relay_off(src)
                except Exception:
                    pass

        asyncio.create_task(_raid_stop(acc, source))
        await _ereply(event, f"⚔️ <b>RAID MODE ACTIVE</b>\n\n{result}\n\n⏱️ Auto-stop 5 min")
        return

    if cmd == "livebypass":
        if len(args) < 2:
            await _ereply(event, 
                f"Usage: {PREFIX}livebypass <shadow_account> <target>\n"
                f"Example: {PREFIX}livebypass shadow -1001234567890"
            )
            return
        shadow_name, target_s = args[0], args[1]
        shadow_acc = _account_by_name(shadow_name)
        if not shadow_acc or not shadow_acc.started:
            await _ereply(event, f"❌ shadow account `{shadow_name}` not available")
            return
        try:
            target = int(target_s)
        except ValueError:
            await _ereply(event, "❌ target numeric")
            return
        r1 = await shadow_acc.shadow_join(event.chat_id)
        if "❌" in r1:
            await _ereply(event, f"Shadow join failed: {r1}")
            return
        r2 = await shadow_acc.relay_on(event.chat_id, target)
        await _ereply(event, 
            f"✅ <b>LIVE BYPASS ACTIVE</b>\n\n"
            f"Shadow: <code>{shadow_name}</code>\n"
            f"Target: <code>{target}</code>\n\n"
            f"🎤 Phone 1 (main) se bolo, Phone 2 (shadow) mic on rakho.",
            parse_mode="html"
        )
        return

    if cmd == "setmuteaudio":
        if not event.reply_to_msg_id:
            await _ereply(event, f"Reply to an audio/voice file with `{PREFIX}setmuteaudio`")
            return
        reply = await event.get_reply_message()
        if not reply or not reply.media:
            await _ereply(event, "❌ reply must be audio/voice")
            return
        path = os.path.join(SS_DIR, "mute_audio.ogg")
        try:
            await reply.download_media(file=path)
            size = os.path.getsize(path)
            _MUTE_AUDIO_CACHE["pcm"] = None
            _MUTE_AUDIO_CACHE["mtime"] = 0
            for acc in accounts.values():
                acc.mute_audio_pcm = None
                acc._mute_pos = 0
            await _ereply(event, f"✅ mute audio saved\nSize: {size/1024:.1f} KB")
        except Exception as e:
            await _ereply(event, f"❌ download failed: {e}")
        return

    if cmd == "login":
        if not _is_authorized(sender_id):
            await _ereply(event, "⛔ not authorized")
            return
        if len(args) < 1:
            await _ereply(event, f"Usage: {PREFIX}login <name>")
            return
        raw_name = args[0]
        name = re.sub(r"[^A-Za-z0-9_\-]", "", raw_name.strip()).lower()
        if not name or len(name) < 2 or len(name) > 32:
            await _ereply(event, "❌ Invalid name. Allowed: A-Z, a-z, 0-9, _, -. Length 2-32.")
            return
        if name in accounts:
            await _ereply(event, f"❌ account `{name}` already exists. Use {PREFIX}logout {name} first.")
            return
        pending_logins[sender_id] = {
            "name": name, "phone": None,
            "client": TelegramClient(StringSession(), API_ID, API_HASH),
            "stage": "waiting_phone",
        }
        await _ereply(event, 
            f"🔐 <b>Login start: {name}</b>\n\nBhejo: <code>{PREFIX}phone +91XXXXXXXXXX</code>",
            parse_mode="html",
        )
        return

    if cmd == "phone":
        if not args:
            await _ereply(event, f"Usage: {PREFIX}phone +91XXXXXXXXXX")
            return
        if sender_id not in pending_logins:
            await _ereply(event, f"❌ no login started. First: {PREFIX}login <name>")
            return
        phone = args[0].strip()
        pending_logins[sender_id]["phone"] = phone
        pending_logins[sender_id]["stage"] = "phone_sent"
        client = pending_logins[sender_id]["client"]
        try:
            if not client.is_connected():
                await client.connect()
            sent = await client.send_code_request(phone)
            pending_logins[sender_id]["phone_code_hash"] = sent.phone_code_hash
        except Exception as e:
            pending_logins.pop(sender_id, None)
            await _ereply(event, f"❌ send_code_request failed: {type(e).__name__}: {e}")
            return
        await _ereply(event, f"✅ Phone: `{phone}` — code requested.\nPhir bhejo: `{PREFIX}otp 12345`")
        return

    if cmd == "otp":
        if not args:
            await _ereply(event, f"Usage: {PREFIX}otp 12345")
            return
        st = pending_logins.get(sender_id)
        if not st:
            await _ereply(event, "❌ no login in progress.")
            return
        result = await _login_code(sender_id, args[0].strip())
        await _ereply(event, result, parse_mode="html")
        return

    if cmd == "2fa":
        if not args:
            await _ereply(event, f"Usage: {PREFIX}2fa YOUR_PASSWORD")
            return
        st = pending_logins.get(sender_id)
        if not st:
            await _ereply(event, "❌ no login in progress.")
            return
        result = await _login_password(sender_id, " ".join(args))
        await _ereply(event, result, parse_mode="html")
        return

    if not _is_authorized(sender_id):
        return

    if cmd == "accounts":
        if not accounts:
            await _ereply(event, f"📭 no accounts. Use {PREFIX}login <name>")
            return
        lines = [f"**Accounts** ({len(accounts)})"]
        for name, acc in accounts.items():
            status = "🟢" if acc.started else "🔴"
            uid = acc.me.id if acc.me else "?"
            nrel = sum(len(t) for t in acc.relay_targets.values())
            mute = "🔇" if acc.is_muted else "🔊"
            lines.append(f"{status} `{name}` → id `{uid}` {mute} relays={nrel}")
        await _ereply(event, "\n".join(lines))
        return

    if cmd == "logout":
        if not args:
            await _ereply(event, f"Usage: {PREFIX}logout <name>")
            return
        name = args[0].strip().lower()
        acc = accounts.pop(name, None)
        if not acc:
            await _ereply(event, f"❌ no account named {name}")
            return
        try:
            await acc.relay_off_all()
        except Exception:
            pass
        try:
            await acc.stop()
        except Exception:
            pass
        data = _session_load()
        data.pop(name, None)
        _session_save(data)
        await _ereply(event, f"✅ logged out {name}")
        return

    if cmd == "join":
        if len(args) < 2:
            await _ereply(event, f"Usage: {PREFIX}join <account> <invite_link_or_username>")
            return
        name, link = args[0], args[1]
        acc = _account_by_name(name)
        if not acc or not acc.started:
            await _ereply(event, f"❌ account `{name}` not available")
            return
        try:
            chat = await acc.user.join_chat(link)
            try:
                await acc.user.get_entity(chat.id)
            except Exception:
                pass
            await _ereply(event, f"✅ `{name}` joined: {getattr(chat, 'title', chat.id)} (`{chat.id}`)")
        except Exception as e:
            err = str(e)
            if "USER_ALREADY_PARTICIPANT" in err.upper():
                await _ereply(event, f"ℹ️ `{name}` already a participant")
            elif "INVITE_REQUEST_SENT" in err.upper():
                await _ereply(event, "📩 join request sent")
            else:
                await _ereply(event, f"❌ join failed: {type(e).__name__}: {e}")
        return

    if cmd == "resolve":
        if len(args) < 2:
            await _ereply(event, f"Usage: {PREFIX}resolve <account> <chat_id>")
            return
        name, cid_s = args[0], args[1]
        acc = _account_by_name(name)
        if not acc or not acc.started:
            await _ereply(event, f"❌ account `{name}` not available")
            return
        try:
            cid = int(cid_s)
        except ValueError:
            await _ereply(event, "❌ chat_id must be numeric")
            return
        ok, err = await acc._resolve_entity(cid)
        await _ereply(event, f"✅ `{name}` resolved `{cid}`" if ok else f"❌ resolve failed: {err}")
        return

    if cmd == "relay":
        if len(args) < 2:
            await _ereply(event, f"Usage: {PREFIX}relay <account> <target1> [target2 ...]")
            return
        name = args[0]
        acc = _account_by_name(name)
        if not acc or not acc.started:
            await _ereply(event, f"❌ account `{name}` not available")
            return
        try:
            targets = [int(x) for x in args[1:]]
        except ValueError:
            await _ereply(event, "❌ targets must be numeric chat ids")
            return
        result = await acc.relay_on(event.chat_id, None, targets=targets)
        await _ereply(event, result, parse_mode="html")
        return

    if cmd in {"leave", "stop"}:
        any_left = False
        results = []
        for name, acc in accounts.items():
            if event.chat_id in acc.relay_targets:
                r = await acc.relay_off(event.chat_id)
                results.append(f"{name}: {r}")
                any_left = True
        await _ereply(event, "\n".join(results) if any_left else "ℹ️ no relay on this source")
        return

    if cmd == "leaveall":
        if not accounts:
            await _ereply(event, "ℹ️ no accounts")
            return
        results = [f"{name}: {await acc.relay_off_all()}" for name, acc in accounts.items()]
        await _ereply(event, "\n".join(results))
        return

    if cmd == "status":
        lines = ["🔥 **TOXIC RELAY**", "", f"Accounts: {len(accounts)}"]
        for name, acc in accounts.items():
            st = "🟢" if acc.started else "🔴"
            nrel = sum(len(t) for t in acc.relay_targets.values())
            lines.append(f"{st} `{name}` relays={nrel} {'🔇' if acc.is_muted else '🔊'}")
        lines.append(f"Output mode: {fx.get('output_mode', 'normal')}")
        lines.append(f"UltraLoud: {fx.get('ultra_loud', True)}")
        lines.append(f"MaxLoud: {fx.get('max_loud', True)}")
        lines.append(f"LowLatency: {fx.get('low_latency', True)}")
        lines.append(f"SUDO users: {len(sudo_users)}")
        await _ereply(event, "\n".join(lines))
        return

    if cmd in {"start", "panel", "admin", "help"}:
        await _ereply(event, menu(), parse_mode="html")
        return

    if cmd in {"fx", "panel"}:
        await _ereply(event, _fx_panel_text(), buttons=_fx_panel(), parse_mode="html")
        return

    if cmd in {"screen", "screenshare"}:
        if not accounts:
            await _ereply(event, f"📭 no accounts. Use {PREFIX}login <name>")
            return
        acc = _account_by_name(args[0]) if args else next(iter(accounts.values()))
        if not acc or not acc.started:
            await _ereply(event, "❌ account not available")
            return
        try:
            ok, err = await screenshare_start(event.chat_id, acc)
        except Exception as e:
            ok, err = False, f"{type(e).__name__}: {e}"
        await _ereply(event, ("🖥️ <b>SCREEN SHARE ON</b>" if ok else f"❌ screen share failed: {err}"), parse_mode="html")
        return

    if cmd in {"screenoff", "stopscreen"}:
        try:
            ok, err = await screenshare_stop(event.chat_id)
        except Exception as e:
            ok, err = False, f"{type(e).__name__}: {e}"
        await _ereply(event, ("🛑 <b>SCREEN SHARE OFF</b>" if ok else "ℹ️ screen share not running"), parse_mode="html")
        return

    if cmd in {"volume", "gain", "loudness", "bass", "treble"}:
        if not args:
            await _ereply(event, f"Usage: {PREFIX}{cmd} <value>")
            return
        try:
            value = float(args[0])
        except ValueError:
            await _ereply(event, "❌ must be a number")
            return
        lo, hi, _ = LIMITS[cmd]
        value = max(lo, min(hi, value))
        fx[cmd] = value
        await _ereply(event, f"✅ {cmd.upper()} = {fx[cmd]:g} (max {LIMITS[cmd][1]:g})")
        return

    if cmd == "voiceboost":
        if args and args[0].lower() in {"on", "off"}:
            fx["voiceboost"] = args[0].lower()
            await _ereply(event, f"✅ VOICEBOOST {fx['voiceboost']}")
        else:
            await _ereply(event, f"Usage: {PREFIX}voiceboost on/off")
        return

    if cmd == "voice":
        if not args:
            presets = ", ".join(VOICE_PRESETS.keys())
            await _ereply(event, 
                f"🎭 <b>Voice Presets</b>\n\nCurrent: <b>{fx.get('voice_preset', 'off')}</b>\n"
                f"Presets: {presets}, off",
                parse_mode="html",
            )
            return
        pname = args[0].lower()
        if pname == "off":
            fx["voice_preset"] = "off"
            fx["pitch_semitones"] = 0.0
            await _ereply(event, "✅ voice preset = off")
            return
        if pname not in VOICE_PRESETS:
            await _ereply(event, f"❌ unknown preset. Available: {', '.join(VOICE_PRESETS.keys())}")
            return
        p = VOICE_PRESETS[pname]
        fx["voice_preset"] = pname
        fx["pitch_semitones"] = float(p.get("pitch", 0))
        fx["bass"] = float(p.get("bass", fx["bass"]))
        fx["treble"] = float(p.get("treble", fx["treble"]))
        if p.get("ringmod"):
            fx["glitch"] = "ringmod"
            fx["glitch_intensity"] = 15000
        if p.get("echo"):
            fx["echo"] = "on"
            fx["echo_delay"] = 8000
            fx["echo_decay"] = 0.4
        await _ereply(event, f"🎭 Voice preset = <b>{pname}</b>", parse_mode="html")
        return

    if cmd == "pitch":
        if not args:
            await _ereply(event, f"Usage: {PREFIX}pitch <-12..12>")
            return
        try:
            v = float(args[0])
        except ValueError:
            await _ereply(event, "❌ numeric")
            return
        v = max(-12.0, min(12.0, v))
        fx["pitch_semitones"] = round(v, 2)
        await _ereply(event, f"✅ pitch = {fx['pitch_semitones']:+g} semitones")
        return

    if cmd == "tgain":
        if len(args) < 3:
            await _ereply(event, f"Usage: {PREFIX}tgain <account> <target> <0.0-3.0>")
            return
        name, target_s, g_s = args[0], args[1], args[2]
        acc = _account_by_name(name)
        if not acc or not acc.started:
            await _ereply(event, f"❌ account `{name}` not available")
            return
        try:
            target = int(target_s)
            gain = float(g_s)
        except ValueError:
            await _ereply(event, "❌ target numeric, gain float")
            return
        ok = acc.set_target_gain(event.chat_id, target, gain)
        if ok:
            await _ereply(event, f"✅ {name} → target `{target}` gain = **{gain:.2f}**")
        else:
            await _ereply(event, f"❌ target `{target}` not in relay for this source")
        return

    if cmd == "echo":
        if not args:
            await _ereply(event, 
                f"🌀 <b>Echo</b>\nState: <b>{fx['echo']}</b>\n"
                f"Delay: <b>{fx['echo_delay']} ms</b>\nDecay: <b>{fx['echo_decay']:.2f}</b>",
                parse_mode="html",
            )
            return
        action = args[0].lower()
        if action == "on":
            fx["echo"] = "on"
            await _ereply(event, "✅ echo ON")
        elif action == "off":
            fx["echo"] = "off"
            await _ereply(event, "✅ echo OFF")
        elif action == "delay" and len(args) >= 2:
            try:
                v = max(50, min(50000, int(float(args[1]))))
                fx["echo_delay"] = v
                await _ereply(event, f"✅ echo delay = {v} ms")
            except ValueError:
                await _ereply(event, "❌ delay numeric")
        elif action == "decay" and len(args) >= 2:
            try:
                v = max(0.0, min(5.0, float(args[1])))
                fx["echo_decay"] = round(v, 2)
                await _ereply(event, f"✅ echo decay = {fx['echo_decay']}")
            except ValueError:
                await _ereply(event, "❌ decay numeric")
        else:
            await _ereply(event, f"Usage: {PREFIX}echo on|off|delay <ms>|decay <v>")
        return

    if cmd == "reverb":
        if not args:
            await _ereply(event, 
                f"🏛️ <b>Reverb</b>\nState: <b>{fx['reverb']}</b>\n"
                f"Room: <b>{fx['reverb_room']}/50000</b>\nDamp: <b>{fx['reverb_damp']:.2f}</b>",
                parse_mode="html",
            )
            return
        action = args[0].lower()
        if action == "on":
            fx["reverb"] = "on"
            await _ereply(event, "✅ reverb ON")
        elif action == "off":
            fx["reverb"] = "off"
            await _ereply(event, "✅ reverb OFF")
        elif action == "room" and len(args) >= 2:
            try:
                v = max(0, min(50000, int(float(args[1]))))
                fx["reverb_room"] = v
                await _ereply(event, f"✅ reverb room = {v}/50000")
            except ValueError:
                await _ereply(event, "❌ room 0-50000")
        elif action == "damp" and len(args) >= 2:
            try:
                v = max(0.0, min(5.0, float(args[1])))
                fx["reverb_damp"] = round(v, 2)
                await _ereply(event, f"✅ reverb damp = {fx['reverb_damp']}")
            except ValueError:
                await _ereply(event, "❌ damp numeric")
        else:
            await _ereply(event, f"Usage: {PREFIX}reverb on|off|room <0-50000>|damp <0-5>")
        return

    if cmd == "glitch":
        if not args:
            await _ereply(event, 
                f"⚡ <b>Glitch Mode</b>\nState: <b>{fx.get('glitch', 'off')}</b>\n"
                f"Intensity: <b>{fx.get('glitch_intensity', 0)}/50000</b>\n"
                f"Rate: <b>{fx.get('glitch_rate', 0)}/50000</b>",
                parse_mode="html",
            )
            return
        action = args[0].lower()
        modes = {"off", "stutter", "bitcrush", "pitch", "ringmod", "distort", "random"}
        if action in modes:
            fx["glitch"] = action
            await _ereply(event, f"✅ glitch = {action}")
        elif action == "intensity" and len(args) >= 2:
            try:
                v = max(0, min(50000, int(float(args[1]))))
                fx["glitch_intensity"] = v
                await _ereply(event, f"✅ glitch intensity = {v}/50000")
            except ValueError:
                await _ereply(event, "❌ intensity 0-50000")
        elif action == "rate" and len(args) >= 2:
            try:
                v = max(0, min(50000, int(float(args[1]))))
                fx["glitch_rate"] = v
                await _ereply(event, f"✅ glitch rate = {v}/50000")
            except ValueError:
                await _ereply(event, "❌ rate 0-50000")
        else:
            await _ereply(event, f"Usage: {PREFIX}glitch off|stutter|bitcrush|pitch|ringmod|distort|random|intensity <0-50000>|rate <0-50000>")
        return

    if cmd == "shadow":
        if len(args) < 2:
            await _ereply(event, f"Usage: {PREFIX}shadow <account> <target>")
            return
        name, target_s = args[0], args[1]
        acc = _account_by_name(name)
        if not acc or not acc.started:
            await _ereply(event, f"❌ account `{name}` not available")
            return
        try:
            target = int(target_s)
        except ValueError:
            await _ereply(event, "❌ target numeric")
            return
        result = await acc.shadow_join(target)
        await _ereply(event, result)
        return

    if cmd == "mute":
        if args:
            acc = _account_by_name(args[0])
            if acc:
                acc.is_muted = True
                await _ereply(event, f"🔇 {args[0]} muted (audio continues)")
                return
        for a in accounts.values():
            a.is_muted = True
        await _ereply(event, f"🔇 all muted ({len(accounts)}) — audio continues")
        return

    if cmd == "unmute":
        if args:
            acc = _account_by_name(args[0])
            if acc:
                acc.is_muted = False
                await _ereply(event, f"🔊 {args[0]} unmuted")
                return
        for a in accounts.values():
            a.is_muted = False
        await _ereply(event, f"🔊 all unmuted ({len(accounts)})")
        return

    if cmd in {"sudoadd", "sudodel", "sudolist"}:
        if sender_id != OWNER_ID:
            await _ereply(event, "❌ owner only")
            return
        if cmd == "sudolist":
            users = "\n".join(f"• <code>{u}</code>" for u in sorted(sudo_users))
            await _ereply(event, "👑 <b>SUDO</b>\n\n" + (users or "none"), parse_mode="html")
            return
        if not args or not args[0].lstrip("-").isdigit():
            await _ereply(event, f"Usage: {PREFIX}{cmd} <user_id>")
            return
        uid = int(args[0])
        if uid == OWNER_ID:
            await _ereply(event, "owner already has access")
            return
        if cmd == "sudoadd":
            sudo_users.add(uid)
            _sudo_save()
            await _ereply(event, f"✅ sudo added: `{uid}`")
        else:
            sudo_users.discard(uid)
            _sudo_save()
            await _ereply(event, f"✅ sudo removed: `{uid}`")
        return

    if cmd in {"db", "dbstatus", "status"}:
        ok = _mongo_ok()
        backend = "MongoDB" if ok else ("file (JSON)" if not MONGO_URL else "file (Mongo unreachable)")
        lines = [
            "🗄️ <b>STORAGE</b>",
            f"Backend: <b>{backend}</b>",
            f"Mongo URL: <code>{'set' if MONGO_URL else 'not set'}</code>",
            f"DB name: <code>{MONGO_DB_NAME}</code>",
            f"Accounts in memory: <b>{len(accounts)}</b>",
            f"Sessions file: <code>{SESSIONS_FILE}</code>",
            f"Limit bypass: <b>{'ON' if LIMIT_BYPASS else 'OFF'}</b>",
            f"Volume max: <b>{FX_HARD_CAP:g}</b> · Gain max: <b>±{GAIN_MAX/GAIN_DB_SCALE:g} dB</b>",
        ]
        await _ereply(event, "\n".join(lines), parse_mode="html")
        return

    await _ereply(event, menu(), parse_mode="html")


def menu():
    return _ui_main_text()


# ============================================================
# MAIN — CRASH-PROOF
# ============================================================

async def _health_server():
    """Tiny HTTP health endpoint for Railway / uptime checks (uses $PORT)."""
    port = (os.getenv("PORT") or "8080").strip()
    if not port.isdigit():
        port = "8080"
    port_i = int(port)

    async def _handle(reader, writer):
        try:
            await asyncio.wait_for(reader.read(2048), timeout=5)
        except Exception:
            pass
        body = b"OK"
        resp = (
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: text/plain\r\n"
            b"Content-Length: " + str(len(body)).encode() + b"\r\n"
            b"Connection: close\r\n\r\n" + body
        )
        try:
            writer.write(resp)
            await writer.drain()
        except Exception:
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    try:
        srv = await asyncio.start_server(_handle, "0.0.0.0", port_i)
        print(f"🩺 health server listening on :{port_i}", flush=True)
        async with srv:
            await srv.serve_forever()
    except Exception as e:
        print(f"⚠️ health server failed: {type(e).__name__}: {e}", flush=True)


async def _bot_connection_watchdog():
    """If the Telegram connection silently dies, exit so the platform restarts us."""
    fails = 0
    while True:
        await asyncio.sleep(60)
        try:
            if bot is None or not bot.is_connected():
                raise ConnectionError("client not connected")
            await asyncio.wait_for(bot.get_me(), timeout=25)
            fails = 0
        except asyncio.CancelledError:
            raise
        except Exception as e:
            fails += 1
            print(f"⚠️ bot ping failed ({fails}/3): {type(e).__name__}: {e}", flush=True)
            if fails >= 3:
                print("💥 bot connection dead — exiting so Railway restarts it", flush=True)
                raise SystemExit(1)


async def _load_accounts_bg():
    """Load saved userbot sessions in the background (never blocks bot startup)."""
    try:
        data = await asyncio.to_thread(_session_load)
    except Exception as e:
        print(f"⚠️ session load failed: {type(e).__name__}: {e}", flush=True)
        return
    print(f"📦 sessions in storage: {len(data)}", flush=True)
    for name, session_str in data.items():
        if not session_str:
            continue
        acc = None
        try:
            print(f"▶️ loading account {name} ...", flush=True)
            acc = Account(name, session_str)
            await asyncio.wait_for(acc.start(), timeout=120)
            if not acc.handler_registered:
                acc.call.on_update(
                    tg_filters.stream_frame(Direction.INCOMING, Device.MICROPHONE)
                )(_make_frame_handler(acc))
                acc.handler_registered = True
            accounts[name] = acc
            print(f"✅ loaded account: {name}", flush=True)
        except Exception as e:
            print(f"⚠️ failed to load {name}: {type(e).__name__}: {e}", flush=True)
            accounts.pop(name, None)
            if acc is not None:
                try:
                    await acc.stop()
                except Exception:
                    pass


async def main():
    global bot, watchdog_task

    print("🚀 Starting TOXIC RELAY bot...", flush=True)

    try:
        mongo_ok = await asyncio.to_thread(_mongo_ok)
    except Exception as e:
        mongo_ok = False
        print(f"⚠️ mongo check failed: {type(e).__name__}: {e}", flush=True)
    print(
        f"🗄️ storage: {'MongoDB ' + MONGO_DB_NAME if mongo_ok else 'local JSON file'}"
        f" · limit_bypass={'ON' if LIMIT_BYPASS else 'OFF'}"
        f" · vol_max={FX_HARD_CAP:g}",
        flush=True,
    )

    asyncio.create_task(_health_server())
    await asyncio.sleep(0)   # let the health server bind before anything slow

    try:
        await asyncio.to_thread(_sudo_load)
    except Exception as e:
        print(f"⚠️ sudo load failed: {type(e).__name__}: {e}", flush=True)

    # quick network diagnostic (so the log shows whether Telegram is reachable)
    try:
        infos = await asyncio.wait_for(
            asyncio.get_running_loop().getaddrinfo("api.telegram.org", 443), timeout=10
        )
        print(f"🌐 DNS api.telegram.org -> {len(infos)} addr", flush=True)
    except Exception as e:
        print(f"⚠️ DNS api.telegram.org failed: {type(e).__name__}: {e}", flush=True)

    # ---- start the bot FIRST (userbot accounts load afterwards in background) ----
    last_err = None
    for attempt in range(1, 4):
        b = None
        try:
            print(f"🤖 bot connect attempt {attempt}/3 ...", flush=True)
            b = TelegramClient(StringSession(), API_ID, API_HASH)
            await asyncio.wait_for(b.start(bot_token=BOT_TOKEN), timeout=60)
            bot = b
            last_err = None
            break
        except Exception as e:
            last_err = e
            print(f"💥 bot start attempt {attempt} failed: {type(e).__name__}: {e}", flush=True)
            if b is not None:
                try:
                    await asyncio.wait_for(b.disconnect(), timeout=5)
                except Exception:
                    pass
            await asyncio.sleep(3)

    if last_err is not None:
        print(f"💥 bot start failed: {type(last_err).__name__}: {last_err}", flush=True)
        raise SystemExit(1)

    print("✅ bot connected to Telegram", flush=True)

    try:
        from telethon.tl.functions.bots import SetBotCommandsRequest
        from telethon.tl.types import BotCommandScopeDefault
        # slash command list is intentionally EMPTY — sab kuch UI buttons se hota hai
        await asyncio.wait_for(bot(SetBotCommandsRequest(
            scope=BotCommandScopeDefault(), lang_code="",
            commands=[],
        )), timeout=20)
    except Exception as e:
        print(f"⚠️ set commands failed: {type(e).__name__}: {e}", flush=True)

    @bot.on(events.NewMessage(pattern="^" + re.escape(PREFIX)))
    async def _on_cmd(event):
        try:
            await controller(event)
        except Exception as e:
            print(f"❌ _on_cmd err: {type(e).__name__}: {e}", flush=True)

    @bot.on(events.NewMessage(func=lambda e: bool(e.raw_text) and not e.raw_text.startswith(PREFIX)))
    async def _on_nav(event):
        try:
            await nav_handler(event)
        except Exception as e:
            print(f"❌ _on_nav err: {type(e).__name__}: {e}", flush=True)

    @bot.on(events.CallbackQuery())
    async def _on_cb(event):
        try:
            await fx_callback(event)
        except Exception as e:
            print(f"❌ _on_cb err: {type(e).__name__}: {e}", flush=True)

    try:
        @bot.on(events.ChatAction())
        async def _on_chat_action(event):
            try:
                if not (event.user_added or event.created):
                    return
                me = await bot.get_me()
                if me.id in list(event.user_ids or []):
                    # Initial menu also uses the persistent bottom reply keyboard.
                    class _ChatStartEvent:
                        chat_id = event.chat_id
                        sender_id = me.id
                        client = bot
                        async def reply(self, message, **kwargs):
                            return await bot.send_message(event.chat_id, message, **kwargs)
                    await _ereply(_ChatStartEvent(), _ui_main_text(),
                                  parse_mode="html", buttons=_ui_main_kb())
            except Exception as e:
                print(f"❌ _on_chat_action err: {type(e).__name__}: {e}", flush=True)
    except Exception:
        pass

    if watchdog_task is None:
        watchdog_task = asyncio.create_task(_relay_watchdog())
        print("🐕 watchdog started", flush=True)

    try:
        _ss_load_bg()
    except Exception:
        pass

    print(f"🟢 Bot ready! Accounts: {len(accounts)}", flush=True)

    # userbot sessions load in the background — the bot is already responsive
    asyncio.create_task(_load_accounts_bg())
    asyncio.create_task(_bot_connection_watchdog())

    try:
        await bot.run_until_disconnected()
    except Exception as e:
        print(f"💥 bot disconnected: {type(e).__name__}: {e}", flush=True)
        raise SystemExit(1)
    print("⚠️ bot run loop ended (disconnected)", flush=True)
    raise SystemExit(1)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("👋 shutting down...", flush=True)
    except Exception as e:
        print(f"💥 fatal: {type(e).__name__}: {e}", flush=True)
        import traceback
        traceback.print_exc()