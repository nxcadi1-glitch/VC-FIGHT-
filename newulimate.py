"""
TOXIC RELAY v2.0 — VOICE PRO  (merged bot)

Do bots ek ho gaye:
  * ye bot  : button UI, bottom keyboard, MongoDB sessions, screenshare, startup guard
  * v9 PRO  : clean + loud voice engine (EQ / auto-loudness / compressor / limiter)
              aur per-account MUTE BYPASS
              (speaker track · auto-unmute · relay via helper · account hide)

Sab kuch BUTTONS se chalta hai — koi slash command yaad karne ki zaroorat nahi.
"""
import asyncio
import io
from typing import Dict, List, Optional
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

try:
    from scipy.signal import lfilter, sosfilt
    SCIPY_OK = True
except ImportError:          # engine still runs, just without EQ / clarity filters
    SCIPY_OK = False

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


# ---- UI: bottom reply keyboard + inline button menus (NO slash commands) ----
NAV_BUTTONS = [
    [("🚀 HELP / MENU",)],
    [("🟢 VC JOIN",), ("🔴 VC LEAVE",)],
    [("🖥️ SCREEN SHARE",), ("🌓 SCREEN OFF",)],
    [("🎵 MUSIC MODE",), ("⚔️ FIGHT MODE",)],
    [("🔥 HOT MODE",), ("✨ CLEAR LOUD",)],
    [("🔇 MUTE",), ("🔊 UNMUTE",)],
    [("👤 ACCOUNTS",), ("📊 STATUS",)],
    [("🎚️ VOICE ENGINE",)],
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
    "accounts": "accounts",
    "status": "status",
    "voice engine": "panel", "control panel": "panel", "panel": "panel", "control": "panel",
}

# (chat_id, user_id) -> {"kind": "vjoin"|"addname"|"addphone"|"addotp"|"add2fa", ...}
ui_pending = {}


def _kb_button(label):
    from telethon.tl import types as _tl
    txt = fstr(label)
    try:
        return _tl.KeyboardButton(txt, _tl.ButtonTypeDefault())
    except Exception:
        try:
            return _tl.KeyboardButton(txt)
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
    """Reply with fancy font + bottom keyboard attached (unless inline buttons are used)."""
    try:
        text = fancy_html(text)
    except Exception:
        pass
    if "buttons" not in kw:
        try:
            kw["buttons"] = _main_keyboard()
        except Exception:
            pass
    return await event.reply(text, **kw)


def _nav_key(raw):
    t = _de_fancy(raw or "").lower()
    t = re.sub(r"[^a-z0-9]+", " ", t).strip()
    return _NAV_MAP.get(t)


def _apply_preset(kind):
    """Keyboard mode buttons (MUSIC / FIGHT / HOT / CLEAR) -> voice preset."""
    global voice_mode
    voice_mode = kind if kind in MODE_PRESET else "normal"
    apply_voice_preset(MODE_PRESET.get(kind, "max"))
    _save_voice()


# ============================================================
# BUTTON UI — main menu / accounts / login / controls
# ============================================================

def _btn(label, data):
    return Button.inline(fstr(label), data.encode())


def _cancel_row(data="ui:cancel"):
    return [_btn("❌ CANCEL", data)]


def _ui_main_text():
    relays = sum(len(t) for acc in accounts.values() for t in acc.relay_targets.values())
    vc = voice_cfg
    return (
        "🎙️ <b>TOXIC RELAY — VOICE PRO</b>\n\n"
        f"👤 Accounts: <b>{len(accounts)}</b>   🎧 Relays: <b>{relays}</b>\n"
        f"🎵 Mode: <b>{voice_mode.upper()}</b>   🔊 Loudness: <b>{vc['volume']}%</b>"
        f"   🤖 Auto-Loud: <b>{vc['agc']}/5</b>\n\n"
        "Neeche ke buttons se sab kuch control hota hai — koi command type karne ki zaroorat nahi.\n\n"
        "🎚 <b>VOICE ENGINE</b> — awaaz ki clarity aur loudness.\n"
        "🛡 <b>MUTE BYPASS</b> — group mute kare to bhi awaaz chalti rahegi."
    )


def _ui_main_kb():
    return [
        [_btn("🎙️ VC JOIN", "ui:vjoin"), _btn("🔴 VC LEAVE", "ui:vleave")],
        [_btn("🖥️ SCREEN SHARE", "ui:screen"), _btn("🌓 SCREEN OFF", "ui:screenoff")],
        [_btn("🎵 MUSIC", "ui:mode:music"), _btn("⚔️ FIGHT", "ui:mode:fight")],
        [_btn("🔥 HOT", "ui:mode:hot"), _btn("✨ CLEAR", "ui:mode:clear")],
        [_btn("🔇 MUTE", "ui:mute"), _btn("🔊 UNMUTE", "ui:unmute")],
        [_btn("👤 ACCOUNTS", "ui:accounts"), _btn("🛡 MUTE BYPASS", "ui:bp")],
        [_btn("🎚 VOICE ENGINE", "ui:voice"), _btn("📊 STATUS", "ui:status")],
        [_btn("🔄 REFRESH", "ui:menu")],
    ]


def _ui_status_text():
    lines = ["📊 <b>STATUS</b>", "", f"👤 Accounts: <b>{len(accounts)}</b>"]
    for name, acc in accounts.items():
        st = "🟢" if acc.started else "🔴"
        nrel = sum(len(t) for t in acc.relay_targets.values())
        lines.append(
            f"{st} <code>{name}</code> · relays {nrel} "
            f"{'🔇 paused' if acc.is_muted else '🔊 on'} · 🛡 {acc.bypass_label()}"
        )
    vc = voice_cfg
    lines.append("")
    lines.append(f"🎵 Mode: <b>{voice_mode}</b> · Preset: <b>{voice_preset}</b>")
    lines.append(f"🔊 Loudness: <b>{vc['volume']}%</b> · 🤖 Auto-Loud: <b>{vc['agc']}/5</b> · "
                 f"🎙 Clarity: <b>{vc['clarity']} dB</b>")
    lines.append(f"📈 Compressor: <b>{vc['compress']}</b> · 🛡 Limiter: "
                 f"<b>{'ON' if vc.get('limiter') else 'OFF'}</b> · "
                 f"🧠 DSP: <b>{'full (scipy)' if SCIPY_OK else 'basic'}</b>")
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
    rows.append([_btn("🛡 MUTE BYPASS", "ui:bp")])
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
        f"Audio: <b>{'🔇 paused' if acc.is_muted else '🔊 on'}</b>\n"
        f"🛡 Mute Bypass: <b>{acc.bypass_label()}</b>"
    )


