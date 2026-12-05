import sqlite3
import os
import json
import time
import datetime
import threading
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
NOPROMOUSERS_PATH = Config.NOPROMOUSERS_PATH

def is_nopromo_user(user_id):
    """
    Checks if a user_id (or any ID in a comma-separated list) is in nopromousers.txt.
    Returns True if restricted, False otherwise.
    """
    if not user_id:
        return False
        
    if not os.path.exists(NOPROMOUSERS_PATH):
        return False
        
    try:
        with open(NOPROMOUSERS_PATH, 'r') as f:
            restricted_ids = [line.strip() for line in f if line.strip()]
            
        user_id_str = str(user_id)
        # Handle comma-separated list (from resolve_master_uid logic)
        for uid_part in user_id_str.split(','):
            if uid_part.strip() in restricted_ids:
                return True
                
        return False
    except Exception as e:
        print(f"[DB] Error reading nopromousers.txt: {e}")
        return False


def get_db_connection():
    conn = sqlite3.connect(Config.DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db_connection()
    conn.execute('''
        CREATE TABLE IF NOT EXISTS players (
            uid TEXT PRIMARY KEY,
            ID TEXT,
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
            Time_played INTEGER,
            DISCORD TEXT,
            discord_username TEXT,
            discord_avatar TEXT,
            FACEBOOK TEXT,
            GOOGLE_PLAY TEXT,
            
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
        
    conn.commit()
    conn.close()

    # Check and perform rolling backup if due (skipped when running test suites)
    is_testing = os.environ.get('TESTING') == 'True' or (len(sys.argv) > 0 and 'test' in os.path.basename(sys.argv[0]).lower())
    if not is_testing:
        try:
            perform_rolling_backup()
        except Exception as e:
            print(f"[DB BACKUP] Initial backup check error: {e}", flush=True)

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
        
    # 3. Check social identity columns for uids list (consolidated accounts)
    for col in ['DISCORD', 'FACEBOOK', 'GOOGLE_PLAY']:
        query = f"SELECT uid FROM players WHERE {col} LIKE ?"
        search_cursor = conn.execute(query, (f'%"uids":%"{user_id_str}"%',))
        search_row = search_cursor.fetchone()
        if search_row:
            res = search_row['uid']
            if local_conn: conn.close()
            return res

    # 4. Check for id as fallback in social identity
    for col in ['DISCORD', 'FACEBOOK', 'GOOGLE_PLAY']:
        query = f"SELECT uid FROM players WHERE {col} LIKE ?"
        search_cursor = conn.execute(query, (f'%"id": "{user_id_str}"%',))
        search_row = search_cursor.fetchone()
        if search_row:
            res = search_row['uid']
            if local_conn: conn.close()
            return res

    if local_conn: conn.close()
    return None

ALL_TARGET_UNLOCK_IDS = set(range(4101, 4106)) | set(range(4201, 4217)) | {
    3113, 1000009345, 1000010729, 1000010970, 1000011021, 1000011117,
    1000011349, 1000011652, 1000011700, 1000011706, 1000012546,
    1000012942, 1000012966, 1000012972, 1000012978, 1000012984,
    1000021206, 1000021207, 1000021208, 1000021209, 1000021210,
    1000021211, 1000021212, 1000021213, 1000021214, 1000021215,
    1000021216, 1000021217, 1000021218, 1000021219, 1000021220, 1000021221
}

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

def player_has_christmas_minion(uid):
    """
    Check if the player has received/unlocked the Christmas / Holiday minion (pack 8033/18033 or character 70009).
    Handles integers, strings, and full dictionary objects safely.
    """
    data = get_player_data(uid)
    if not data:
        return False
    
    target_ids = {8033, 18033, 70009}

    def matches_target(item):
        if item is None:
            return False
        # Direct check
        eid = extract_id(item)
        if eid in target_ids:
            return True
        if isinstance(item, dict):
            for k in ("ID", "id", "defID", "Definition", "ReferencedDefinitionID"):
                nested = item.get(k)
                if extract_id(nested) in target_ids:
                    return True
        return False
    
    # 1. Check purchased sales
    for s in data.get("purchasedSales", []):
        if matches_target(s):
            return True

    # 2. Check unlocks
    for u in data.get("unlocks", []):
        if matches_target(u):
            return True

    # 3. Check inventory
    for item in data.get("inventory", []):
        if matches_target(item):
            return True

    # 4. Check instances / items / villainQueue
    for key in ("instances", "items", "villainQueue"):
        for inst in data.get(key, []):
            if matches_target(inst):
                return True

    return False

def get_player_event_flags(uid):
    master_uid = resolve_master_uid(uid) or str(uid)
    conn = get_db_connection()
    row = conn.execute("SELECT christmas_event_active, limited_buildings_unlocked, holiday_offer_active FROM players WHERE uid = ?", (master_uid,)).fetchone()
    conn.close()
    if not row:
        return {"christmas_event_active": 0, "limited_buildings_unlocked": 0, "holiday_offer_active": 0}
    c_active = row["christmas_event_active"] if row["christmas_event_active"] is not None else 0
    h_active = row["holiday_offer_active"] if row["holiday_offer_active"] is not None else 0
    l_active = row["limited_buildings_unlocked"] if row["limited_buildings_unlocked"] is not None else 0
    return {
        "christmas_event_active": c_active,
        "limited_buildings_unlocked": l_active,
        "holiday_offer_active": h_active
    }

def set_player_event_flag(uid, flag_name, value):
    valid_flags = {"christmas_event_active", "limited_buildings_unlocked", "holiday_offer_active"}
    if flag_name not in valid_flags:
        return False
    master_uid = resolve_master_uid(uid) or str(uid)
    val_int = 1 if value else 0
    conn = get_db_connection()
    row = conn.execute("SELECT uid, unlocks FROM players WHERE uid = ?", (master_uid,)).fetchone()
    import time
    current_ts = int(time.time())
    
    if not row:
        conn.execute(f"INSERT INTO players (uid, {flag_name}, lastPlayedTime) VALUES (?, ?, ?)", (master_uid, val_int, current_ts))
    else:
        conn.execute(f"UPDATE players SET {flag_name} = ?, lastPlayedTime = ?, last_updated = CURRENT_TIMESTAMP WHERE uid = ?", (val_int, current_ts, master_uid))
        
        # When toggling limited_buildings_unlocked, immediately synchronize the unlocks column in DB
        if flag_name == "limited_buildings_unlocked":
            raw_unlocks = row["unlocks"]
            try:
                unlocks_list = json.loads(raw_unlocks) if raw_unlocks else []
            except Exception:
                unlocks_list = []
            if not isinstance(unlocks_list, list):
                unlocks_list = []

            if val_int == 1:
                existing_ids = set()
                for u in unlocks_list:
                    if isinstance(u, dict):
                        for k in ("defID", "ReferencedDefinitionID", "ID", "id"):
                            eid = extract_id(u.get(k))
                            if eid is not None:
                                existing_ids.add(eid)
                    else:
                        eid = extract_id(u)
                        if eid is not None:
                            existing_ids.add(eid)
                for u_id in ALL_TARGET_UNLOCK_IDS:
                    if u_id not in existing_ids:
                        unlocks_list.append({
                            "defID": u_id,
                            "quantity": 1,
                            "ReferencedDefinitionID": u_id,
                            "Quantity": 1,
                            "ID": u_id
                        })
            else:
                def is_target_unlock(u):
                    if isinstance(u, dict):
                        for k in ("defID", "ReferencedDefinitionID", "ID", "id"):
                            if extract_id(u.get(k)) in ALL_TARGET_UNLOCK_IDS:
                                return True
                        return False
                    return extract_id(u) in ALL_TARGET_UNLOCK_IDS
                unlocks_list = [u for u in unlocks_list if not is_target_unlock(u)]
            conn.execute("UPDATE players SET unlocks = ? WHERE uid = ?", (json.dumps(unlocks_list), master_uid))

    conn.commit()
    conn.close()
    return True


def get_tse_team_for_user(event_id, user_id):
    """Get a user's team for an event from DB. Returns (team_dict, reward_claimed) or (None, False)."""
    conn = get_db_connection()
    row = conn.execute('''
        SELECT t.team_id, t.event_id, t.order_progress, m.reward_claimed
        FROM tse_teams t
        JOIN tse_members m ON t.team_id = m.team_id
        WHERE t.event_id = ? AND m.user_id = ?
    ''', (event_id, str(user_id))).fetchone()
    
    if not row:
        conn.close()
        return None, False
    
    team_id = row['team_id']
    order_progress = json.loads(row['order_progress'] or '[]')
    reward_claimed = bool(row['reward_claimed'])
    
    # Get all members
    members = conn.execute('SELECT user_id FROM tse_members WHERE team_id = ?', (team_id,)).fetchall()
    conn.close()
    
    member_list = []
    for m in members:
        mid = m['user_id']
        member_list.append({
            "id": mid, "externalId": mid, "userId": mid,
            "type": 1,
            "secret": "mock", "sessionKey": "mock",
            "iconUrl": f"{Config.SECONDARY_URL}/api/{mid}/icon.png"
        })
    
    team = {
        "id": team_id,
        "socialEventId": event_id,
        "members": member_list,
        "orderProgress": order_progress
    }
    return team, reward_claimed

def create_tse_team_for_user(event_id, user_id):
    """Create a new team for a user. Returns (team_dict, False)."""
    conn = get_db_connection()
    cursor = conn.execute(
        'INSERT INTO tse_teams (event_id, order_progress) VALUES (?, ?)',
        (event_id, '[]')
    )
    team_id = cursor.lastrowid
    conn.execute(
        'INSERT INTO tse_members (team_id, user_id) VALUES (?, ?)',
        (team_id, str(user_id))
    )
    conn.commit()
    conn.close()
    
    team = {
        "id": team_id,
        "socialEventId": event_id,
        "members": [
            {"id": str(user_id), "externalId": str(user_id), "userId": str(user_id),
             "type": 1,
             "secret": "mock", "sessionKey": "mock",
             "iconUrl": f"{Config.SECONDARY_URL}/api/{user_id}/icon.png"}
        ],
        "orderProgress": []
    }
    return team, False

def save_tse_order_progress(team_id, order_progress):
    """Save order progress to DB."""
    conn = get_db_connection()
    conn.execute('UPDATE tse_teams SET order_progress = ? WHERE team_id = ?',
                 (json.dumps(order_progress), team_id))
    conn.commit()
    conn.close()

def claim_tse_reward(team_id, user_id):
    """Mark reward as claimed for a user on a team. Returns True if newly claimed, False if already claimed."""
    conn = get_db_connection()
    row = conn.execute('SELECT reward_claimed FROM tse_members WHERE team_id = ? AND user_id = ?',
                       (team_id, str(user_id))).fetchone()
    if not row:
        conn.close()
        return False
    if row['reward_claimed']:
        conn.close()
        return False  # Already claimed
    conn.execute('UPDATE tse_members SET reward_claimed = 1 WHERE team_id = ? AND user_id = ?',
                 (team_id, str(user_id)))
    conn.commit()
    conn.close()
    return True

def get_tse_team_by_id(team_id):
    """Get team info by ID."""
    conn = get_db_connection()
    row = conn.execute('SELECT * FROM tse_teams WHERE team_id = ?', (team_id,)).fetchone()
    if not row:
        conn.close()
        return None
    
    event_id = row['event_id']
    order_progress = json.loads(row['order_progress'] or '[]')
    
    members = conn.execute('SELECT user_id FROM tse_members WHERE team_id = ?', (team_id,)).fetchall()
    conn.close()
    
    member_list = []
    for m in members:
        mid = m['user_id']
        member_list.append({
            "id": mid, "externalId": mid, "userId": mid,
            "type": 1,
            "secret": "mock", "sessionKey": "mock",
            "iconUrl": f"{Config.SECONDARY_URL}/api/{mid}/icon.png"
        })
    
    return {
        "id": team_id,
        "socialEventId": event_id,
        "members": member_list,
        "orderProgress": order_progress
    }

def join_tse_team(team_id, user_id):
    """Add a user to a team."""
    conn = get_db_connection()
    # Check if team is full (max 4 members usually)
    count = conn.execute('SELECT COUNT(*) FROM tse_members WHERE team_id = ?', (team_id,)).fetchone()[0]
    if count >= 4:
        conn.close()
        return False, "TEAM_FULL"
    
    try:
        conn.execute('INSERT INTO tse_members (team_id, user_id) VALUES (?, ?)', (team_id, str(user_id)))
        # Also remove any invitations for this user to this team
        conn.execute('DELETE FROM tse_invitations WHERE team_id = ? AND invitee_uid = ?', (team_id, str(user_id)))
        new_count = conn.execute('SELECT COUNT(*) FROM tse_members WHERE team_id = ?', (team_id,)).fetchone()[0]
        if new_count >= 4:
            conn.execute("UPDATE tse_party_requests SET status = 'full' WHERE team_id = ? AND status = 'open'", (team_id,))
        conn.commit()
    except sqlite3.IntegrityError:
        pass # Already a member
    
    conn.close()
    return True, None

def leave_tse_team(team_id, user_id):
    """Remove a user from a team."""
    conn = get_db_connection()
    conn.execute('DELETE FROM tse_members WHERE team_id = ? AND user_id = ?', (team_id, str(user_id)))
    # If no members left, maybe delete team? (Optional, skipping for now)
    conn.commit()
    conn.close()
    return True

def create_tse_invitation(event_id, team_id, inviter_uid, invitee_uid):
    """Create an invitation."""
    conn = get_db_connection()
    conn.execute(
        'INSERT INTO tse_invitations (event_id, team_id, inviter_uid, invitee_uid) VALUES (?, ?, ?, ?)',
        (event_id, team_id, str(inviter_uid), str(invitee_uid))
    )
    conn.commit()
    conn.close()

def get_tse_invitations(user_id):
    """Get all invitations for a user."""
    conn = get_db_connection()
    rows = conn.execute('''
        SELECT i.event_id, i.team_id, i.inviter_uid
        FROM tse_invitations i
        WHERE i.invitee_uid = ?
    ''', (str(user_id),)).fetchall()
    
    invites = []
    for r in rows:
        team_id = r['team_id']
        # Get team view info
        team_row = conn.execute('SELECT order_progress FROM tse_teams WHERE team_id = ?', (team_id,)).fetchone()
        if not team_row: continue
        
        orders = json.loads(team_row['order_progress'] or '[]')
        member_count = conn.execute('SELECT COUNT(*) FROM tse_members WHERE team_id = ?', (team_id,)).fetchone()[0]
        
        invites.append({
            "eventId": r['event_id'],
            "team": {
                "id": team_id,
                "socialEventId": r['event_id'],
                "membersCount": member_count,
                "completedOrdersCount": len(orders)
            },
            "inviter": {
                "id": r['inviter_uid'], "externalId": r['inviter_uid'], "userId": r['inviter_uid'],
                "type": 0
            }
        })
    conn.close()
    return invites

def reject_tse_invitation(event_id, team_id, user_id):
    """Remove an invitation."""
    conn = get_db_connection()
    conn.execute('DELETE FROM tse_invitations WHERE event_id = ? AND team_id = ? AND invitee_uid = ?',
                 (event_id, team_id, str(user_id)))
    conn.commit()
    conn.close()
    return True

def get_level_from_xp(xp, xp_needed_list):
    level = 0
    for threshold in xp_needed_list:
        if xp >= threshold:
            level += 1
        else:
            break
    return level



def fix_consolidated_uids():
    """
    Migration: Converts comma-separated 'uid' values into a single primary UID
    and moves the other UIDs to the 'uids' list in the DISCORD/social identity JSON.
    This prevents 'DeserializingPlayerData returned false' errors in the game client.
    """
    conn = get_db_connection()
    rows = conn.execute("SELECT uid, DISCORD, FACEBOOK, GOOGLE_PLAY FROM players WHERE uid LIKE '%,%'").fetchall()
    
    for row in rows:
        old_uid_str = row['uid']
        uids = [u.strip() for u in old_uid_str.split(',')]
        primary_uid = uids[0]
        
        print(f"[MIGRATION] Fixing consolidated UID: {old_uid_str} -> {primary_uid}")
        
        # Update DISCORD info
        discord_info = row['DISCORD']
        if discord_info:
            try:
                d = json.loads(discord_info)
                existing_uids = set(d.get('uids', []))
                for u in uids: existing_uids.add(u)
                d['uids'] = sorted(list(existing_uids))
                discord_info = json.dumps(d)
            except: pass
            
        try:
            # Check if primary_uid already exists
            existing = conn.execute("SELECT uid FROM players WHERE uid = ?", (primary_uid,)).fetchone()
            if existing and existing['uid'] != old_uid_str:
                print(f"[MIGRATION] Primary UID {primary_uid} already exists. Deleting it to prioritize consolidated data.")
                conn.execute("DELETE FROM players WHERE uid = ?", (primary_uid,))
            
            conn.execute(
                "UPDATE players SET uid = ?, ID = ?, DISCORD = ? WHERE uid = ?",
                (primary_uid, primary_uid, discord_info, old_uid_str)
            )
        except Exception as e:
            print(f"[MIGRATION] ERROR fixing {old_uid_str}: {e}")
    
    conn.commit()
    conn.close()

def update_player_in_db(user_id, player_data):
    # Find the record that "owns" this user_id
    record_uid = resolve_master_uid(user_id) or str(user_id)
    
    # 1. Re-calculate Level and XP
    inventory = player_data.get('inventory', [])
    xp = 0
    if isinstance(inventory, list):
        for item in inventory:
            if item.get('Definition') == 2:
                xp = item.get('Quantity', 0)
                break
    
    _, _, _, _, inv_level, inv_xp = _parse_inventory_stats(player_data.get('inventory'))
    if inv_xp > 0:
        xp = inv_xp

    level = inv_level if inv_level > 0 else 0
    if level <= 0:
        try:
            if os.path.exists(DEFINITIONS_PATH):
                with open(DEFINITIONS_PATH, 'r') as f:
                    defs = json.load(f)
                    xp_needed_list = defs.get('levelXPTable', {}).get('xpNeededList', [])
                    level = get_level_from_xp(xp, xp_needed_list)
        except:
            pass

    conn = get_db_connection()
    row_data = conn.execute('SELECT * FROM players WHERE uid = ?', (record_uid,)).fetchone()
    row = dict(row_data) if row_data else None

    # 2. High Playtime Guard: If existing record has more playtime, don't overwrite critical fields
    incoming_playtime = player_data.get('totalAccumulatedGameplayDuration', 0)
    existing_playtime = row['totalAccumulatedGameplayDuration'] if row and row.get('totalAccumulatedGameplayDuration') else 0
    existing_last_played = row['lastPlayedTime'] if row and row.get('lastPlayedTime') else 0
    incoming_last_played = player_data.get('lastPlayedTime', 0)
    final_last_played = max(incoming_last_played, existing_last_played)
    
    # 5s margin for safety (client might have slightly different drift)
    # If lastPlayedTime >= 2000000000, it's a manual dashboard upload override so don't block update
    is_manual_override = incoming_last_played >= 2000000000 or existing_last_played >= 2000000000
    is_stale_update = not is_manual_override and row and incoming_playtime < (existing_playtime - 5) 
    if is_stale_update:
        print(f"[DB] PROTECTING {record_uid}: Incoming playtime {incoming_playtime} is less than existing {existing_playtime}. Skipping progress update.")
        # We only update last_updated and lastPlayedTime to keep the session alive
        conn.execute("UPDATE players SET last_updated = CURRENT_TIMESTAMP, lastPlayedTime = ? WHERE uid = ?", 
                     (final_last_played, record_uid))
        conn.commit()
        conn.close()
        return

    # Ensure unlocks respects limited_buildings_unlocked flag in DB
    l_unlocked = row.get('limited_buildings_unlocked') if row else 0
    incoming_unlocks = player_data.get('unlocks', [])
    if isinstance(incoming_unlocks, str):
        try: incoming_unlocks = json.loads(incoming_unlocks)
        except: incoming_unlocks = []
    if not isinstance(incoming_unlocks, list):
        incoming_unlocks = []

    if l_unlocked:
        existing_ids = set()
        for u in incoming_unlocks:
            if isinstance(u, dict):
                for k in ("defID", "ReferencedDefinitionID", "ID", "id"):
                    eid = extract_id(u.get(k))
                    if eid is not None:
                        existing_ids.add(eid)
            else:
                eid = extract_id(u)
                if eid is not None:
                    existing_ids.add(eid)
        for u_id in ALL_TARGET_UNLOCK_IDS:
            if u_id not in existing_ids:
                incoming_unlocks.append({
                    "defID": u_id,
                    "quantity": 1,
                    "ReferencedDefinitionID": u_id,
                    "Quantity": 1,
                    "ID": u_id
                })
    else:
        def is_target_unlock(u):
            if isinstance(u, dict):
                for k in ("defID", "ReferencedDefinitionID", "ID", "id"):
                    if extract_id(u.get(k)) in ALL_TARGET_UNLOCK_IDS:
                        return True
                return False
            return extract_id(u) in ALL_TARGET_UNLOCK_IDS
        incoming_unlocks = [u for u in incoming_unlocks if not is_target_unlock(u)]

    # 3. Build fields
    fields = {
        'uid': record_uid,
        'ID': record_uid, # Store the list in Both ID and uid as requested
        'version': player_data.get('version', 0),
        'nextId': player_data.get('nextId', 0),
        'villainQueue': json.dumps(player_data.get('villainQueue', [])),
        'inventory': json.dumps(player_data.get('inventory', [])),
        'pendingTransactions': '[]',
        'unlocks': json.dumps(incoming_unlocks),
        'purchasedSales': json.dumps(player_data.get('purchasedSales', [])),
        'triggers': json.dumps(player_data.get('triggers', [])),
        'lastLevelUpTime': player_data.get('lastLevelUpTime', 0),
        'lastGameStartTime': player_data.get('lastGameStartTime', 0),
        'firstGameStartTime': player_data.get('firstGameStartTime', 0),
        'lastPlayedTime': final_last_played,
        'totalGameplayDurationSinceLastLevelUp': player_data.get('totalGameplayDurationSinceLastLevelUp', 0),
        'totalAccumulatedGameplayDuration': player_data.get('totalAccumulatedGameplayDuration', 0),
        'targetExpansionID': player_data.get('targetExpansionID', 0),
        'timezoneOffset': player_data.get('timezoneOffset', 0),
        'country': player_data.get('country', ''),
        'completedOrders': player_data.get('completedOrders', 0),
        'highestFtueLevel': player_data.get('highestFtueLevel', 0),
        'socialRewards': json.dumps(player_data.get('socialRewards', [])),
        'mtxPurchaseTracking': json.dumps(player_data.get('mtxPurchaseTracking', [])),
        'completedQuestsTotal': player_data.get('completedQuestsTotal', 0),
        'currentItemCount': player_data.get('currentItemCount', 0),
        'PlatformStoreTransactionIDs': json.dumps(player_data.get('PlatformStoreTransactionIDs', [])),
        'helpTipsTrackingData': json.dumps(player_data.get('helpTipsTrackingData', [])),
        'PlayerLevel': level,
        'xp': xp,
        'Time_played': player_data.get('totalAccumulatedGameplayDuration', 0),
'DISCORD': player_data.get('discord_info', row.get('DISCORD', '') if row else ''),
        'FACEBOOK': player_data.get('facebook_id', row.get('FACEBOOK', '') if row else ''),
        'GOOGLE_PLAY': player_data.get('google_id', row.get('GOOGLE_PLAY', '') if row else '')
    }

    if row:
        # Prioritize discord_username if name is currently a default minion name or missing
        discord_name = fields.get('discord_username') or row.get('discord_username')
        current_name = row.get('name', '')
        
        if discord_name and (current_name in MINION_NAMES or not current_name):
            fields['name'] = discord_name
        else:
            fields['name'] = current_name
        
        placeholders = ", ".join([f"{k} = ?" for k in fields.keys()])

        query = f"UPDATE players SET {placeholders}, last_updated = CURRENT_TIMESTAMP WHERE uid = ?"
        params = list(fields.values()) + [record_uid]
        conn.execute(query, params)
    else:
        fields['name'] = random_minion_name()
        cols = ", ".join(fields.keys())
        placeholders = ", ".join(["?"] * len(fields))
        query = f"INSERT INTO players ({cols}) VALUES ({placeholders})"
        conn.execute(query, list(fields.values()))
    
    conn.commit()
    conn.close()

def get_player_data(user_id):
    record_uid = resolve_master_uid(user_id)
    if not record_uid:
        return None
        
    conn = get_db_connection()
    row = conn.execute('SELECT * FROM players WHERE uid = ?', (record_uid,)).fetchone()
    conn.close()
    
    if not row: return None
        
    data = {}
    for key in row.keys():
        val = row[key]
        if key in ['villainQueue', 'inventory', 'pendingTransactions', 'unlocks', 'purchasedSales', 
                  'triggers', 'socialRewards', 'mtxPurchaseTracking', 'PlatformStoreTransactionIDs', 'helpTipsTrackingData']:
            data[key] = json.loads(val or '[]')
        else:
            data[key] = val
            
    # CRITICAL: Return a single numeric ID the client expects (never comma-separated)
    clean_uid = primary_uid(user_id) or primary_uid(record_uid)
    data['ID'] = clean_uid
    data['uid'] = clean_uid
    # Ensure pendingTransactions is always empty so clients are never locked by stale store transactions
    data['pendingTransactions'] = []
    return data

def player_exists(user_id):
    return resolve_master_uid(user_id) is not None

def get_uid_by_discord_id(discord_id):
    conn = get_db_connection()
    # Check all social columns since they all might store Discord IDs in this mock server
    for col in ['DISCORD', 'FACEBOOK', 'GOOGLE_PLAY']:
        row = conn.execute(f"SELECT uid FROM players WHERE {col} LIKE ?", (f'%"id": "{discord_id}"%',)).fetchone()
        if row:
            uid = row['uid']
            conn.close()
            return uid
    conn.close()
    return None

def link_discord_to_player(uid, discord_profile):
    """
    Consolidates multiple accounts into ONE row where 'uid' and 'ID' columns 
    contain all linked game IDs as a comma-separated string.
    """
    discord_id = str(discord_profile.get('id'))
    conn = get_db_connection()
    
    # 1. Find all rows linked to this Discord ID
    cursor = conn.execute(
        "SELECT uid, totalAccumulatedGameplayDuration, DISCORD FROM players WHERE uid = ? OR DISCORD LIKE ?", 
        (str(uid), f'%"id": "{discord_id}"%')
    )
    rows = cursor.fetchall()
    
    all_uids = set([str(uid)])
    candidates = []
    
    for row_obj in rows:
        row = dict(row_obj)
        r_uid = str(row['uid'])
        # Split by comma in case it's already a list
        for part in r_uid.split(', '):
            all_uids.add(part.strip())
        try:
            d_data = json.loads(row['DISCORD'] or '{}')
            for part in d_data.get('uids', []):
                all_uids.add(str(part))
        except:
            pass
        candidates.append({
            'uid': r_uid,
            'playtime': row['totalAccumulatedGameplayDuration'] or 0
        })
    
    if not candidates:
        conn.close()
        return

    # 2. Pick the row with longest playtime to survive
    survivor = max(candidates, key=lambda x: x['playtime'])
    survivor_record_uid = survivor['uid']
    
    # 3. Create the consolidated UID list string
    consolidated_uid_str = ", ".join(sorted(list(all_uids)))
    
    # 4. Update the survivor row
    discord_profile['uids'] = list(all_uids)
    
    # Extract useful info for columns
    discord_username = discord_profile.get('username', '')
    discord_avatar = discord_profile.get('avatar', '')
    
    # max() already picked the survivor by playtime, we just update it with the new consolidated UID list.
    conn.execute(
        "UPDATE players SET uid = ?, ID = ?, name = ?, DISCORD = ?, discord_username = ?, discord_avatar = ?, last_updated = CURRENT_TIMESTAMP WHERE uid = ?", 
        (consolidated_uid_str, consolidated_uid_str, discord_username, json.dumps(discord_profile), discord_username, discord_avatar, survivor_record_uid)
    )

    
    # 5. Delete other redundant rows
    for cand in candidates:
        if cand['uid'] != survivor_record_uid:
            print(f"[DB] Consolidating row {cand['uid']} and DELETING it.")
            conn.execute("DELETE FROM players WHERE uid = ?", (cand['uid'],))
            
    conn.commit()
    conn.close()
    print(f"[DB] Linked Discord {discord_id}. Consolidated UIDs: {consolidated_uid_str} | Survivor: {survivor_record_uid}")

def check_and_generate_social_events():
    import datetime
    import time
    
    filepath = DEFINITIONS_PATH
    if not filepath or not os.path.exists(filepath):
        return
        
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        print(f"[TSE] Error loading definitions for checking: {e}")
        return

    events = data.get("timedSocialEventDefinitions", [])
    now = int(time.time())
    
    need_regen = False
    if not events:
        need_regen = True
    else:
        last_event = events[-1]
        last_finish = last_event.get("finishTime", 0)
        if last_finish < now + 4 * 7 * 24 * 3600:
            need_regen = True
            
    if need_regen:
        print("[TSE] Social events are expired or expiring soon. Regenerating weekly events...")
        today = datetime.datetime.now(datetime.timezone.utc)
        monday = today - datetime.timedelta(days=today.weekday())
        monday = monday.replace(hour=0, minute=0, second=0, microsecond=0)
        
        new_events = []
        order_templates = [
            {"orderId": 1, "transaction": 16008},
            {"orderId": 2, "transaction": 16071},
            {"orderId": 3, "transaction": 16009},
            {"orderId": 4, "transaction": 16056},
            {"orderId": 5, "transaction": 16037},
            {"orderId": 6, "transaction": 16061},
            {"orderId": 7, "transaction": 16074},
            {"orderId": 8, "transaction": 16039},
            {"orderId": 9, "transaction": 16020}
        ]
        
        base_id = 45000
        for week in range(52):
            event_start = monday + datetime.timedelta(weeks=week)
            event_end = event_start + datetime.timedelta(days=6)
            
            start_ts = int(event_start.timestamp())
            finish_ts = int(event_end.timestamp())
            
            ev = {
                "finishTime": finish_ts,
                "id": base_id + week,
                "localizedKey": "TempTimedSocialEvent",
                "maxTeamSize": 4,
                "orders": order_templates,
                "rewardTransaction": 22,
                "startTime": start_ts
            }
            new_events.append(ev)
            
        data["timedSocialEventDefinitions"] = new_events
        try:
            with open(filepath, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            print(f"[TSE] Successfully regenerated {len(new_events)} weekly social events.")
        except Exception as e:
            print(f"[TSE] Error writing regenerated definitions: {e}")

def migrate_files_to_db():
    check_and_generate_social_events()
    if not os.path.exists(PLAYER_DATA_DIR): return
    for f in os.listdir(PLAYER_DATA_DIR):
        if f.endswith('.json') and f != 'leaderboard.json':
            user_id = f.replace('.json', '')
            try:
                with open(os.path.join(PLAYER_DATA_DIR, f), 'r') as jf:
                    update_player_in_db(user_id, json.load(jf))
                os.remove(os.path.join(PLAYER_DATA_DIR, f))
            except: pass

def random_minion_name():
    import random
    return random.choice(MINION_NAMES)

def add_chat_message(user_id, message):
    """Adds a message to the global chat."""
    conn = get_db_connection()
    conn.execute(
        'INSERT INTO global_chat (user_id, message) VALUES (?, ?)',
        (str(user_id), message)
    )
    conn.commit()
    conn.close()

def get_chat_messages(limit=50, since=None):
    """Returns the latest messages from the global chat."""
    conn = get_db_connection()
    if since:
        query = '''
            SELECT c.user_id, c.message, c.timestamp, p.name as username, p.discord_avatar
            FROM global_chat c
            LEFT JOIN players p ON c.user_id = p.uid
            WHERE c.timestamp > ?
            ORDER BY c.timestamp DESC
            LIMIT ?
        '''
        params = (since, limit)
    else:
        query = '''
            SELECT c.user_id, c.message, c.timestamp, p.name as username, p.discord_avatar
            FROM global_chat c
            LEFT JOIN players p ON c.user_id = p.uid
            ORDER BY c.timestamp DESC
            LIMIT ?
        '''
        params = (limit,)
    
    rows = conn.execute(query, params).fetchall()
    conn.close()
    
    messages = []
    for r in rows:
        messages.append({
            "userId": r['user_id'],
            "username": r['username'] or f"Minion {r['user_id'][-4:]}",
            "message": r['message'],
            "timestamp": r['timestamp'],
            "avatar": r['discord_avatar']
        })
    return messages

def _backup_sort_key(file_path):
    """Sort key extracting timestamp from backup filename or mtime."""
    filename = os.path.basename(file_path)
    # Filename format: players_backup_YYYYMMDD_HHMMSS.db or players_backup_YYYYMMDD_HHMMSS_counter.db
    try:
        parts = filename.replace(".db", "").split("_")
        if len(parts) >= 4 and parts[0] == "players" and parts[1] == "backup":
            ts_str = f"{parts[2]}_{parts[3]}"
            dt = datetime.datetime.strptime(ts_str, "%Y%m%d_%H%M%S")
            counter = int(parts[4]) if len(parts) > 4 else 0
            return (dt.timestamp(), counter)
    except Exception:
        pass
    try:
        return (os.path.getmtime(file_path), 0)
    except OSError:
        return (0.0, 0)

def get_rolling_backups(backup_dir=None):
    """Returns a list of existing rolling backup file paths sorted from oldest to newest."""
    if backup_dir is None:
        backup_dir = BACKUP_DIR
    if not os.path.exists(backup_dir):
        return []
    files = [
        os.path.join(backup_dir, f)
        for f in os.listdir(backup_dir)
        if f.startswith("players_backup_") and f.endswith(".db")
    ]
    files.sort(key=_backup_sort_key)
    return files

def perform_rolling_backup(force=False, max_backups=None, min_interval=None, backup_dir=None, db_path=None):
    """
    Performs a safe SQLite backup of players.db if at least min_interval seconds have passed
    since the last backup (or if force=True).
    Retains only the max_backups most recent backups and deletes older ones.
    Returns the path to the backup created, or None if skipped because not enough time has passed.
    """
    if db_path is None:
        db_path = Config.DB_PATH
    if backup_dir is None:
        backup_dir = getattr(Config, 'BACKUP_DIR', None) if db_path == getattr(Config, 'DB_PATH', None) else os.path.join(os.path.dirname(db_path), 'backups')
    if max_backups is None:
        max_backups = getattr(Config, 'MAX_ROLLING_BACKUPS', 4)
    if min_interval is None:
        min_interval = getattr(Config, 'BACKUP_INTERVAL_SECONDS', 86400)

    if not os.path.exists(db_path):
        return None

    os.makedirs(backup_dir, exist_ok=True)
    existing_backups = get_rolling_backups(backup_dir)

    now = time.time()
    if not force and existing_backups:
        latest_backup = existing_backups[-1]
        try:
            latest_time, _ = _backup_sort_key(latest_backup)
            if latest_time <= 0:
                latest_time = os.path.getmtime(latest_backup)
            if (now - latest_time) < min_interval:
                return None
        except Exception:
            pass

    now_dt = datetime.datetime.now()
    timestamp_str = now_dt.strftime("%Y%m%d_%H%M%S")
    
    # Check if any backup for this second already exists to assign a monotonically increasing counter
    existing_for_second = [
        f for f in os.listdir(backup_dir)
        if f.startswith(f"players_backup_{timestamp_str}") and f.endswith(".db")
    ]
    if not existing_for_second:
        backup_filename = f"players_backup_{timestamp_str}.db"
    else:
        max_c = 0
        for f in existing_for_second:
            parts = f.replace(".db", "").split("_")
            if len(parts) > 4 and parts[4].isdigit():
                max_c = max(max_c, int(parts[4]))
        backup_filename = f"players_backup_{timestamp_str}_{max_c + 1}.db"

    backup_path = os.path.join(backup_dir, backup_filename)

    temp_backup_path = backup_path + ".tmp"
    try:
        src_conn = sqlite3.connect(db_path)
        dest_conn = sqlite3.connect(temp_backup_path)
        with dest_conn:
            src_conn.backup(dest_conn)
        dest_conn.close()
        src_conn.close()

        if os.path.exists(backup_path):
            os.remove(backup_path)
        os.replace(temp_backup_path, backup_path)
        print(f"[DB BACKUP] Created rolling backup: {backup_filename}", flush=True)
    except Exception as e:
        print(f"[DB BACKUP] Failed to create backup: {e}", flush=True)
        if os.path.exists(temp_backup_path):
            try:
                os.remove(temp_backup_path)
            except OSError:
                pass
        return None

    # Prune older backups beyond max_backups
    all_backups = get_rolling_backups(backup_dir)
    if len(all_backups) > max_backups:
        to_delete = all_backups[:-max_backups]
        for old_file in to_delete:
            try:
                os.remove(old_file)
                print(f"[DB BACKUP] Pruned old backup: {os.path.basename(old_file)}", flush=True)
            except OSError as err:
                print(f"[DB BACKUP] Failed to delete old backup {old_file}: {err}", flush=True)

    return backup_path

_backup_scheduler_started = False
_backup_scheduler_lock = threading.Lock()

def start_backup_scheduler(check_interval_seconds=3600, backup_interval_seconds=None, max_backups=None, backup_dir=None, db_path=None):
    """Starts a background daemon thread that periodically checks and executes rolling backups."""
    global _backup_scheduler_started
    with _backup_scheduler_lock:
        if _backup_scheduler_started:
            return
        _backup_scheduler_started = True

    def _scheduler_loop():
        # Immediate check on server startup
        try:
            perform_rolling_backup(force=False, max_backups=max_backups, min_interval=backup_interval_seconds, backup_dir=backup_dir, db_path=db_path)
        except Exception as e:
            print(f"[DB BACKUP] Startup backup check error: {e}", flush=True)

        while True:
            time.sleep(check_interval_seconds)
            try:
                perform_rolling_backup(force=False, max_backups=max_backups, min_interval=backup_interval_seconds, backup_dir=backup_dir, db_path=db_path)
            except Exception as e:
                print(f"[DB BACKUP] Periodic backup check error: {e}", flush=True)

    t = threading.Thread(target=_scheduler_loop, daemon=True, name="DBRollingBackupScheduler")
    t.start()
    print("[DB BACKUP] Rolling backup scheduler started (interval check: %ds)" % check_interval_seconds, flush=True)

# --- DISCORD BOT & DASHBOARD HELPERS ---

def _parse_inventory_stats(inv_raw):
    """Extracts (sand_dollars, doubloons, expansions_unlocked, item_count, inv_level, inv_xp) from inventory JSON."""
    sand_dollars = 0
    doubloons = 0
    expansions_unlocked = 0
    item_count = 0
    inv_level = 0
    inv_xp = 0

    if not inv_raw:
        return sand_dollars, doubloons, expansions_unlocked, item_count, inv_level, inv_xp

    try:
        inv = json.loads(inv_raw) if isinstance(inv_raw, str) else inv_raw
    except Exception:
        return sand_dollars, doubloons, expansions_unlocked, item_count, inv_level, inv_xp

    if isinstance(inv, list):
        item_count = len(inv)
        for item in inv:
            if not isinstance(item, dict):
                continue
            d_id = item.get("Definition")
            if d_id == 0:
                sand_dollars = int(item.get("Quantity", 0) or 0)
            elif d_id == 1:
                doubloons = int(item.get("Quantity", 0) or 0)
            elif d_id == 2:
                inv_xp = int(item.get("Quantity", 0) or 0)
            elif d_id == 3:
                inv_level = int(item.get("Quantity", 0) or 0)
            purchased_exp = item.get("PurchasedExpansions")
            if isinstance(purchased_exp, list):
                expansions_unlocked = max(expansions_unlocked, len(purchased_exp))
    elif isinstance(inv, dict):
        item_count = len(inv)
        sand_dollars = int(inv.get("0", 0) or 0)
        doubloons = int(inv.get("1", 0) or 0)
        inv_xp = int(inv.get("2", 0) or 0)
        inv_level = int(inv.get("3", 0) or 0)

    return sand_dollars, doubloons, expansions_unlocked, item_count, inv_level, inv_xp


def _extract_discord_info(row_dict):
    """Extracts (discord_id, discord_username, discord_avatar) from a player DB row."""
    discord_id = ""
    raw_discord = row_dict.get("DISCORD")
    if raw_discord:
        try:
            d = json.loads(raw_discord) if isinstance(raw_discord, str) else raw_discord
            if isinstance(d, dict):
                discord_id = str(d.get("id") or "")
        except Exception:
            pass
    return (
        discord_id,
        row_dict.get("discord_username") or "",
        row_dict.get("discord_avatar") or "",
    )


def get_player_island_stats(user_id):
    """Returns structured island statistics for a given UID (resolving consolidated/master UIDs)."""
    conn = get_db_connection()
    master_uid = resolve_master_uid(user_id, conn) or str(user_id)
    row = conn.execute("SELECT * FROM players WHERE uid = ?", (master_uid,)).fetchone()
    conn.close()
    if not row:
        return None

    r = dict(row)
    sand_dollars, doubloons, expansions_unlocked, item_count, inv_level, inv_xp = _parse_inventory_stats(r.get("inventory"))

    unlocks_count = 0
    try:
        u_raw = json.loads(r.get("unlocks") or "[]") if isinstance(r.get("unlocks"), str) else (r.get("unlocks") or [])
        if isinstance(u_raw, list):
            unlocks_count = len(u_raw)
    except Exception:
        pass

    discord_id, discord_username, discord_avatar = _extract_discord_info(r)

    return {
        "uid": r["uid"],
        "name": r.get("custom_name") or r.get("name") or r.get("discord_username") or "Player",
        "level": inv_level if inv_level > 0 else int(r.get("PlayerLevel") or 1),
        "xp": inv_xp if inv_xp > 0 else int(r.get("xp") or 0),
        "sand_dollars": sand_dollars,
        "doubloons": doubloons,
        "playtime": int(r.get("Time_played") or r.get("totalAccumulatedGameplayDuration") or 0),
        "completed_orders": int(r.get("completedOrders") or 0),
        "completed_quests": int(r.get("completedQuestsTotal") or 0),
        "expansions_unlocked": expansions_unlocked,
        "unlocks_count": unlocks_count,
        "item_count": item_count,
        "discord_id": discord_id,
        "discord_username": discord_username,
        "discord_avatar": discord_avatar,
        "has_password": bool(r.get("password")),
        "christmas_event_active": bool(r.get("christmas_event_active")),
        "limited_buildings_unlocked": bool(r.get("limited_buildings_unlocked")),
        "last_updated": r.get("last_updated") or "",
        "devices": _parse_devices_list(r.get("devices")),
    }


def search_islands(level_min=None, level_max=None, sand_dollars=None, doubloons=None, slots=None, name=None, orders=None, limit=10):
    """
    Searches player islands by approximate criteria to help players recover lost saves.
    Returns a sorted list of matching island stat dicts with a `score` field.
    """
    conn = get_db_connection()
    rows = conn.execute("SELECT * FROM players ORDER BY last_updated DESC").fetchall()
    conn.close()

    matches = []
    name_q = name.strip().lower() if name else None

    for row in rows:
        r = dict(row)
        display_name = (r.get("custom_name") or r.get("name") or r.get("discord_username") or "Player")
        if name_q and name_q not in display_name.lower() and name_q not in str(r["uid"]).lower():
            continue

        sand, ban, expansions, item_count, inv_level, inv_xp = _parse_inventory_stats(r.get("inventory"))
        lvl = inv_level if inv_level > 0 else int(r.get("PlayerLevel") or 1)
        if level_min is not None and lvl < level_min:
            continue
        if level_max is not None and lvl > level_max:
            continue
        unlocks_count = 0
        try:
            u_raw = json.loads(r.get("unlocks") or "[]") if isinstance(r.get("unlocks"), str) else (r.get("unlocks") or [])
            if isinstance(u_raw, list):
                unlocks_count = len(u_raw)
        except Exception:
            pass

        comp_orders = int(r.get("completedOrders") or 0)

        # Tolerance filters + closeness scoring (lower distance = better match)
        distance = 0.0
        if sand_dollars is not None:
            tol = max(2500, sand_dollars * 0.4)
            diff = abs(sand - sand_dollars)
            if diff > tol:
                continue
            distance += diff / max(1.0, sand_dollars)

        if doubloons is not None:
            tol = max(20, doubloons * 0.4)
            diff = abs(ban - doubloons)
            if diff > tol:
                continue
            distance += diff / max(1.0, doubloons)

        if slots is not None:
            # Allow matching either purchased land expansions or unlocked slots within +-2
            diff = min(abs(expansions - slots), abs(unlocks_count - slots))
            if diff > 3:
                continue
            distance += diff * 0.25

        if orders is not None:
            tol = max(10, orders * 0.4)
            diff = abs(comp_orders - orders)
            if diff > tol:
                continue
            distance += diff / max(1.0, orders)

        discord_id, discord_username, _ = _extract_discord_info(r)
        matches.append({
            "uid": r["uid"],
            "name": display_name,
            "level": lvl,
            "xp": int(r.get("xp") or 0),
            "sand_dollars": sand,
            "doubloons": ban,
            "expansions_unlocked": expansions,
            "unlocks_count": unlocks_count,
            "completed_orders": comp_orders,
            "playtime": int(r.get("Time_played") or r.get("totalAccumulatedGameplayDuration") or 0),
            "discord_linked": bool(discord_id),
            "discord_username": discord_username,
            "last_updated": r.get("last_updated") or "",
            "_distance": distance,
        })

    matches.sort(key=lambda m: (m["_distance"], -m["playtime"]))
    for m in matches:
        m.pop("_distance", None)
    return matches[:limit]


def link_discord_direct(user_id, discord_id, discord_username="", discord_avatar="", force=False):
    """
    Safely links a Discord account to an existing player save without duplicating rows or UIDs.
    Returns (success: bool, status_code: str, info: dict).
    status_code is one of:
      - 'linked'
      - 'already_linked_same'
      - 'discord_used_elsewhere' (info['conflict_uid'])
      - 'player_has_other_discord' (info['existing_discord_id'])
      - 'player_not_found'
    """
    discord_id = str(discord_id).strip()
    conn = get_db_connection()
    master_uid = resolve_master_uid(user_id, conn)
    if not master_uid:
        conn.close()
        return False, "player_not_found", {}

    # 1. Check if this Discord ID is already linked to any player
    existing_uid = None
    for col in ['DISCORD', 'FACEBOOK', 'GOOGLE_PLAY']:
        row = conn.execute(f"SELECT uid FROM players WHERE {col} LIKE ?", (f'%"id": "{discord_id}"%',)).fetchone()
        if row:
            existing_uid = row['uid']
            break

    if existing_uid:
        if existing_uid == master_uid:
            # Refresh username/avatar cleanly without duplicating
            row = conn.execute("SELECT DISCORD FROM players WHERE uid = ?", (master_uid,)).fetchone()
            try:
                d_obj = json.loads(row['DISCORD']) if row and row['DISCORD'] else {}
            except Exception:
                d_obj = {}
            uids = sorted(list(set([str(u).strip() for u in (d_obj.get('uids') or [master_uid]) if str(u).strip()])))
            d_obj['id'] = discord_id
            d_obj['uids'] = uids
            if discord_username:
                d_obj['username'] = discord_username
            if discord_avatar:
                d_obj['avatar'] = discord_avatar
            conn.execute(
                "UPDATE players SET DISCORD = ?, discord_username = COALESCE(NULLIF(?, ''), discord_username), discord_avatar = COALESCE(NULLIF(?, ''), discord_avatar), last_updated = CURRENT_TIMESTAMP WHERE uid = ?",
                (json.dumps(d_obj), discord_username, discord_avatar, master_uid)
            )
            conn.commit()
            conn.close()
            return True, "already_linked_same", {"uid": master_uid}
        elif not force:
            conn.close()
            return False, "discord_used_elsewhere", {"conflict_uid": existing_uid}
        else:
            # Force move: unlink from old save first
            conn.execute(
                "UPDATE players SET DISCORD = '', discord_username = '', discord_avatar = '', last_updated = CURRENT_TIMESTAMP WHERE uid = ?",
                (existing_uid,)
            )

    # 2. Check if target player already has a different Discord linked
    row = conn.execute("SELECT DISCORD, name, custom_name FROM players WHERE uid = ?", (master_uid,)).fetchone()
    if row and row['DISCORD']:
        try:
            curr_d = json.loads(row['DISCORD'])
            curr_did = str(curr_d.get('id') or '')
            if curr_did and curr_did != discord_id and not force:
                conn.close()
                return False, "player_has_other_discord", {"existing_discord_id": curr_did}
        except Exception:
            pass

    # 3. Perform clean link
    uids = sorted(list(set([u.strip() for u in master_uid.split(',') if u.strip()])))
    discord_payload = {
        "id": discord_id,
        "uids": uids,
    }
    if discord_username:
        discord_payload["username"] = discord_username
    if discord_avatar:
        discord_payload["avatar"] = discord_avatar

    conn.execute(
        "UPDATE players SET DISCORD = ?, discord_username = ?, discord_avatar = ?, last_updated = CURRENT_TIMESTAMP WHERE uid = ?",
        (json.dumps(discord_payload), discord_username, discord_avatar, master_uid)
    )

    if row and (not row['name'] or row['name'] in MINION_NAMES) and discord_username and not row['custom_name']:
        conn.execute("UPDATE players SET name = ? WHERE uid = ?", (discord_username, master_uid))

    conn.commit()
    conn.close()
    return True, "linked", {"uid": master_uid}


def unlink_discord_account(user_id):
    """Unlinks Discord from a player row cleanly."""
    conn = get_db_connection()
    master_uid = resolve_master_uid(user_id, conn) or str(user_id)
    row = conn.execute("SELECT uid FROM players WHERE uid = ?", (master_uid,)).fetchone()
    if not row:
        conn.close()
        return False
    conn.execute(
        "UPDATE players SET DISCORD = '', discord_username = '', discord_avatar = '', last_updated = CURRENT_TIMESTAMP WHERE uid = ?",
        (master_uid,)
    )
    conn.commit()
    conn.close()
    return True


def get_chat_messages_since_id(last_id=0, limit=50):
    """Returns global chat messages with id > last_id ordered oldest-first for bot bridging."""
    conn = get_db_connection()
    rows = conn.execute('''
        SELECT c.id, c.user_id, c.message, c.timestamp, p.name as username, p.custom_name, p.PlayerLevel, p.inventory
        FROM global_chat c
        LEFT JOIN players p ON c.user_id = p.uid
        WHERE c.id > ?
        ORDER BY c.id ASC
        LIMIT ?
    ''', (last_id, limit)).fetchall()
    conn.close()
    results = []
    for r in rows:
        _, _, _, _, inv_level, _ = _parse_inventory_stats(r["inventory"])
        results.append({
            "id": r["id"],
            "userId": r["user_id"],
            "username": r["custom_name"] or r["username"] or f"Minion {str(r['user_id'])[-4:]}",
            "level": inv_level if inv_level > 0 else int(r["PlayerLevel"] or 1),
            "message": r["message"],
            "timestamp": r["timestamp"],
        })
    return results


def get_max_chat_id():
    conn = get_db_connection()
    row = conn.execute("SELECT COALESCE(MAX(id), 0) as max_id FROM global_chat").fetchone()
    conn.close()
    return int(row["max_id"] or 0)


def create_tse_party_request(event_id, team_id, host_uid, message=""):
    """Creates a public TSE party request so Discord players can join."""
    conn = get_db_connection()
    master_uid = resolve_master_uid(host_uid, conn) or str(host_uid)
    p_row = conn.execute("SELECT name, custom_name, discord_username FROM players WHERE uid = ?", (master_uid,)).fetchone()
    host_name = (p_row["custom_name"] or p_row["name"] or p_row["discord_username"]) if p_row else f"Player {str(host_uid)[-4:]}"

    # Avoid duplicate open requests for the same team_id
    existing = conn.execute(
        "SELECT id FROM tse_party_requests WHERE team_id = ? AND status = 'open'",
        (team_id,)
    ).fetchone()
    if existing:
        conn.close()
        return existing["id"], False

    cur = conn.execute(
        "INSERT INTO tse_party_requests (event_id, team_id, host_uid, host_name, message, status) VALUES (?, ?, ?, ?, ?, 'open')",
        (event_id, team_id, str(host_uid), host_name, message or "")
    )
    req_id = cur.lastrowid
    conn.commit()
    conn.close()
    return req_id, True


def get_open_tse_party_requests():
    conn = get_db_connection()
    rows = conn.execute(
        "SELECT * FROM tse_party_requests WHERE status = 'open' ORDER BY created_at DESC"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_pending_discord_party_requests():
    conn = get_db_connection()
    rows = conn.execute(
        "SELECT * FROM tse_party_requests WHERE status = 'open' AND (discord_message_id IS NULL OR discord_message_id = '') ORDER BY id ASC"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def mark_tse_party_discord_posted(request_id, discord_message_id):
    conn = get_db_connection()
    conn.execute(
        "UPDATE tse_party_requests SET discord_message_id = ? WHERE id = ?",
        (str(discord_message_id), request_id)
    )
    conn.commit()
    conn.close()


def _parse_devices_list(raw):
    if not raw:
        return []
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
        return data if isinstance(data, list) else []
    except Exception:
        return []


def record_player_device(user_id, device_info: dict):
    """
    Records or updates the device a player logged in from on their profile row.
    Safe against missing columns or missing player rows.
    """
    if not user_id or not isinstance(device_info, dict):
        return False

    conn = get_db_connection()
    try:
        master_uid = resolve_master_uid(user_id, conn)
        if not master_uid:
            return False

        row = conn.execute("SELECT devices FROM players WHERE uid = ?", (master_uid,)).fetchone()
        if not row:
            return False

        devices = _parse_devices_list(row["devices"])
        now_iso = datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")

        platform = str(device_info.get("platform") or "Unknown")[:40]
        model = str(device_info.get("model") or "")[:80]
        user_agent = str(device_info.get("user_agent") or "")[:180]
        device_id = str(device_info.get("device_id") or "")[:80]
        ip = str(device_info.get("ip") or "")[:64]
        client_version = str(device_info.get("client_version") or "")[:32]
        uid_used = str(user_id)

        key = device_id or f"{platform}|{model}|{user_agent}|{uid_used}"

        matched = None
        for entry in devices:
            if isinstance(entry, dict) and entry.get("key") == key:
                matched = entry
                break

        if matched:
            matched["last_seen"] = now_iso
            matched["login_count"] = int(matched.get("login_count", 1)) + 1
            matched["uid_used"] = uid_used
            if ip:
                matched["ip"] = ip
            if client_version:
                matched["client_version"] = client_version
        else:
            devices.append({
                "key": key,
                "platform": platform,
                "model": model,
                "os_version": str(device_info.get("os_version") or "")[:40],
                "client_version": client_version,
                "device_id": device_id,
                "user_agent": user_agent,
                "ip": ip,
                "uid_used": uid_used,
                "first_seen": now_iso,
                "last_seen": now_iso,
                "login_count": 1,
            })

        # Keep most recent 20 devices
        devices.sort(key=lambda d: d.get("last_seen", ""), reverse=True)
        devices = devices[:20]

        conn.execute("UPDATE players SET devices = ? WHERE uid = ?", (json.dumps(devices), master_uid))
        conn.commit()
        return True
    except Exception as e:
        print(f"[DB] Failed to record device for {user_id}: {e}", flush=True)
        return False
    finally:
        conn.close()


def check_and_acquire_device_session(user_id, device_key: str, device_label: str = "", ttl_seconds: int = 600):
    """
    Prevents two different devices from logging into the same (or linked/consolidated)
    account simultaneously. Returns (allowed: bool, active_info: dict | None).
    """
    if not user_id or not device_key:
        return True, None

    conn = get_db_connection()
    try:
        master_uid = resolve_master_uid(user_id, conn)
        if not master_uid:
            return True, None

        row = conn.execute(
            "SELECT active_device_key, active_session_ts, active_session_info FROM players WHERE uid = ?",
            (master_uid,),
        ).fetchone()
        if not row:
            return True, None

        now = int(time.time())
        curr_key = row["active_device_key"] or ""
        curr_ts = int(row["active_session_ts"] or 0)
        curr_info = {}
        if row["active_session_info"]:
            try:
                curr_info = json.loads(row["active_session_info"])
            except Exception:
                curr_info = {}

        if curr_key and curr_key != device_key and (now - curr_ts) < ttl_seconds:
            return False, {
                "device_key": curr_key,
                "device": curr_info.get("label", curr_key),
                "uid_used": curr_info.get("uid_used", ""),
                "last_seen": curr_ts,
                "expires_in": ttl_seconds - (now - curr_ts),
            }

        new_info = json.dumps({"label": device_label or device_key, "uid_used": str(user_id)})
        conn.execute(
            "UPDATE players SET active_device_key = ?, active_session_ts = ?, active_session_info = ? WHERE uid = ?",
            (device_key, now, new_info, master_uid),
        )
        conn.commit()
        return True, None
    except Exception as e:
        print(f"[DB] Session lock check error for {user_id}: {e}", flush=True)
        return True, None
    finally:
        conn.close()


def refresh_device_session(user_id):
    """Updates active_session_ts when an already-active player saves/loads gamestate."""
    if not user_id:
        return
    conn = get_db_connection()
    try:
        master_uid = resolve_master_uid(user_id, conn)
        if not master_uid:
            return
        row = conn.execute("SELECT active_device_key FROM players WHERE uid = ?", (master_uid,)).fetchone()
        if row and row["active_device_key"]:
            conn.execute(
                "UPDATE players SET active_session_ts = ? WHERE uid = ?",
                (int(time.time()), master_uid),
            )
            conn.commit()
    except Exception:
        pass
    finally:
        conn.close()


def release_device_session(user_id):
    """Clears the active device session lock on a player's consolidated row."""
    conn = get_db_connection()
    try:
        master_uid = resolve_master_uid(user_id, conn) or str(user_id)
        conn.execute(
            "UPDATE players SET active_device_key = '', active_session_ts = 0, active_session_info = '' WHERE uid = ?",
            (master_uid,),
        )
        conn.commit()
        return True
    finally:
        conn.close()


def get_discord_account_details(discord_id: str):
    """
    Returns details of the single consolidated save row linked to discord_id (if any),
    including all linked UIDs, device history, and active session lock status.
    """
    master_uid = get_uid_by_discord_id(str(discord_id))
    if not master_uid:
        return None

    conn = get_db_connection()
    row = conn.execute("SELECT * FROM players WHERE uid = ?", (master_uid,)).fetchone()
    conn.close()
    if not row:
        return None

    r = dict(row)
    stats = get_player_island_stats(master_uid)
    linked_uids = [u.strip() for u in str(master_uid).split(",") if u.strip()]
    try:
        d_obj = json.loads(r.get("DISCORD") or "{}")
        for u in d_obj.get("uids", []):
            us = str(u).strip()
            if us and us not in linked_uids:
                linked_uids.append(us)
    except Exception:
        pass

    active_session = None
    now = int(time.time())
    if r.get("active_device_key") and (now - int(r.get("active_session_ts") or 0)) < 600:
        try:
            info = json.loads(r.get("active_session_info") or "{}")
        except Exception:
            info = {}
        active_session = {
            "device": info.get("label", r["active_device_key"]),
            "uid_used": info.get("uid_used", ""),
            "last_seen": int(r.get("active_session_ts") or 0),
        }

    return {
        "master_uid": master_uid,
        "linked_uids": linked_uids,
        "stats": stats,
        "devices": stats["devices"] if stats else [],
        "active_session": active_session,
    }


def link_uid_to_discord_account(discord_id: str, discord_username: str, discord_avatar: str, target_uid: str, password: str = "", keep_save_of: str = "ask"):
    """
    Links an additional UID to a Discord account so all linked UIDs share ONE single
    players row (one inventory, one progression).
    keep_save_of: 'ask' | 'existing' | 'new'
    Returns (ok: bool, status: str, info: dict)
    """
    discord_id = str(discord_id).strip()
    target_uid = str(target_uid).strip()
    conn = get_db_connection()
    try:
        target_master = resolve_master_uid(target_uid, conn)
        if not target_master:
            return False, "not_found", {}

        target_row = conn.execute("SELECT * FROM players WHERE uid = ?", (target_master,)).fetchone()
        if not target_row:
            return False, "not_found", {}

        # Password check if target save is secured
        if target_row["password"] and target_row["password"] != (password or ""):
            return False, "wrong_password", {}

        # Check if target is already linked to a DIFFERENT Discord account
        if target_row["DISCORD"]:
            try:
                td = json.loads(target_row["DISCORD"])
                td_id = str(td.get("id") or "")
                if td_id and td_id != discord_id:
                    return False, "linked_to_other_discord", {}
            except Exception:
                pass

        existing_master = get_uid_by_discord_id(discord_id)

        # Case 1: Discord has no linked save yet -> link target_master directly
        if not existing_master:
            conn.close()
            ok, code, info = link_discord_direct(target_master, discord_id, discord_username, discord_avatar, force=False)
            return ok, ("linked" if ok else code), {"master_uid": info.get("uid", target_master)}

        # Case 2: Target is already part of this Discord's consolidated row
        if existing_master == target_master:
            return True, "already_linked", {"master_uid": existing_master}

        # Case 3: Merge target_master into existing_master (one shared save row)
        existing_row = conn.execute("SELECT * FROM players WHERE uid = ?", (existing_master,)).fetchone()
        if not existing_row:
            return False, "not_found", {}

        if keep_save_of == "ask":
            conn.close()
            return False, "choose_save", {
                "existing_stats": get_player_island_stats(existing_master),
                "new_stats": get_player_island_stats(target_master),
                "target_uid": target_master,
            }

        # Build unified UID list
        all_uids = set()
        for src in (existing_master, target_master, target_uid):
            for part in str(src).split(","):
                p = part.strip()
                if p:
                    all_uids.add(p)
        consolidated_uid = ", ".join(sorted(all_uids))

        # Merge devices lists
        merged_devices = _parse_devices_list(existing_row["devices"])
        seen_keys = {d.get("key"): d for d in merged_devices if isinstance(d, dict)}
        for d in _parse_devices_list(target_row["devices"]):
            if not isinstance(d, dict):
                continue
            k = d.get("key")
            if k in seen_keys:
                if d.get("last_seen", "") > seen_keys[k].get("last_seen", ""):
                    seen_keys[k]["last_seen"] = d["last_seen"]
                seen_keys[k]["login_count"] = int(seen_keys[k].get("login_count", 1)) + int(d.get("login_count", 1))
            else:
                merged_devices.append(d)
                seen_keys[k] = d
        merged_devices.sort(key=lambda d: d.get("last_seen", ""), reverse=True)
        merged_devices = merged_devices[:20]

        discord_payload = {
            "id": discord_id,
            "uids": sorted(list(all_uids)),
            "username": discord_username or existing_row["discord_username"] or "",
            "avatar": discord_avatar or existing_row["discord_avatar"] or "",
        }

        if keep_save_of == "new":
            progress_cols = [
                "inventory", "unlocks", "purchasedSales", "villainQueue", "triggers",
                "totalAccumulatedGameplayDuration", "Time_played", "PlayerLevel", "xp",
                "completedOrders", "completedQuestsTotal", "highestFtueLevel", "targetExpansionID",
                "christmas_event_active", "limited_buildings_unlocked", "holiday_offer_active",
            ]
            set_parts = [f"{col} = ?" for col in progress_cols]
            vals = [target_row[col] for col in progress_cols]
        else:
            set_parts = []
            vals = []

        set_parts.extend([
            "uid = ?",
            "ID = ?",
            "DISCORD = ?",
            "discord_username = COALESCE(NULLIF(?, ''), discord_username)",
            "discord_avatar = COALESCE(NULLIF(?, ''), discord_avatar)",
            "devices = ?",
            "lastPlayedTime = 2000000000",
            "last_updated = CURRENT_TIMESTAMP",
        ])
        vals.extend([
            consolidated_uid,
            consolidated_uid,
            json.dumps(discord_payload),
            discord_username,
            discord_avatar,
            json.dumps(merged_devices),
            existing_master,
        ])

        conn.execute(f"UPDATE players SET {', '.join(set_parts)} WHERE uid = ?", vals)
        conn.execute("DELETE FROM players WHERE uid = ?", (target_master,))
        conn.commit()
        return True, "merged", {"master_uid": consolidated_uid, "linked_uids": sorted(list(all_uids))}
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def unlink_uid_from_discord_account(discord_id: str, uid_to_remove: str):
    """Removes a single UID from a consolidated Discord save, or unlinks Discord if it was the only UID."""
    discord_id = str(discord_id).strip()
    uid_to_remove = str(uid_to_remove).strip()
    master_uid = get_uid_by_discord_id(discord_id)
    if not master_uid:
        return False, "not_linked"

    parts = [u.strip() for u in master_uid.split(",") if u.strip()]
    if uid_to_remove not in parts:
        return False, "uid_not_in_account"

    if len(parts) <= 1:
        unlink_discord_account(master_uid)
        return True, "unlinked_last"

    remaining = [u for u in parts if u != uid_to_remove]
    new_master = ", ".join(remaining)
    conn = get_db_connection()
    row = conn.execute("SELECT DISCORD FROM players WHERE uid = ?", (master_uid,)).fetchone()
    try:
        d_obj = json.loads(row["DISCORD"] or "{}") if row else {}
    except Exception:
        d_obj = {}
    d_obj["uids"] = remaining
    conn.execute(
        "UPDATE players SET uid = ?, ID = ?, DISCORD = ?, last_updated = CURRENT_TIMESTAMP WHERE uid = ?",
        (new_master, new_master, json.dumps(d_obj), master_uid),
    )
    conn.commit()
    conn.close()
    return True, "removed"


if __name__ == "__main__":
    init_db()
