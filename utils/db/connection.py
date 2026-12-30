import sqlite3
import os
import json
import time
import datetime
import random
import sys

from config import Config

DB_PATH = Config.DB_PATH


DEFINITIONS_PATH = Config.DEFINITIONS_PATH


PLAYER_DATA_DIR = Config.PLAYER_DATA_DIR


BACKUP_DIR = getattr(Config, 'BACKUP_DIR', os.path.join(PLAYER_DATA_DIR, 'backups'))


BACKUP_INTERVAL_SECONDS = getattr(Config, 'BACKUP_INTERVAL_SECONDS', 86400)


MAX_ROLLING_BACKUPS = getattr(Config, 'MAX_ROLLING_BACKUPS', 4)


LEADERBOARD_JSON_PATH = os.path.join(PLAYER_DATA_DIR, 'leaderboard.json')


MINION_NAMES = ["Kevin", "Stuart", "Bob", "Dave", "Jerry", "Carl", "Mel", "Otto", "Tim", "Mark", "Phil", "Paul", "Donny", "Ken", "Mike"]


ALL_TARGET_UNLOCK_IDS = set(range(4101, 4106)) | set(range(4201, 4217)) | {
    3113, 1000009345, 1000010729, 1000010970, 1000011021, 1000011117,
    1000011349, 1000011652, 1000011700, 1000011706, 1000012546,
    1000012942, 1000012966, 1000012972, 1000012978, 1000012984,
    1000021206, 1000021207, 1000021208, 1000021209, 1000021210,
    1000021211, 1000021212, 1000021213, 1000021214, 1000021215,
    1000021216, 1000021217, 1000021218, 1000021219, 1000021220, 1000021221
}