def _ui_account_kb(name):
    return [
        [_btn("🎙️ VC JOIN", f"ui:vjoin:{name}"), _btn("🖥️ SCREEN SHARE", f"ui:screen:{name}")],
        [_btn("🛡 MUTE BYPASS", f"ui:bp:{name}"), _btn("🔊 TOGGLE MUTE", f"ui:mtoggle:{name}")],
        [_btn("🚪 LOGOUT", f"ui:logout:{name}")],
        [_btn("⬅️ ACCOUNTS", "ui:accounts")],
    ]


# ---- 🛡 MUTE BYPASS screens (per account) ----

def _bp_text(acc):
    h = acc.helper_acc()
    if h is not None:
        relay_txt = f"🔁 <b>{h.name}</b> (online)"
    elif acc.helper:
        relay_txt = f"🔁 <b>{acc.helper}</b> (offline)"
    else:
        relay_txt = "🚫 off"
    muted_txt = "🚫 <b>muted by group</b>" if acc.server_muted else "✅ not muted"
    return (
        f"🛡 <b>MUTE BYPASS</b> · <code>{acc.name}</code>\n\n"
        f"📶 Group mute: {muted_txt}\n"
        f"🕵️ Account hide: <b>{'ON' if acc.hide else 'OFF'}</b>\n"
        f"🔀 Speaker track: <b>{'ON' if acc.bypass else 'OFF'}</b>\n"
        f"🛡 Auto-Unmute: <b>{'ON' if acc.guard else 'OFF'}</b>  (hits: {acc.guard_hits})\n"
        f"🔁 Relay via: {relay_txt}\n"
        f"📤 Frames sent through bypass: <b>{acc.bypass_frames}</b>\n\n"
        "🕵️ <b>Account hide</b> — target group me account <b>anonymous admin</b> ban jata hai, "
        "naam ki jagah GROUP dikhta hai. Account ko us group me admin hona chahiye.\n"
        "🔀 <b>Speaker track</b> — audio SPEAKER (screen-share) track se jata hai, "
        "group ka mic-mute is par lagta hi nahi.\n"
        "🛡 <b>Auto-Unmute</b> — group mute kare to khud ko wapas unmute kar leta hai "
        "(Manage Video Chats right chahiye).\n"
        "🔁 <b>Relay via</b> — is account ki audio kisi doosre account (helper) se nikalti hai. "
        "Helper ko target group me member hona chahiye."
    )


def _bp_kb(acc):
    h = acc.helper_acc()
    rows = [
        [_btn(f"🕵️ Account hide: {'ON' if acc.hide else 'OFF'}", f"ui:bpt:{acc.name}:hide")],
        [_btn(f"🔀 Speaker track: {'ON' if acc.bypass else 'OFF'}", f"ui:bpt:{acc.name}:speaker")],
        [_btn(f"🛡 Auto-Unmute: {'ON' if acc.guard else 'OFF'}", f"ui:bpt:{acc.name}:guard")],
        [_btn(f"🔁 Relay via: {h.name if h else 'off'}", f"ui:bpt:{acc.name}:helper")],
    ]
    if acc.hide:
        rows.append([_btn("🕵️ Apply hide now", f"ui:bpa:{acc.name}")])
    rows.append([_btn("⬅️ Back", f"ui:acc:{acc.name}")])
    return rows


def _bp_pick_kb():
    rows = []
    for name, acc in accounts.items():
        mark = "🛡" if (acc.bypass or acc.guard or acc.helper or acc.hide) else "•"
        rows.append([_btn(f"{mark} {name}", f"ui:bpm:{name}")])
    rows.append([_btn("⬅️ MENU", "ui:menu")])
    return rows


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
            "music": "🎵 MUSIC MODE — Bass Boost preset",
            "fight": "⚔️ FIGHT MODE — Extreme preset",
            "hot": "🔥 HOT MODE — MAX VOICE preset",
            "clear": "✨ CLEAR LOUD — Clear Voice preset",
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

    if act == "fx" or act == "voice":
        page = arg if arg in VOICE_PAGES else "voice"
        await show(_voice_panel_text(page), _voice_panel(page))
        return

    if act == "vp":
        page = arg if arg in VOICE_PAGES else "voice"
        await show(_voice_panel_text(page), _voice_panel(page))
        return

    if act == "vx":
        # arg = "<key>:<+10|-10>"
        key, page = "", "voice"
        try:
            key, delta = arg.split(":", 1)
            if key in VOICE_LIMITS:
                vadj(key, delta)
                lo, hi, step, unit, label = VOICE_LIMITS[key]
                page = "voice"
                for pg, (_t, keys) in VOICE_PAGES.items():
                    if key in keys:
                        page = pg
                        break
        except Exception:
            pass
        await show(_voice_panel_text(page), _voice_panel(page))
        return

    if act == "vt":
        if arg == "limiter":
            voice_cfg["limiter"] = not bool(voice_cfg.get("limiter", True))
            _save_voice()
        await show(_voice_panel_text("voice"), _voice_panel("voice"))
        return

    if act == "vpresets":
        await show(_voice_presets_text(), _voice_presets_kb())
        return

    if act == "vpr":
        kind = arg if arg in VOICE_PRESETS else "max"
        apply_voice_preset(kind)
        await show(_voice_panel_text("voice"), _voice_panel("voice"), toast=f"preset {kind}")
        return

    # ---------------- 🛡 MUTE BYPASS ----------------
    if act == "bp":
        acc = _account_by_name(arg) if arg else None
        if acc is None and len(accounts) == 1:
            acc = next(iter(accounts.values()))
        if acc is not None:
            await show(_bp_text(acc), _bp_kb(acc))
            return
        if not accounts:
            await show("📭 Koi account login nahi hai.\n\n➕ ADD ACCOUNT dabao.",
                       [[_btn("➕ ADD ACCOUNT", "ui:acc_add")], [_btn("⬅️ MENU", "ui:menu")]])
            return
        await show("🛡 <b>MUTE BYPASS</b>\n\nAccount choose karo:", _bp_pick_kb())
        return

    if act == "bpm":
        acc = _account_by_name(arg)
        if not acc:
            await show(_ui_accounts_text(), _ui_accounts_kb(), toast="not found")
            return
        await show(_bp_text(acc), _bp_kb(acc))
        return

    if act == "bpt":
        name, _, field = arg.partition(":")
        acc = _account_by_name(name)
        if not acc:
            await show(_ui_accounts_text(), _ui_accounts_kb(), toast="not found")
            return
        if field == "hide":
            acc.hide = not acc.hide
        elif field == "speaker":
            acc.bypass = not acc.bypass
        elif field == "guard":
            acc.guard = not acc.guard
        elif field == "helper":
            others = [n for n in accounts if n != name]
            cur = acc.helper
            if not others:
                acc.helper = None
            elif cur is None or cur not in others:
                acc.helper = others[0]
            else:
                idx = others.index(cur)
                acc.helper = others[idx + 1] if idx + 1 < len(others) else None
            if acc.helper:
                await _sync_helper(acc)
            else:
                acc.relay_via.clear()
        _save_bypass()
        await show(_bp_text(acc), _bp_kb(acc), toast=f"{field} updated")
        return

    if act == "bpa":
        acc = _account_by_name(arg)
        if not acc:
            await show(_ui_accounts_text(), _ui_accounts_kb(), toast="not found")
            return
        note = await _apply_hide_all(acc)
        await show(_bp_text(acc) + "\n\n" + note, _bp_kb(acc), toast="hide applied")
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
        await _ereply(event, _voice_panel_text("voice"), buttons=_voice_panel("voice"),
                      parse_mode="html")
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
            "music": "🎵 <b>MUSIC MODE — Bass Boost preset</b>",
            "fight": "⚔️ <b>FIGHT MODE — Extreme preset</b>",
            "hot": "🔥 <b>HOT MODE — MAX VOICE preset</b>",
            "clear": "✨ <b>CLEAR LOUD — Clear Voice preset</b>",
        }[act] + "\n\n🎚 Voice Engine button se fine-tune kar sakte ho."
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

