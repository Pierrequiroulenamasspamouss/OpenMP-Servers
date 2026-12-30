import os
import json
import time

from utils.db.connection import (
    DEFINITIONS_PATH, PLAYER_DATA_DIR, MINION_NAMES, ALL_TARGET_UNLOCK_IDS,
    get_db_connection, primary_uid, resolve_master_uid, extract_id,
    get_level_from_xp, random_minion_name,
)
from utils.db.devices import _parse_devices_list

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


def sync_limited_building_unlocks(unlocks_list, enabled: bool) -> list:
    """Single source of truth for adding or stripping limited building unlocks."""
    if isinstance(unlocks_list, str):
        try:
            unlocks_list = json.loads(unlocks_list)
        except Exception:
            unlocks_list = []
    if not isinstance(unlocks_list, list):
        unlocks_list = []

    def is_target_unlock(u):
        if isinstance(u, dict):
            for k in ("defID", "ReferencedDefinitionID", "ID", "id"):
                if extract_id(u.get(k)) in ALL_TARGET_UNLOCK_IDS:
                    return True
            return False
        return extract_id(u) in ALL_TARGET_UNLOCK_IDS

    if enabled:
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
                    "ID": u_id,
                })
        return unlocks_list
    return [u for u in unlocks_list if not is_target_unlock(u)]


def sync_christmas_event_item(inventory, active: bool, highest_ftue_level: int = 0) -> list:
    """Single source of truth for patching SpecialEventItem 110000 into INVENTORY."""
    if isinstance(inventory, str):
        try:
            inventory = json.loads(inventory)
        except Exception:
            inventory = []
    if not isinstance(inventory, list):
        inventory = []

    inventory = [
        i for i in inventory
        if not (
            isinstance(i, dict) and (
                i.get("Definition") == 110000
                or i.get("ID") == 99001100
                or "SpecialEventItem" in str(i.get("$type"))
            )
        )
    ]
    is_ftue_completed = int(highest_ftue_level or 0) >= 999999
    inventory.append({
        "$type": "Kampai.Game.SpecialEventItem, Assembly-CSharp",
        "Definition": 110000,
        "ID": 99001100,
        "HasEnded": not (bool(active) and is_ftue_completed),
    })
    return inventory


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
            unlocks_list = sync_limited_building_unlocks(row["unlocks"], bool(val_int))
            conn.execute("UPDATE players SET unlocks = ? WHERE uid = ?", (json.dumps(unlocks_list), master_uid))

    conn.commit()
    conn.close()
    return True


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
    incoming_unlocks = sync_limited_building_unlocks(player_data.get('unlocks', []), bool(l_unlocked))

    # 3. Build fields
    fields = {
        'uid': record_uid,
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
        'DISCORD': player_data.get('discord_info', row.get('DISCORD', '') if row else ''),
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
        "playtime": int(r.get("totalAccumulatedGameplayDuration") or 0),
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
            "playtime": int(r.get("totalAccumulatedGameplayDuration") or 0),
            "discord_linked": bool(discord_id),
            "discord_username": discord_username,
            "last_updated": r.get("last_updated") or "",
            "_distance": distance,
        })

    matches.sort(key=lambda m: (m["_distance"], -m["playtime"]))
    for m in matches:
        m.pop("_distance", None)
    return matches[:limit]