def get_db_connection():
    conn = sqlite3.connect(Config.DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def primary_uid(uid_str):
    """Returns only the first UID from a potentially comma-separated UID string."""
    if not uid_str:
        return ""
    return str(uid_str).split(",")[0].strip()


def resolve_master_uid(user_id, conn=None):
    """
    Finds the exact 'uid' string (might be a comma-separated list) 
    in the database that contains the given user_id.
    """
    if not user_id:
        return None
        
    local_conn = False
    if conn is None:
        conn = get_db_connection()
        local_conn = True
        
    user_id_str = str(user_id).strip()
    
    # 1. Exact match
    row = conn.execute("SELECT uid FROM players WHERE uid = ?", (user_id_str,)).fetchone()
    if row:
        if local_conn: conn.close()
        return row['uid']

    # 2. If client sent a comma-separated UID list, use its first UID
    first_uid = primary_uid(user_id_str)
    if first_uid and first_uid != user_id_str:
        row = conn.execute("SELECT uid FROM players WHERE uid = ?", (first_uid,)).fetchone()
        if row:
            if local_conn: conn.close()
            return row['uid']
        user_id_str = first_uid
        
    # 3. Check social identity column for uids list (consolidated accounts)
    search_row = conn.execute(
        "SELECT uid FROM players WHERE DISCORD LIKE ?",
        (f'%"uids":%"{user_id_str}"%',),
    ).fetchone()
    if search_row:
        res = search_row['uid']
        if local_conn: conn.close()
        return res

    # 4. Check for id as fallback in social identity
    search_row = conn.execute(
        "SELECT uid FROM players WHERE DISCORD LIKE ?",
        (f'%"id": "{user_id_str}"%',),
    ).fetchone()
    if search_row:
        res = search_row['uid']
        if local_conn: conn.close()
        return res

    if local_conn: conn.close()
    return None


def extract_id(val):
    """Safely extracts integer ID from int, str, or dict."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return int(val)
    if isinstance(val, str) and val.isdigit():
        return int(val)
    if isinstance(val, dict):
        for k in ("ID", "id", "defID", "Definition", "ReferencedDefinitionID"):
            nested = val.get(k)
            if nested is not None and not isinstance(nested, bool):
                if isinstance(nested, (int, float)):
                    return int(nested)
                if isinstance(nested, str) and nested.isdigit():
                    return int(nested)
    return None


def get_level_from_xp(xp, xp_needed_list):
    level = 0
    for threshold in xp_needed_list:
        if xp >= threshold:
            level += 1
        else:
            break
    return level


def random_minion_name():
    return random.choice(MINION_NAMES)


def resolve_display_name(user_id, name="", custom_name="", discord_username=""):
    """Single source of truth for player display names across chat, shop, and bot."""
    d_name = (discord_username or "").strip()
    if d_name:
        return d_name
    c_name = (custom_name or "").strip()
    if c_name:
        return c_name
    p_name = (name or "").strip()
    if p_name:
        return p_name
    uid_str = str(user_id or "").strip()
    if uid_str.startswith("discord_"):
        return uid_str[len("discord_"):]
    return f"Minion {uid_str[-4:]}" if uid_str else "Minion"



def init_db():
    conn = get_db_connection()
    conn.execute('''
        CREATE TABLE IF NOT EXISTS players (
            uid TEXT PRIMARY KEY,
            version INTEGER,
            nextId INTEGER,
            villainQueue TEXT,
            inventory TEXT,
            pendingTransactions TEXT,
            unlocks TEXT,
            purchasedSales TEXT,
            triggers TEXT,
            lastLevelUpTime INTEGER,
            lastGameStartTime INTEGER,
            firstGameStartTime INTEGER,
            lastPlayedTime INTEGER,
            totalGameplayDurationSinceLastLevelUp INTEGER,
            totalAccumulatedGameplayDuration INTEGER,
            targetExpansionID INTEGER,
            timezoneOffset INTEGER,
            country TEXT,
            completedOrders INTEGER,
            highestFtueLevel INTEGER,
            socialRewards TEXT,
            mtxPurchaseTracking TEXT,
            completedQuestsTotal INTEGER,
            currentItemCount INTEGER,
            PlatformStoreTransactionIDs TEXT,
            helpTipsTrackingData TEXT,
            
            name TEXT,
            PlayerLevel INTEGER,
            xp INTEGER,
            DISCORD TEXT,
            discord_username TEXT,
            discord_avatar TEXT,
            
            password TEXT,
            custom_avatar TEXT,
            custom_name TEXT,
            
            last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS tse_teams (
            team_id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id INTEGER NOT NULL,
            order_progress TEXT DEFAULT '[]',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS tse_members (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            team_id INTEGER NOT NULL,
            user_id TEXT NOT NULL,
            reward_claimed INTEGER DEFAULT 0,
            FOREIGN KEY (team_id) REFERENCES tse_teams(team_id),
            UNIQUE(team_id, user_id)
        )
    ''')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS tse_invitations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id INTEGER NOT NULL,
            team_id INTEGER NOT NULL,
            inviter_uid TEXT NOT NULL,
            invitee_uid TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (team_id) REFERENCES tse_teams(team_id)
        )
    ''')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS global_chat (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            message TEXT NOT NULL,
            timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS tse_party_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id INTEGER NOT NULL,
            team_id INTEGER NOT NULL,
            host_uid TEXT NOT NULL,
            host_name TEXT DEFAULT '',
            message TEXT DEFAULT '',
            discord_message_id TEXT DEFAULT '',
            status TEXT DEFAULT 'open',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (team_id) REFERENCES tse_teams(team_id)
        )
    ''')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS marketplace_listings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            seller_uid TEXT NOT NULL,
            item_def_id INTEGER NOT NULL,
            quantity INTEGER NOT NULL,
            price INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            buyer_uid TEXT,
            created_at INTEGER NOT NULL,
            sold_at INTEGER,
            auto_sell_at INTEGER,
            collected INTEGER DEFAULT 0
        )
    ''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_market_status_created ON marketplace_listings(status, created_at)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_market_seller ON marketplace_listings(seller_uid, status)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_market_item ON marketplace_listings(item_def_id, status)')
    conn.commit()
    
    # Try to add columns for existing databases
    try:
        conn.execute("ALTER TABLE players ADD COLUMN password TEXT")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE players ADD COLUMN custom_avatar TEXT")
    except sqlite3.OperationalError:    
        pass    
    try:    
        conn.execute("ALTER TABLE players ADD COLUMN custom_name TEXT")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE players ADD COLUMN christmas_event_active INTEGER DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE players ADD COLUMN limited_buildings_unlocked INTEGER DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE players ADD COLUMN holiday_offer_active INTEGER DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE players ADD COLUMN devices TEXT DEFAULT '[]'")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE players ADD COLUMN active_device_key TEXT DEFAULT ''")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE players ADD COLUMN active_session_ts INTEGER DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE players ADD COLUMN active_session_info TEXT DEFAULT ''")
    except sqlite3.OperationalError:
        pass

    # Drop redundant legacy columns (ID duplicates uid, Time_played duplicates totalAccumulatedGameplayDuration,
    # FACEBOOK/GOOGLE_PLAY are unused since Discord is the sole linked identity).
    existing_cols = {r[1] for r in conn.execute("PRAGMA table_info(players)").fetchall()}
    for redundant_col in ("ID", "Time_played", "FACEBOOK", "GOOGLE_PLAY"):
        if redundant_col in existing_cols:
            try:
                conn.execute(f"ALTER TABLE players DROP COLUMN {redundant_col}")
                print(f"[DB] Dropped redundant column players.{redundant_col}", flush=True)
            except sqlite3.OperationalError as e:
                print(f"[DB] Could not drop column players.{redundant_col}: {e}", flush=True)

    conn.commit()
    conn.close()

    # Check and perform rolling backup if due (skipped when running test suites)
    is_testing = os.environ.get('TESTING') == 'True' or (len(sys.argv) > 0 and 'test' in os.path.basename(sys.argv[0]).lower())
    if not is_testing:
        try:
            from utils.db.backups import perform_rolling_backup
            perform_rolling_backup()
        except Exception as e:
            print(f"[DB BACKUP] Initial backup check error: {e}", flush=True)