# ============================================================
# AUDIO — VOICE ENGINE (PRO)
#   Chain: mix -> EQ/clarity -> denoise -> auto-loudness -> compressor
#          -> volume -> drive -> echo -> reverb -> width -> limiter
#   Clean, loud, aur pause ke baad awaaz kabhi dabti nahi.
# ============================================================

SAMPLE_RATE = 48000
CHANNELS = 2
MAX_TARGET_GAIN = float(os.getenv("MAX_TARGET_GAIN", "8"))

# name -> (min, max, step, unit, label)
VOICE_LIMITS = {
    "volume": (0, 1000, 10, "%", "🔊 Loudness"),
    "agc": (0, 5, 1, "", "🤖 Auto Loudness"),
    "clarity": (0, 10, 1, " dB", "🎙 Clarity"),
    "denoise": (0, 3, 1, "", "🧹 Denoise"),
    "compress": (0, 5, 1, "", "📈 Compressor"),
    "bass": (0, 15, 1, " dB", "🎸 Bass"),
    "treble": (0, 15, 1, " dB", "✨ Treble"),
    "echo": (0, 100, 5, "%", "🔁 Echo"),
    "echo_delay": (20, 2000, 20, " ms", "⏱ Echo delay"),
    "reverb": (0, 100, 5, "%", "🏛 Reverb"),
    "overdrive": (0, 100, 5, "%", "🔥 Overdrive"),
    "width": (-100, 100, 10, "", "↔️ Stereo width"),
}

VOICE_DEFAULTS = {
    "volume": 1000,     # % loudness (1000 = maximum)
    "agc": 5,           # Auto Loudness 0..5 (quiet voice ko upar uthata hai)
    "clarity": 6,       # dB presence boost + mud cut + rumble filter
    "denoise": 0,       # 0 off .. 3 strong (0 = voice kabhi drop nahi hoti)
    "compress": 5,      # 0 off .. 5 strongest
    "bass": 2,          # dB
    "treble": 4,        # dB
    "limiter": True,    # clean peak limiter (loud pe bhi crackle nahi)
    "echo": 0,          # 0-100
    "echo_delay": 120,  # ms
    "reverb": 0,        # 0-100
    "overdrive": 0,     # 0-100
    "width": 0,         # -100..100
}

# one-tap presets: name -> (label, values)
VOICE_PRESETS = {
    "clear": ("🎙 Clear Voice", {"volume": 700, "agc": 5, "clarity": 6, "denoise": 0, "compress": 4,
                                  "bass": 0, "treble": 3, "echo": 0, "reverb": 0, "overdrive": 0, "width": 0}),
    "loud": ("🔊 Loud", {"volume": 1000, "agc": 5, "clarity": 6, "denoise": 0, "compress": 5,
                          "bass": 3, "treble": 4, "echo": 0, "reverb": 0, "overdrive": 20, "width": 0}),
    "extreme": ("🔥 Extreme", {"volume": 1000, "agc": 5, "clarity": 7, "denoise": 0, "compress": 5,
                                "bass": 3, "treble": 5, "echo": 0, "reverb": 0, "overdrive": 60, "width": 0}),
    "max": ("🚀 MAX VOICE", {"volume": 1000, "agc": 5, "clarity": 6, "denoise": 0, "compress": 5,
                             "bass": 2, "treble": 4, "echo": 0, "reverb": 0, "overdrive": 0, "width": 0}),
    "bass": ("🎸 Bass Boost", {"volume": 850, "agc": 5, "clarity": 4, "denoise": 0, "compress": 4,
                                "bass": 10, "treble": 1, "echo": 0, "reverb": 0, "overdrive": 0, "width": 0}),
    "hall": ("🏛 Echo Hall", {"volume": 800, "agc": 5, "clarity": 4, "denoise": 0, "compress": 4,
                               "bass": 1, "treble": 1, "echo": 25, "echo_delay": 180, "reverb": 35,
                               "overdrive": 0, "width": 40}),
    "flat": ("♻️ Flat / Reset", dict(VOICE_DEFAULTS, volume=100, agc=0, clarity=0, denoise=0,
                                      compress=0, bass=0, treble=0)),
}

# bottom-keyboard mode button -> preset
MODE_PRESET = {"music": "bass", "fight": "extreme", "hot": "max", "clear": "clear"}

# Voice Engine panel pages: page -> (title, [setting keys])
VOICE_PAGES = {
    "voice": ("🎙 Voice", ["volume", "agc", "clarity", "denoise", "compress"]),
    "tone": ("🎼 Tone", ["bass", "treble", "width"]),
    "fx": ("🌀 Effects", ["echo", "echo_delay", "reverb", "overdrive"]),
}

voice_cfg: dict = dict(VOICE_DEFAULTS)
voice_mode: str = "normal"      # normal / music / fight / hot / clear
voice_preset: str = "max"       # last preset applied


def clamp(value, low, high):
    return max(low, min(high, value))


def bar(v, lo, hi, n=10):
    if hi <= lo:
        return "▱" * n
    f = max(0, min(n, round((v - lo) / (hi - lo) * n)))
    return "▰" * f + "▱" * (n - f)


def _save_voice():
    try:
        _state_save("voice_settings", {"cfg": dict(voice_cfg), "mode": voice_mode,
                                       "preset": voice_preset})
    except Exception:
        pass


def _load_voice():
    """Restore saved voice settings (MongoDB) — called once at startup."""
    global voice_mode, voice_preset
    try:
        d = _state_load("voice_settings")
    except Exception:
        d = None
    if not isinstance(d, dict):
        return
    cfg = d.get("cfg")
    if isinstance(cfg, dict):
        for k, v in cfg.items():
            if k in VOICE_LIMITS:
                try:
                    lo, hi = VOICE_LIMITS[k][0], VOICE_LIMITS[k][1]
                    voice_cfg[k] = max(lo, min(hi, int(v)))
                except Exception:
                    pass
            elif k == "limiter":
                voice_cfg["limiter"] = bool(v)
    voice_mode = d.get("mode") or "normal"
    voice_preset = d.get("preset") or "max"


def apply_voice_preset(kind):
    """Ek preset live engine pe lagao aur yaad rakho."""
    global voice_preset
    if kind not in VOICE_PRESETS:
        kind = "max"
    values = dict(VOICE_DEFAULTS)
    values.update(VOICE_PRESETS[kind][1])
    voice_cfg.update(values)
    voice_preset = kind
    _save_voice()


def vadj(key, delta):
    """Ek voice setting ko delta se badlo (limit ke andar)."""
    lo, hi, step, unit, label = VOICE_LIMITS[key]
    cur = int(voice_cfg.get(key, lo))
    voice_cfg[key] = int(max(lo, min(hi, cur + int(delta))))
    _save_voice()
    return voice_cfg[key]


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
# VOICE ENGINE — DSP  (Audio Forwarder v9 PRO)
# ============================================================

# ==================== DSP HELPERS ====================
def _db(x: float) -> float:
    return 20.0 * math.log10(max(x, 1e-9))


def biquad_sos(kind: str, f0: float, gain_db: float = 0.0, q: float = 0.707, sr: int = SAMPLE_RATE):
    """RBJ audio-EQ-cookbook biquad -> one SOS row [b0 b1 b2 1 a1 a2]."""
    f0 = min(max(f0, 10.0), sr * 0.45)
    a_lin = 10 ** (gain_db / 40.0)
    w0 = 2 * math.pi * f0 / sr
    cs, sn = math.cos(w0), math.sin(w0)
    alpha = sn / (2 * q)
    if kind == "peak":
        b0, b1, b2 = 1 + alpha * a_lin, -2 * cs, 1 - alpha * a_lin
        a0, a1, a2 = 1 + alpha / a_lin, -2 * cs, 1 - alpha / a_lin
    elif kind == "lowshelf":
        s = 2 * math.sqrt(a_lin) * alpha
        b0 = a_lin * ((a_lin + 1) - (a_lin - 1) * cs + s)
        b1 = 2 * a_lin * ((a_lin - 1) - (a_lin + 1) * cs)
        b2 = a_lin * ((a_lin + 1) - (a_lin - 1) * cs - s)
        a0 = (a_lin + 1) + (a_lin - 1) * cs + s
        a1 = -2 * ((a_lin - 1) + (a_lin + 1) * cs)
        a2 = (a_lin + 1) + (a_lin - 1) * cs - s
    elif kind == "highshelf":
        s = 2 * math.sqrt(a_lin) * alpha
        b0 = a_lin * ((a_lin + 1) + (a_lin - 1) * cs + s)
        b1 = -2 * a_lin * ((a_lin - 1) + (a_lin + 1) * cs)
        b2 = a_lin * ((a_lin + 1) + (a_lin - 1) * cs - s)
        a0 = (a_lin + 1) - (a_lin - 1) * cs + s
        a1 = 2 * ((a_lin - 1) - (a_lin + 1) * cs)
        a2 = (a_lin + 1) - (a_lin - 1) * cs - s
    elif kind == "highpass":
        b0, b1, b2 = (1 + cs) / 2, -(1 + cs), (1 + cs) / 2
        a0, a1, a2 = 1 + alpha, -2 * cs, 1 - alpha
    else:
        raise ValueError(kind)
    return [b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]


def ramp(prev: float, new: float, n: int) -> np.ndarray:
    """Smooth gain change across a frame -> no clicks."""
    if abs(new - prev) < 1e-4:
        return np.full((n, 1), new, dtype=np.float32)
    return np.linspace(prev, new, n, dtype=np.float32).reshape(-1, 1)


class RingDelay:
    """Vectorised feedback delay line (echo / reverb comb)."""

    def __init__(self, n_samples: int, ch: int, damp: float = 0.0):
        self.n = max(1, int(n_samples))
        self.buf = np.zeros((self.n, ch), dtype=np.float32)
        self.i = 0
        self.damp = damp
        self.zi = np.zeros((1, ch), dtype=np.float32)

    def process(self, x: np.ndarray, feedback: float) -> np.ndarray:
        out = np.empty_like(x)
        pos, total = 0, len(x)
        while pos < total:
            m = min(total - pos, self.n - self.i)
            d = self.buf[self.i:self.i + m]
            if self.damp > 0 and SCIPY_OK:
                d, self.zi = lfilter([1 - self.damp], [1, -self.damp], d, axis=0, zi=self.zi)
            y = x[pos:pos + m] + d * feedback
            np.clip(y, -40000, 40000, out=y)
            self.buf[self.i:self.i + m] = y
            out[pos:pos + m] = y
            self.i = (self.i + m) % self.n
            pos += m
        return out


class VoiceProcessor:
    """
    Stateful pipeline - one instance per account stream.
    Order: mix -> EQ/clarity -> denoise -> auto-loudness -> compress -> volume -> drive -> echo/reverb -> width -> limiter
    """

    COMB_MS = (29.7, 37.1, 41.1, 43.7)

    def __init__(self, cfg: Dict):
        self.cfg = cfg
        self.ch = CHANNELS
        self._reset_state()

    def _reset_state(self):
        self._eq_sig = None
        self._sos = None
        self._zi = None
        self.gate_gain = 1.0
        self.comp_gain = 1.0
        self.agc_p = None
        self.agc_db = 0.0
        self.lim_gain = 1.0
        self.vol_prev = None
        self.echo_line: Optional[RingDelay] = None
        self.echo_len = 0
        self.combs: List[RingDelay] = []

    # ---------- helpers ----------
    def _eq(self, x: np.ndarray, c: Dict) -> np.ndarray:
        if not SCIPY_OK:
            return x
        sig = (c["clarity"], c["bass"], c["treble"], x.shape[1])
        if sig != self._eq_sig:
            rows = []
            if c["clarity"] > 0 or c["denoise"] > 0:
                rows.append(biquad_sos("highpass", 85, q=0.707))
            if c["clarity"] > 0:
                rows.append(biquad_sos("peak", 260, -min(c["clarity"] * 0.5, 4), q=1.0))   # mud cut
                rows.append(biquad_sos("peak", 3200, c["clarity"], q=0.9))                 # presence
                rows.append(biquad_sos("highshelf", 7500, c["clarity"] * 0.4, q=0.7))      # air
            if c["bass"] > 0:
                rows.append(biquad_sos("lowshelf", 110, c["bass"], q=0.7))
            if c["treble"] > 0:
                rows.append(biquad_sos("highshelf", 4500, c["treble"], q=0.7))
            self._sos = np.array(rows, dtype=np.float64) if rows else None
            self._zi = np.zeros((len(rows), 2, x.shape[1])) if rows else None
            self._eq_sig = sig
        if self._sos is None:
            return x
        y, self._zi = sosfilt(self._sos, x.astype(np.float64), axis=0, zi=self._zi)
        return y.astype(np.float32)

    def _gate(self, x: np.ndarray, level: int) -> np.ndarray:
        thr = (None, -58.0, -50.0, -42.0)[level]
        if thr is None:
            self.gate_gain = 1.0
            return x
        rms = float(np.sqrt(np.mean(np.square(x)))) / 32768.0
        # floor 0.85 instead of 0.12: the gate only trims hiss, it never swallows the end of a word
        target = 1.0 if _db(rms) > thr else 0.85
        prev = self.gate_gain
        new = prev + (target - prev) * (0.95 if target > prev else 0.10)   # open instantly, close slow
        self.gate_gain = new
        return x * ramp(prev, new, len(x))

    def _agc(self, x: np.ndarray, level: int) -> np.ndarray:
        """Auto Loudness: lifts quiet voices to one steady strong level.
        ANTI-DAB: the boost is never cut below the incoming level and it snaps back on the
        first frame of every new sentence, so a pause can never make the voice go quiet."""
        if level <= 0:
            self.agc_db = 0.0
            self.agc_p = None
            return x
        target = (None, -20.0, -17.0, -14.0, -10.0, -6.0)[level]
        p = float(np.mean(np.square(x)))
        silent_before = self.agc_p is None or (10.0 * math.log10(max(self.agc_p, 1e-9)) - 90.31) <= -52.0
        # first frame after a pause: take the real level at once instead of easing up slowly
        self.agc_p = p if silent_before else 0.35 * self.agc_p + 0.65 * p
        rms_db = 10.0 * math.log10(max(self.agc_p, 1e-9)) - 90.31      # dBFS (20*log10(32768))
        prev_db = self.agc_db
        if rms_db > -52.0:                                              # speech present
            desired = max(0.0, min(36.0, target - rms_db))              # never below 0 dB = never quieter
            step = 0.45 if desired > prev_db else 0.25                  # fast up, quick down
            self.agc_db += (desired - prev_db) * step
        return x * ramp(10 ** (prev_db / 20.0), 10 ** (self.agc_db / 20.0), len(x))

    def _compress(self, x: np.ndarray, strength: int) -> np.ndarray:
        if strength <= 0:
            self.comp_gain = 1.0
            return x
        ratio = (1, 1.5, 2.0, 2.5, 3.0, 4.0)[strength]
        thr_db = -24.0 + strength * 2.0
        makeup_db = 3.4 * strength
        rms = float(np.sqrt(np.mean(np.square(x)))) / 32768.0
        lvl = _db(rms)
        red = (thr_db - lvl) * (1 - 1 / ratio) if lvl > thr_db else 0.0
        target = 10 ** ((red + makeup_db) / 20.0)
        prev = self.comp_gain
        # fast both ways: after a loud word the gain is back immediately (no 'dab' on the next one)
        new = prev + (target - prev) * 0.45
        self.comp_gain = new
        return x * ramp(prev, new, len(x))

    def _volume(self, x: np.ndarray, vol: int) -> np.ndarray:
        g = vol / 100.0
        prev = g if self.vol_prev is None else self.vol_prev
        self.vol_prev = g
        return x * ramp(prev, g, len(x))

    @staticmethod
    def _drive(x: np.ndarray, amount: int) -> np.ndarray:
        if amount <= 0:
            return x
        drive = 1.0 + amount / 5.0
        wet = np.tanh(x / 32768.0 * drive) / math.tanh(drive) * 32768.0
        mix = min(1.0, amount / 40.0)
        return x * (1 - mix) + wet * mix

    def _echo(self, x: np.ndarray, level: int, delay_ms: int) -> np.ndarray:
        if level <= 0:
            self.echo_line = None
            return x
        n = int(SAMPLE_RATE * delay_ms / 1000)
        if self.echo_line is None or self.echo_len != n or self.echo_line.buf.shape[1] != x.shape[1]:
            self.echo_line = RingDelay(n, x.shape[1])
            self.echo_len = n
        return self.echo_line.process(x, min(0.85, level / 100.0 * 0.85))

    def _reverb(self, x: np.ndarray, level: int) -> np.ndarray:
        if level <= 0:
            self.combs = []
            return x
        if not self.combs or self.combs[0].buf.shape[1] != x.shape[1]:
            self.combs = [RingDelay(SAMPLE_RATE * ms / 1000, x.shape[1], damp=0.35) for ms in self.COMB_MS]
        fb = 0.70 + 0.20 * level / 100.0
        wet = sum(c.process(x, fb) - x for c in self.combs) / len(self.combs)
        return x + wet * min(0.9, 0.25 + level / 130.0)

    @staticmethod
    def _width(x: np.ndarray, width: int) -> np.ndarray:
        if width == 0 or x.shape[1] != 2:
            return x
        mid = (x[:, 0] + x[:, 1]) * 0.5
        side = (x[:, 0] - x[:, 1]) * 0.5 * max(0.0, 1.0 + width / 100.0)
        return np.stack([mid + side, mid - side], axis=1)

    def _limit(self, x: np.ndarray, enabled: bool) -> np.ndarray:
        ceiling = 32700.0
        if enabled:
            peak = float(np.max(np.abs(x))) if len(x) else 0.0
            target = min(1.0, ceiling / peak) if peak > 0 else 1.0
            prev = self.lim_gain
            # clamp down at once, but come straight back up (no quiet tail after a loud word)
            new = target if target < prev else prev + (target - prev) * 0.45
            self.lim_gain = new
            x = x * ramp(prev, new, len(x))
        # soft knee catches any left-over overshoot - rounded, never harsh crackle
        knee = 30000.0
        a = np.abs(x)
        over = a > knee
        if np.any(over):
            span = 32760.0 - knee
            x = np.where(over, np.sign(x) * (knee + span * np.tanh((a - knee) / span)), x)
        return x

    # ---------- public ----------
    def process(self, mixed: np.ndarray, ch: int) -> np.ndarray:
        """mixed: float32 interleaved samples (int16 scale). Returns int16 interleaved bytes-ready array."""
        if ch != self.ch:
            self.ch = ch
            self._reset_state()
        c = self.cfg
        n = (len(mixed) // ch) * ch
        x = mixed[:n].reshape(-1, ch).astype(np.float32)
        if len(x) == 0:
            return mixed.astype(np.int16)

        x = self._eq(x, c)
        x = self._gate(x, int(c["denoise"]))
        x = self._agc(x, int(c["agc"]))
        x = self._compress(x, int(c["compress"]))
        x = self._volume(x, c["volume"])
        x = self._drive(x, c["overdrive"])
        x = self._echo(x, c["echo"], c["echo_delay"])
        x = self._reverb(x, c["reverb"])
        x = self._width(x, c["width"])
        x = self._limit(x, bool(c["limiter"]))
        return np.clip(x, -32768, 32767).astype(np.int16).reshape(-1)


def mix_frames(frames) -> Optional[np.ndarray]:
    """Sum every speaker (real mixing - no more /N volume drop)."""
    acc = None
    for f in frames:
        try:
            s = np.frombuffer(f.frame, dtype=np.int16).astype(np.float32)
        except Exception:
            continue
        if acc is None:
            acc = s
        elif len(s) == len(acc):
            acc += s
    return acc



def process_pcm(pcm: bytes, source: int) -> bytes:
    """Ek PCM frame voice engine se guzaaro (har account+source ka apna processor)."""
    if not pcm:
        return pcm
    try:
        usable = len(pcm) - (len(pcm) % 2)
        if usable == 0:
            return pcm
        samples = np.frombuffer(pcm[:usable], dtype=np.int16).astype(np.float32)
        if samples.size == 0:
            return pcm
        acc = _account_for_source(source)
        if acc is None:
            return pcm
        vp = acc.voice_procs.get(source)
        if vp is None:
            vp = VoiceProcessor(voice_cfg)
            acc.voice_procs[source] = vp
        vp.cfg = voice_cfg
        out = vp.process(samples, CHANNELS)
        return np.asarray(out, dtype=np.int16).tobytes()
    except Exception as e:
        print(f"⚠ process_pcm err: {type(e).__name__}: {e}", flush=True)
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
        self.relay_targets = {}      # source chat -> {target chat: gain}
        self.voice_procs = {}        # source chat -> VoiceProcessor
        self.relay_via = {}          # (source, target) -> helper account name
        self.is_muted = False
        self.started = False
        self.handler_registered = False
        self.me = None
        self.last_audio = b""
        # ---- 🛡 MUTE BYPASS (per account) ----
        self.bypass = False          # 🔀 speaker track
        self.guard = False           # 🛡 auto-unmute
        self.helper = None           # 🔁 relay via (doosre account ka naam)
        self.hide = False            # 🕵️ anonymous admin in target groups
        self.server_muted = False
        self.guard_hits = 0
        self.bypass_frames = 0
        self._mute_watch_done = False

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
        self._start_mute_watch()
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
        if self.helper:
            note = await _sync_helper(self)
            lines.append(f"🔁 {note}")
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
        for key in [k for k in self.relay_via if k[0] == source]:
            self.relay_via.pop(key, None)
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


    # ==================== 🛡 MUTE BYPASS ====================
    def helper_acc(self):
        """Jis account se hamari audio nikalti hai (relay helper), agar set + online ho."""
        if not self.helper:
            return None
        h = accounts.get(self.helper)
        if h is None or h is self or not h.started or h.call is None:
            return None
        return h

    def bypass_label(self):
        if self.helper:
            h = self.helper_acc()
            return f"🔁 {h.name}" if h else f"🔁 {self.helper} (offline)"
        if self.bypass:
            return "🔀 speaker"
        if self.guard:
            return "🛡 auto-unmute"
        if self.hide:
            return "🕵️ hide"
        return "off"

    def _start_mute_watch(self):
        """Group call participant updates -> pata chalta hai ki group ne hame mute kab kiya."""
        if self._mute_watch_done:
            return
        self._mute_watch_done = True
        try:
            from telethon.tl import types as _tt
        except Exception:
            return

        async def _on_raw(ev):
            try:
                if not isinstance(ev, _tt.UpdateGroupCallParticipants):
                    return
                me_id = self.me.id if self.me else 0
                if not me_id:
                    return
                for p in (getattr(ev, "participants", None) or []):
                    peer = getattr(p, "peer", None)
                    uid = getattr(peer, "user_id", None)
                    if uid is None or int(uid) != int(me_id):
                        continue
                    muted = bool(getattr(p, "muted", False))
                    was = self.server_muted
                    self.server_muted = muted
                    if muted and not was:
                        print(f"🔇 [{self.name}] group-muted — bypass={self.bypass_label()}", flush=True)
                        if self.guard:
                            asyncio.create_task(self.unmute_self())
                        if self.helper:
                            asyncio.create_task(_sync_helper(self))
                    return
            except Exception as e:
                print(f"⚠ [{self.name}] mute watch: {type(e).__name__}: {e}", flush=True)

        try:
            self.user.add_event_handler(_on_raw, events.Raw(_tt.UpdateGroupCallParticipants))
        except Exception as e:
            print(f"⚠ [{self.name}] mute watch not available: {e}", flush=True)

    async def unmute_self(self):
        """🛡 Auto-Unmute — jis group me 'Manage Video Chats' right ho, wahan khud ko unmute karo."""
        fn = getattr(self.call, "unmute", None)
        if fn is None:
            return False
        ok = False
        for cid in list(self.relay_targets.keys()):
            try:
                await asyncio.wait_for(fn(cid), timeout=10)
                ok = True
            except Exception as e:
                print(f"⚠ [{self.name}] unmute {cid}: {type(e).__name__}: {e}", flush=True)
        if ok:
            self.server_muted = False
            self.guard_hits += 1
            print(f"🛡 [{self.name}] auto-unmute ok (#{self.guard_hits})", flush=True)
        return ok

    async def apply_hide(self, target):
        """🕵️ Account hide — is account ko target group me ANONYMOUS admin bana do."""
        from telethon.tl.functions.channels import EditAdminRequest, GetParticipantRequest
        from telethon.tl.types import ChatAdminRights
        try:
            channel = await self.user.get_input_entity(target)
            me_in = await self.user.get_input_entity("me")
            rights = None
            try:
                res = await self.user(GetParticipantRequest(channel=channel, participant=me_in))
                part = getattr(res, "participant", None)
                rights = getattr(part, "admin_rights", None)
            except Exception:
                rights = None
            kw = {}
            if rights is not None:
                try:
                    kw = {k: v for k, v in rights.to_dict().items() if isinstance(v, bool)}
                except Exception:
                    kw = {}
            kw["anonymous"] = True
            kw.setdefault("manage_call", True)
            kw.setdefault("delete_messages", True)
            kw.setdefault("ban_users", True)
            kw.setdefault("invite_users", True)
            try:
                new_rights = ChatAdminRights(**kw)
            except TypeError:
                new_rights = ChatAdminRights(anonymous=True, manage_call=True)
            await self.user(EditAdminRequest(channel=channel, user_id=me_in,
                                             admin_rights=new_rights, rank=""))
            return True, "ok"
        except Exception as e:
            return False, f"{type(e).__name__}: {e}"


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
# 🛡 MUTE BYPASS — helpers / persistence
# ============================================================

bypass_settings: dict = {}


def _save_bypass():
    data = {}
    for name, acc in accounts.items():
        data[name] = {"hide": bool(acc.hide), "bypass": bool(acc.bypass),
                      "guard": bool(acc.guard), "helper": acc.helper}
    try:
        _state_save("bypass_settings", data)
    except Exception:
        pass


def _load_bypass():
    global bypass_settings
    try:
        d = _state_load("bypass_settings")
    except Exception:
        d = None
    bypass_settings = d if isinstance(d, dict) else {}


def _apply_bypass_settings(acc):
    d = bypass_settings.get(acc.name)
    if not isinstance(d, dict):
        return
    acc.hide = bool(d.get("hide", False))
    acc.bypass = bool(d.get("bypass", False))
    acc.guard = bool(d.get("guard", False))
    acc.helper = d.get("helper") or None


async def _apply_hide_all(acc):
    """Is account ke sabhi target groups me anonymous-admin hide lagao."""
    okc, fails = 0, []
    for source, tmap in list(acc.relay_targets.items()):
        for t in list(tmap):
            ok, msg = await acc.apply_hide(t)
            if ok:
                okc += 1
            else:
                fails.append(f"{t}: {msg[:70]}")
    if okc == 0 and not fails:
        return "ℹ️ Pehle kisi target pe VC JOIN karo, phir hide lagao."
    out = f"🕵️ Hidden in {okc} group(s)"
    if fails:
        out += "\n⚠ " + "\n".join(fails[:3])
    return out


async def _sync_helper(acc):
    """🔁 Relay via — helper account ko acc ke sab target calls me join karao."""
    h = acc.helper_acc()
    if h is None:
        acc.relay_via.clear()
        return "helper offline"
    params = AudioParameters(bitrate=96000, channels=CHANNELS)
    joined, failed = 0, 0
    for source, tmap in list(acc.relay_targets.items()):
        for t in list(tmap):
            try:
                ok, err = await h._resolve_entity(t)
                if not ok:
                    failed += 1
                    continue
                await h.call.play(t, MediaStream(ExternalMedia.AUDIO, params))
                acc.relay_via[(source, t)] = h.name
                joined += 1
            except Exception as e:
                failed += 1
                print(f"⚠ helper join {t}: {type(e).__name__}: {e}", flush=True)
    if joined:
        print(f"🔁 helper {h.name} carrying {acc.name}: {joined} target(s)", flush=True)
    return f"helper {h.name}: joined {joined}, failed {failed}"


# ============================================================
# FRAME HANDLER — NON-BLOCKING + CONTINUOUS
# ============================================================

def _track_device(sender):
    """🔀 Speaker track jab bypass ON ho (group mic-mute is par lagta hi nahi)."""
    spk = getattr(Device, "SPEAKER", None)
    if sender is not None and sender.bypass and spk is not None:
        return spk
    return Device.MICROPHONE


async def _safe_send(sender, target, audio, targets, device=None):
    device = device or Device.MICROPHONE
    try:
        await sender.call.send_frame(target, device, audio)
    except Exception as e:
        if device != Device.MICROPHONE:
            try:                              # purani library: speaker track nahi hai
                await sender.call.send_frame(target, Device.MICROPHONE, audio)
                return
            except Exception:
                pass
        msg = str(e).lower()
        if "not found" in msg or "invalid" in msg:
            targets.pop(target, None)
        else:
            print(f"[{sender.name}] send_frame({target}): {type(e).__name__}: {e}", flush=True)


def _sender_for(acc, source, target):
    """Target ka frame kaun bhejega — khud, ya 🔁 helper account."""
    vname = acc.relay_via.get((source, target))
    if vname:
        h = accounts.get(vname)
        if h is not None and h is not acc and h.started and h.call is not None:
            return h
    return acc


def _make_frame_handler(acc: Account):
    async def frame_handler(_, update: StreamFrames):
        try:
            source = update.chat_id
            targets = acc.relay_targets.get(source)
            if not targets:
                return
            if acc.is_muted:      # 🔇 MUTE = audio pause (UNMUTE se wapas chalu)
                return
            if not update.frames:
                return

            mixed_f = mix_frames(update.frames)
            if mixed_f is None or mixed_f.size == 0:
                return
            rms = float(np.sqrt(np.mean((mixed_f / 32768.0) ** 2)))
            if rms < 0.0005:      # silence -> kuch bhejne ki zaroorat nahi
                return
            mixed = np.clip(mixed_f, -32768, 32767).astype(np.int16)

            try:
                _ss_audio_feed(mixed.tobytes())
                loop = asyncio.get_event_loop()
                audio = await loop.run_in_executor(DSP_EXECUTOR, process_pcm,
                                                   mixed.tobytes(), source)
                acc.last_audio = audio

                for t, gain in list(targets.items()):
                    sender = _sender_for(acc, source, t)
                    dev = _track_device(sender)
                    out = audio
                    if abs(gain - 1.0) > 0.01:
                        arr = (np.frombuffer(audio, dtype=np.int16).astype(np.float32) * gain)
                        out = np.clip(arr, -32768, 32767).astype(np.int16).tobytes()
                    asyncio.create_task(_safe_send(sender, t, out, targets, dev))
                    if sender is not acc:
                        acc.bypass_frames += 1
            except Exception as exc:
                print(f"[{acc.name}] frame_handler: {type(exc).__name__}: {exc}", flush=True)

        except Exception as e:
            print(f"[{acc.name}] frame_handler FATAL: {type(e).__name__}: {e}", flush=True)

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
    _apply_bypass_settings(acc)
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
# VOICE ENGINE PANEL (buttons)
# ============================================================

def _voice_panel_text(page="voice", note=None):
    page = page if page in VOICE_PAGES else "voice"
    title, params = VOICE_PAGES[page]
    lines = [f"🎚 <b>VOICE ENGINE · {title}</b>", ""]
    if note:
        lines.append(note)
    for p in params:
        lo, hi, step, unit, label = VOICE_LIMITS[p]
        v = voice_cfg[p]
        lines.append(f"{label}   <b>{v}{unit}</b>\n{bar(v, lo, hi, 14)}")
    if page == "voice":
        on = bool(voice_cfg.get("limiter", True))
        lines.append(f"🛡 Limiter   <b>{'ON' if on else 'OFF'}</b>  (loud audio saaf rehti hai)")
    lines.append("")
    lines.append(f"🎵 Mode: <b>{voice_mode.upper()}</b> · Preset: <b>{voice_preset}</b>")
    lines.append("")
    lines.append("➖ ➕ se adjust karo — change turant sab accounts pe live lagta hai.")
    return "\n".join(lines)


def _voice_panel(page="voice"):
    page = page if page in VOICE_PAGES else "voice"
    rows = []
    for p in VOICE_PAGES[page][1]:
        lo, hi, step, unit, label = VOICE_LIMITS[p]
        v = voice_cfg[p]
        rows.append([
            _btn("➖", f"ui:vx:{p}:-{step}"),
            _btn(f"{label} · {v}{unit}", "ui:noop"),
            _btn("➕", f"ui:vx:{p}:+{step}"),
        ])
    if page == "voice":
        on = bool(voice_cfg.get("limiter", True))
        rows.append([_btn(f"🛡 Limiter: {'ON' if on else 'OFF'}", "ui:vt:limiter")])
    rows.append([_btn(t, f"ui:vp:{k}") for k, (t, _) in VOICE_PAGES.items()])
    rows.append([_btn("🎯 Presets", "ui:vpresets"), _btn("⬅️ MENU", "ui:menu")])
    return rows


def _voice_presets_text(note=None):
    lines = ["🎯 <b>VOICE PRESETS</b>", ""]
    if note:
        lines.append(note)
    for _k, (label, _v) in VOICE_PRESETS.items():
        lines.append(label)
    lines.append("")
    lines.append("Koi bhi preset dabao — sab accounts pe turant lag jayega.")
    return "\n".join(lines)


def _voice_presets_kb():
    keys = list(VOICE_PRESETS)
    btns = [_btn(VOICE_PRESETS[k][0], f"ui:vpr:{k}") for k in keys]
    rows = [btns[i:i + 2] for i in range(0, len(btns), 2)]
    rows.append([_btn("🎚 Voice Engine", "ui:voice"), _btn("⬅️ MENU", "ui:menu")])
    return rows


# ============================================================
# CALLBACK ROUTER
# ============================================================

async def fx_callback(event):
    """Callback router — har button (ui:...) ui_callback me jata hai."""
    try:
        if not _is_authorized(event.sender_id):
            await event.answer(fstr("⛔ not authorized"), alert=True)
            return
        raw = event.data.decode() if isinstance(event.data, bytes) else event.data
        if raw.startswith("ui:"):
            await ui_callback(event, raw)
            return
        await event.answer()
    except Exception as e:
        print(f"❌ callback err: {type(e).__name__}: {e}", flush=True)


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
            _apply_bypass_settings(acc)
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

    print("🚀 Starting TOXIC RELAY bot v2.0 (VOICE PRO)...", flush=True)

    try:
        mongo_ok = await asyncio.to_thread(_mongo_ok)
    except Exception as e:
        mongo_ok = False
        print(f"⚠️ mongo check failed: {type(e).__name__}: {e}", flush=True)
    print(
        f"🗄️ storage: {'MongoDB ' + MONGO_DB_NAME if mongo_ok else 'local JSON file'}"
        f" · dsp={'full' if SCIPY_OK else 'basic'}",
        flush=True,
    )

    asyncio.create_task(_health_server())
    await asyncio.sleep(0)   # let the health server bind before anything slow

    try:
        await asyncio.to_thread(_sudo_load)
    except Exception as e:
        print(f"⚠️ sudo load failed: {type(e).__name__}: {e}", flush=True)

    try:
        _load_voice()
        _load_bypass()
        print(f"🎚 voice engine: preset={voice_preset} mode={voice_mode} · "
              f"bypass accounts={len(bypass_settings)}", flush=True)
    except Exception as e:
        print(f"⚠️ settings load failed: {type(e).__name__}: {e}", flush=True)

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
                    await bot.send_message(
                        event.chat_id, fancy_html(_ui_main_text()),
                        parse_mode="html", buttons=_ui_main_kb()
                    )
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