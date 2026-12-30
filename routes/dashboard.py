from flask import Blueprint, jsonify, request, render_template, Response
import json
import os
import time
from utils.db import (
    get_db_connection, DEFINITIONS_PATH, resolve_master_uid,
    _parse_inventory_stats, check_and_generate_social_events,
    get_player_event_flags, player_has_christmas_minion, set_player_event_flag,
    get_player_island_stats, get_open_tse_party_requests, link_discord_direct,
    get_active_tse_event_id, get_tse_team_for_user, relaunch_tse_orderboard,
    create_tse_team_for_user, create_tse_party_request,
    get_discord_account_details, link_uid_to_discord_account,
    unlink_uid_from_discord_account, get_uid_by_discord_id, release_device_session,
)
from config import Config

dashboard_bp = Blueprint('dashboard', __name__)

EMPTY_PLAYER_JSON = getattr(Config, 'EMPTY_PLAYER_PATH', os.path.join(os.path.dirname(__file__), '..', 'data', 'empty_player.json'))
if not os.path.exists(EMPTY_PLAYER_JSON):
    EMPTY_PLAYER_JSON = os.path.join(os.path.dirname(__file__), '..', 'empty_player.json')

_LOC_CACHE = None
_EVENT_FLAG_LABELS = {
    "christmas_event_active": ("enabled", "disabled", "Christmas Event"),
    "limited_buildings_unlocked": ("unlocked", "relocked", "Special Event Buildings"),
    "holiday_offer_active": ("active", "hidden", "Holiday Offer"),
}


def gen_token(uid):
    return f"tok_{uid}"


def verify_session(data):
    uid = data.get('uid')
    if not uid:
        return False
    token = data.get('token')
    return token is None or token == gen_token(uid)


def _nocache(resp):
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    return resp


def _handle_event_flag(flag_name, toggle=False):
    data = request.json or {}
    if not verify_session(data):
        return jsonify({"error": "Unauthorized"}), 401
    uid = data.get('uid')
    if toggle:
        val = 0 if get_player_event_flags(uid).get(flag_name) else 1
    else:
        val = 1 if data.get('enabled') or data.get('active') else 0
    set_player_event_flag(uid, flag_name, val)
    on_lbl, off_lbl, title = _EVENT_FLAG_LABELS[flag_name]
    state = on_lbl if val else off_lbl
    verb = "are" if flag_name == "limited_buildings_unlocked" else "is"
    return jsonify({
        "status": "success",
        flag_name: bool(val),
        "msg": f"{title} {verb} now {state} for user {uid}!",
    })

@dashboard_bp.route('/dashboard', methods=['GET'])
def render_dashboard():
    return render_template('dashboard.html')

@dashboard_bp.route('/api/dashboard/login', methods=['POST'])
def dashboard_login():
    data = request.json
    uid_input = data.get('uid')
    pwd = data.get('password', '')
    
    # Resolve the actual UID in the database (handles consolidated/Discord linked accounts)
    master_uid = resolve_master_uid(uid_input)
    
    if not master_uid:
        return jsonify({"error": "Player not found. Login to the game first to create the account."}), 404
    
    conn = get_db_connection()
    row = conn.execute("SELECT password, custom_name, discord_username FROM players WHERE uid = ?", (master_uid,)).fetchone()
    
    if not row:
        conn.close()
        return jsonify({"error": "Player not found. Login to the game first to create the account."}), 404
    
    db_pwd = row['password']
    
    if db_pwd and db_pwd != pwd:
        conn.close()
        return jsonify({"error": "Incorrect password."}), 401
        
    conn.close()
    
    name = row['custom_name'] or row['discord_username'] or "Player"
    secured = bool(db_pwd)
    
    return jsonify({
        "msg": "Login successful",
        "token": gen_token(master_uid), # Use the actual master_uid for the session
        "name": name,
        "secured": secured,
        "resolved_uid": master_uid # Inform the UI about the resolved UID if needed
    })

@dashboard_bp.route('/api/dashboard/set_password', methods=['POST'])
def set_password():
    data = request.json
    if not verify_session(data): return jsonify({"error": "Unauthorized"})
    
    uid = data.get('uid')
    pwd = data.get('password')
    
    conn = get_db_connection()
    # Check if a password already exists
    row = conn.execute("SELECT password FROM players WHERE uid = ?", (uid,)).fetchone()
    if row and row['password']:
        conn.close()
        return jsonify({"error": "Profile is already secured."})
        
    conn.execute("UPDATE players SET password = ? WHERE uid = ?", (pwd, uid))
    conn.commit()
    conn.close()
    return jsonify({"msg": "Password updated successfully!"})

@dashboard_bp.route('/api/dashboard/reset_save', methods=['POST'])
def reset_save():
    data = request.json
    if not verify_session(data): return jsonify({"error": "Unauthorized"})
    uid = data.get('uid')
    
    try:
        with open(EMPTY_PLAYER_JSON, 'r') as f:
            empty_data = json.load(f)
            inventory_str = json.dumps(empty_data.get('inventory', {}))
    except Exception as e:
        return jsonify({"error": f"Failed to read empty_player.json: {e}"})
        
    conn = get_db_connection()
    conn.execute('''
        UPDATE players 
        SET inventory = ?, DISCORD = '', discord_username = '', discord_avatar = '',
            custom_name = '', custom_avatar = '',
            totalAccumulatedGameplayDuration = 0,
            lastPlayedTime = 2000000000, last_updated = CURRENT_TIMESTAMP
        WHERE uid = ?
    ''', (inventory_str, uid))
    conn.commit()
    conn.close()
    
    return jsonify({"msg": "Save data has been successfully reset."})


@dashboard_bp.route('/api/dashboard/unlink_socials', methods=['POST'])
def unlink_socials():
    data = request.json
    if not verify_session(data): return jsonify({"error": "Unauthorized"})
    uid = data.get('uid')
    
    conn = get_db_connection()
    conn.execute("UPDATE players SET DISCORD = '', discord_username = '', discord_avatar = '' WHERE uid = ?", (uid,))
    conn.commit()
    conn.close()
    
    return jsonify({"msg": "Socials unlinked successfully."})

@dashboard_bp.route('/api/dashboard/update_profile', methods=['POST'])
def update_profile():
    data = request.json
    if not verify_session(data): return jsonify({"error": "Unauthorized"})
    uid = data.get('uid')
    
    c_name = data.get('custom_name')
    conn = get_db_connection()
    if c_name:
        conn.execute("UPDATE players SET name = ?, custom_name = ?, custom_avatar = ? WHERE uid = ?", 
                     (c_name, c_name, data.get('custom_avatar'), uid))
    else:
        conn.execute("UPDATE players SET custom_avatar = ? WHERE uid = ?", 
                     (data.get('custom_avatar'), uid))
    conn.commit()
    conn.close()
    return jsonify({"msg": "Profile updated successfully."})

@dashboard_bp.route('/api/dashboard/backup_save', methods=['GET'])
def backup_save():
    uid = request.args.get('uid')
    token = request.args.get('token')
    if token != gen_token(uid): return "Unauthorized", 401
    
    conn = get_db_connection()
    row = conn.execute("SELECT * FROM players WHERE uid = ?", (uid,)).fetchone()
    conn.close()
    
    if not row: return "Not Found", 404
    
    # Dump entire row as JSON
    d = dict(row)
    # Parse internally nested JSON for a cleaner export
    for k in ['inventory', 'purchasedSales', 'unlocks', 'DISCORD']:
        if d.get(k):
            try: d[k] = json.loads(d[k])
            except: pass
            
    return Response(json.dumps(d, indent=2), mimetype='application/json', headers={'Content-Disposition': f'attachment;filename=player_{uid}.json'})

@dashboard_bp.route('/api/dashboard/upload_save', methods=['POST'])
def upload_save():
    data = request.json
    if not verify_session(data): return jsonify({"error": "Unauthorized"})
    uid = data.get('uid')
    payload = data.get('payload', {})
    
    if not isinstance(payload, dict): return jsonify({"error": "Invalid payload"})
    
    # Map payload fields to DB columns
    json_fields = {
        'inventory': ['inventory'],
        'purchasedSales': ['purchasedSales', 'PurchasedSales', 'purchasedsales'],
        'unlocks': ['unlocks', 'Unlocks'],
        'triggers': ['triggers', 'Triggers'],
        'villainQueue': ['villainQueue', 'VillainQueue'],
        'pendingTransactions': ['pendingTransactions', 'PendingTransactions'],
        'socialRewards': ['socialRewards', 'SocialRewards'],
        'mtxPurchaseTracking': ['mtxPurchaseTracking', 'MtxPurchaseTracking'],
        'PlatformStoreTransactionIDs': ['PlatformStoreTransactionIDs'],
        'helpTipsTrackingData': ['helpTipsTrackingData']
    }
    
    primitive_fields = {
        'version': ['version'],
        'nextId': ['nextId'],
        'PlayerLevel': ['PlayerLevel', 'playerLevel', 'level'],
        'xp': ['xp', 'XP'],
        'totalAccumulatedGameplayDuration': ['totalAccumulatedGameplayDuration', 'total_gameplay_duration', 'Time_played'],
        'completedOrders': ['completedOrders'],
        'completedQuestsTotal': ['completedQuestsTotal'],
        'highestFtueLevel': ['highestFtueLevel'],
        'targetExpansionID': ['targetExpansionID']
    }
    
    fields_to_update = {}
    for db_col, keys in json_fields.items():
        for k in keys:
            if k in payload:
                val = payload[k]
                fields_to_update[db_col] = json.dumps(val) if not isinstance(val, str) else val
                break

    for db_col, keys in primitive_fields.items():
        for k in keys:
            if k in payload:
                fields_to_update[db_col] = payload[k]
                break

    # Always ensure lastPlayedTime is set to a future timestamp (2000000000) so server save overrides local device save
    fields_to_update['lastPlayedTime'] = 2000000000
    # Always keep pendingTransactions empty
    fields_to_update['pendingTransactions'] = '[]'

    conn = get_db_connection()
    set_clauses = [f"{k} = ?" for k in fields_to_update.keys()]
    set_clauses.append("last_updated = CURRENT_TIMESTAMP")
    values = list(fields_to_update.values()) + [uid]
    
    query = f"UPDATE players SET {', '.join(set_clauses)} WHERE uid = ?"
    conn.execute(query, values)
    conn.commit()
    conn.close()
    
    return jsonify({"msg": "Save uploaded successfully! Timestamp updated to override local save."})


@dashboard_bp.route('/api/dashboard/migrate_save', methods=['POST'])
def migrate_save():
    data = request.json
    if not verify_session(data): return jsonify({"error": "Unauthorized"})
    
    uid = data.get('uid')
    target = data.get('target_uid')
    direction = data.get('direction')
    target_pwd = data.get('target_password', '')
    
    conn = get_db_connection()
    # Check target
    target_row = conn.execute("SELECT password, inventory FROM players WHERE uid = ?", (target,)).fetchone()
    if not target_row:
        conn.close()
        return jsonify({"error": "Target UID not found."})
        
    if target_row['password'] and target_row['password'] != target_pwd:
        conn.close()
        return jsonify({"error": "Incorrect password for target UID."})
        
    progress_cols = [
        'inventory', 'unlocks', 'purchasedSales', 'villainQueue', 'triggers',
        'totalAccumulatedGameplayDuration', 'PlayerLevel', 'xp',
        'completedOrders', 'highestFtueLevel'
    ]
    cols_str = ", ".join(progress_cols)
    current_row = conn.execute(f"SELECT {cols_str} FROM players WHERE uid = ?", (uid,)).fetchone()
    target_row_full = conn.execute(f"SELECT {cols_str} FROM players WHERE uid = ?", (target,)).fetchone()
    
    set_clause = ", ".join([f"{col} = ?" for col in progress_cols]) + ", lastPlayedTime = 2000000000, last_updated = CURRENT_TIMESTAMP"
    if direction == 'to':
        # current -> target
        values = [current_row[col] for col in progress_cols] + [target]
        conn.execute(f"UPDATE players SET {set_clause} WHERE uid = ?", values)
    elif direction == 'from':
        # target -> current
        values = [target_row_full[col] for col in progress_cols] + [uid]
        conn.execute(f"UPDATE players SET {set_clause} WHERE uid = ?", values)
    else:
        conn.close()
        return jsonify({"error": "Invalid direction."})
        
    conn.commit()
    conn.close()
    return jsonify({"msg": f"Save migrated successfully {direction} {target}."})

def get_loc_text(key):
    global _LOC_CACHE
    if _LOC_CACHE is None:
        base_dir = os.path.join(os.path.dirname(__file__), '..', 'loc_text')
        for fname in ('EN-US.json', 'EN.json'):
            loc_path = os.path.join(base_dir, fname)
            if os.path.exists(loc_path):
                try:
                    with open(loc_path, 'r', encoding='utf-8') as f:
                        _LOC_CACHE = json.load(f)
                        break
                except Exception:
                    pass
        if _LOC_CACHE is None:
            _LOC_CACHE = {}
    return _LOC_CACHE.get(key, key)

@dashboard_bp.route('/api/dashboard/inventory', methods=['GET'])
def inventory():
    uid = request.args.get('uid')
    token = request.args.get('token')
    if token != gen_token(uid): return jsonify({"error": "Unauthorized"})
    
    conn = get_db_connection()
    row = conn.execute("SELECT inventory FROM players WHERE uid = ?", (uid,)).fetchone()
    conn.close()
    
    if not row or not row['inventory']: return jsonify({"inventory": []})
    
    # Load definitions for nice names
    defs = {}
    try:
        with open(DEFINITIONS_PATH, 'r', encoding='utf-8') as f:
            d = json.load(f)
            for item in d.get('itemDefinitions', []):
                defs[item.get('id')] = item.get('localizedKey', f"Item {item.get('id')}")
            for item in d.get('currencyItemDefinitions', []):
                defs[item.get('id')] = item.get('localizedKey', f"Currency {item.get('id')}")
    except:
        pass

    inv_json = json.loads(row['inventory'])
    res = []
    
    if isinstance(inv_json, list):
        for item in inv_json:
            item_def = item.get('Definition')
            amount = item.get('Quantity')
            if item_def is not None and amount is not None:
                loc_key = defs.get(item_def, f"Item {item_def}")
                name = get_loc_text(loc_key)
                res.append({"id": item_def, "name": name, "amount": amount})
    elif isinstance(inv_json, dict):
        for item_id, amount in inv_json.items():
            if not str(item_id).isdigit():
                continue
            item_id = int(item_id)
            loc_key = defs.get(item_id, f"Item {item_id}")
            name = get_loc_text(loc_key)
            res.append({"id": item_id, "name": name, "amount": amount})
        
    return jsonify({"inventory": res})

@dashboard_bp.route('/api/dashboard/update_inventory_item', methods=['POST'])
def update_inventory_item():
    data = request.json
    if not verify_session(data): return jsonify({"error": "Unauthorized"})
    
    uid = data.get('uid')
    item_id = int(data.get('item_id'))
    amount = int(data.get('amount') or 0)
    action = data.get('action') # 'update' or 'delete'
    
    conn = get_db_connection()
    row = conn.execute("SELECT inventory FROM players WHERE uid = ?", (uid,)).fetchone()
    
    if not row:
        conn.close()
        return jsonify({"error": "Player not found."})
        
    inv_json = json.loads(row['inventory'])
    
    if isinstance(inv_json, list):
        found = False
        for i in range(len(inv_json)-1, -1, -1):
            if inv_json[i].get('Definition') == item_id:
                if action == 'delete':
                    del inv_json[i]
                else:
                    inv_json[i]['Quantity'] = amount
                found = True
        
        if not found and action != 'delete':
            # Need a fake ID, maybe max + 1
            max_id = max([x.get('ID', 0) for x in inv_json]) if len(inv_json) > 0 else 0
            inv_json.append({"ID": max_id + 1, "Definition": item_id, "Quantity": amount})
    elif isinstance(inv_json, dict):
        if action == 'delete':
            inv_json.pop(str(item_id), None)
        else:
            inv_json[str(item_id)] = amount
            
    conn.execute("UPDATE players SET inventory = ? WHERE uid = ?", (json.dumps(inv_json), uid))
    conn.commit()
    conn.close()
    
    return jsonify({"msg": "Inventory updated display refreshed!"})

# --- ADMIN DASHBOARD ---
def verify_admin_token(token):
    return token == f"tok_admin_{Config.ADMIN_PASSWORD}"

def require_admin():
    # Helper to check token from either headers, JSON body, or query params
    token = request.headers.get("Authorization")
    if not token and request.is_json:
        try:
            token = request.json.get("token")
        except:
            pass
    if not token:
        token = request.args.get("token")
    
    if token and token.startswith("Bearer "):
        token = token[7:]
        
    if not verify_admin_token(token):
        return False
    return True

@dashboard_bp.route('/admin', methods=['GET'])
def render_admin_dashboard():
    return render_template('admin.html')

@dashboard_bp.route('/api/admin/login', methods=['POST'])
def admin_login():
    data = request.json or {}
    password = data.get("password", "")
    if password == Config.ADMIN_PASSWORD:
        return jsonify({
            "status": "success",
            "token": f"tok_admin_{Config.ADMIN_PASSWORD}"
        })
    return jsonify({"error": "Invalid admin password."}), 401

@dashboard_bp.route('/api/admin/players', methods=['GET'])
def admin_players():
    if not require_admin():
        return jsonify({"error": "Unauthorized"}), 401
        
    conn = get_db_connection()
    rows = conn.execute('''
        SELECT uid, name, PlayerLevel, xp, totalAccumulatedGameplayDuration, discord_username, discord_avatar, last_updated, inventory
        FROM players
        ORDER BY last_updated DESC
    ''').fetchall()
    conn.close()
    
    players = []
    for r in rows:
        _, _, _, _, inv_level, inv_xp = _parse_inventory_stats(r["inventory"])
        players.append({
            "uid": r["uid"],
            "name": r["name"] or "Player",
            "level": inv_level if inv_level > 0 else (r["PlayerLevel"] or 1),
            "xp": inv_xp if inv_xp > 0 else (r["xp"] or 0),
            "playtime": r["totalAccumulatedGameplayDuration"] or 0,
            "discord_username": r["discord_username"] or "",
            "discord_avatar": r["discord_avatar"] or "",
            "last_updated": r["last_updated"]
        })
    return jsonify(players)

@dashboard_bp.route('/api/admin/shop_schedule', methods=['GET'])
def admin_get_shop_schedule():
    if not require_admin():
        return jsonify({"error": "Unauthorized"}), 401
        
    schedule = {"active_packs": {}, "default_min_level": 0, "default_max_purchases": 1, "global_end_utc": 2000000000}
    if os.path.exists(Config.SCHEDULE_PATH):
        try:
            with open(Config.SCHEDULE_PATH, 'r') as f:
                schedule = json.load(f)
        except Exception as e:
            print(f"[ADMIN] Error reading schedule: {e}")
            
    # Also fetch all available sale pack definitions from definitions.json to allow selecting them
    pack_options = []
    if os.path.exists(DEFINITIONS_PATH):
        try:
            with open(DEFINITIONS_PATH, 'r') as f:
                defs = json.load(f)
                # Parse all packs
                for pack in defs.get('salePackDefinitions', []):
                    pack_options.append({
                        "id": str(pack.get("id")),
                        "name": pack.get("localizedKey", f"Pack {pack.get('id')}")
                    })
                for pack in defs.get('storeItemDefinitions', []):
                    pack_options.append({
                        "id": str(pack.get("id")),
                        "name": pack.get("localizedKey", f"Store Item {pack.get('id')}")
                    })
        except Exception as e:
            print(f"[ADMIN] Error reading pack definitions: {e}")
            
    return jsonify({
        "schedule": schedule,
        "available_packs": pack_options
    })

@dashboard_bp.route('/api/admin/shop_schedule', methods=['POST'])
def admin_save_shop_schedule():
    if not require_admin():
        return jsonify({"error": "Unauthorized"}), 401
        
    data = request.json or {}
    schedule_data = data.get("schedule")
    if not schedule_data:
        return jsonify({"error": "Missing schedule data"}), 400
        
    try:
        os.makedirs(os.path.dirname(Config.SCHEDULE_PATH), exist_ok=True)
        with open(Config.SCHEDULE_PATH, 'w') as f:
            json.dump(schedule_data, f, indent=2)
        return jsonify({"msg": "Shop schedule saved successfully!"})
    except Exception as e:
        return jsonify({"error": f"Failed to save schedule: {e}"}), 500

@dashboard_bp.route('/api/admin/social_events', methods=['GET'])
def admin_get_social_events():
    if not require_admin():
        return jsonify({"error": "Unauthorized"}), 401
        
    events = []
    if os.path.exists(DEFINITIONS_PATH):
        try:
            with open(DEFINITIONS_PATH, 'r') as f:
                events = json.load(f).get('timedSocialEventDefinitions', [])
        except Exception as e:
            print(f"[ADMIN] Error reading social events: {e}")
    return jsonify({"events": events, "now": int(time.time())})

@dashboard_bp.route('/api/admin/social_events/regenerate', methods=['POST'])
def admin_regenerate_social_events():
    if not require_admin():
        return jsonify({"error": "Unauthorized"}), 401
        
    try:
        if os.path.exists(DEFINITIONS_PATH):
            with open(DEFINITIONS_PATH, 'r') as f:
                d = json.load(f)
            d["timedSocialEventDefinitions"] = []
            with open(DEFINITIONS_PATH, 'w') as f:
                json.dump(d, f, indent=2)
        check_and_generate_social_events()
        return jsonify({"msg": "Social events successfully regenerated!"})
    except Exception as e:
        return jsonify({"error": f"Failed to regenerate: {e}"}), 500

@dashboard_bp.route('/api/dashboard/player_events_status', methods=['GET'])
def player_events_status():
    uid = request.args.get('uid')
    if request.args.get('token') != gen_token(uid): return jsonify({"error": "Unauthorized"}), 401
    flags = get_player_event_flags(uid)
    return _nocache(jsonify({
        "christmas_event_active": bool(flags.get("christmas_event_active")),
        "limited_buildings_unlocked": bool(flags.get("limited_buildings_unlocked")),
        "holiday_offer_active": bool(flags.get("holiday_offer_active")),
        "christmas_minion_owned": bool(player_has_christmas_minion(uid)),
    }))

@dashboard_bp.route('/api/dashboard/trigger_christmas_minion', methods=['POST'])
def trigger_christmas_minion():
    data = request.json or {}
    if not verify_session(data): return jsonify({"error": "Unauthorized"}), 401
    uid = data.get('uid')
    if player_has_christmas_minion(uid):
        return jsonify({
            "status": "already_owned",
            "christmas_minion_owned": True,
            "holiday_offer_active": False,
            "msg": "Christmas Minion is already in your inventory or on your island!"
        })
    set_player_event_flag(uid, "holiday_offer_active", 1)
    return jsonify({
        "status": "success",
        "christmas_minion_owned": False,
        "holiday_offer_active": True,
        "msg": "Christmas Minion Offer activated! Check the in-game store / popups to claim your minion."
    })

@dashboard_bp.route('/api/dashboard/set_christmas_event', methods=['POST'])
def set_christmas_event():
    return _handle_event_flag("christmas_event_active", toggle=False)

@dashboard_bp.route('/api/dashboard/set_limited_buildings', methods=['POST'])
def set_limited_buildings():
    return _handle_event_flag("limited_buildings_unlocked", toggle=False)

@dashboard_bp.route('/api/dashboard/set_holiday_offer', methods=['POST'])
def set_holiday_offer():
    return _handle_event_flag("holiday_offer_active", toggle=False)

@dashboard_bp.route('/api/dashboard/toggle_christmas_event', methods=['POST'])
def toggle_christmas_event():
    return _handle_event_flag("christmas_event_active", toggle=True)

@dashboard_bp.route('/api/dashboard/toggle_limited_buildings', methods=['POST'])
def toggle_limited_buildings():
    return _handle_event_flag("limited_buildings_unlocked", toggle=True)

@dashboard_bp.route('/api/dashboard/toggle_holiday_offer', methods=['POST'])
def toggle_holiday_offer():
    return _handle_event_flag("holiday_offer_active", toggle=True)


@dashboard_bp.route('/api/dashboard/profile_status', methods=['GET'])
def dashboard_profile_status():
    uid = request.args.get('uid')
    if not uid or request.args.get('token') != gen_token(uid):
        return jsonify({"error": "Unauthorized"}), 401
    stats = get_player_island_stats(uid)
    if not stats:
        return jsonify({"error": "Player not found"}), 404
    return _nocache(jsonify({
        "stats": stats,
        "open_parties_count": len(get_open_tse_party_requests()),
        "server_version": Config.SERVER_VERSION,
    }))


@dashboard_bp.route('/api/dashboard/discord_auth_result', methods=['GET'])
def dashboard_discord_auth_result():
    from routes.user import pending_dashboard_auth, PENDING_DISCORD_TTL_SECONDS
    nonce = request.args.get('nonce', '').strip()
    now = time.time()
    for k in [k for k, v in list(pending_dashboard_auth.items()) if now - v.get('ts', 0) > PENDING_DISCORD_TTL_SECONDS]:
        pending_dashboard_auth.pop(k, None)

    entry = pending_dashboard_auth.get(nonce)
    if not entry:
        return jsonify({"error": "Discord login session expired or not found."}), 404
    if entry.get("status") != "conflict":
        pending_dashboard_auth.pop(nonce, None)
    return jsonify(entry)


@dashboard_bp.route('/api/dashboard/discord_resolve_conflict', methods=['POST'])
def dashboard_discord_resolve_conflict():
    from routes.user import pending_dashboard_auth
    data = request.json or {}
    if not verify_session(data):
        return jsonify({"error": "Unauthorized"}), 401

    uid, nonce, action = data.get('uid'), data.get('nonce', ''), data.get('action', '')
    entry = pending_dashboard_auth.get(nonce)
    if not entry or entry.get("status") != "conflict":
        return jsonify({"error": "Conflict session expired."}), 404

    if action == "move_to_current":
        ok, status_code, info = link_discord_direct(
            uid, entry["discord_id"], entry.get("discord_username", ""), entry.get("discord_avatar", ""), force=True
        )
        pending_dashboard_auth.pop(nonce, None)
        if not ok:
            return jsonify({"error": f"Failed to link: {status_code}"}), 400
        return jsonify({
            "status": "linked",
            "uid": info.get("uid", uid),
            "msg": f"Discord @{entry.get('discord_username', '')} is now linked to this save!"
        })
    if action == "switch_to_existing":
        conflict_uid = entry.get("conflict_uid")
        pending_dashboard_auth.pop(nonce, None)
        stats = get_player_island_stats(conflict_uid)
        return jsonify({
            "status": "switched",
            "uid": conflict_uid,
            "token": gen_token(conflict_uid),
            "name": stats["name"] if stats else "Player",
            "secured": stats["has_password"] if stats else False,
            "msg": f"Switched to save {conflict_uid}!"
        })
    pending_dashboard_auth.pop(nonce, None)
    return jsonify({"status": "cancelled", "msg": "Discord link cancelled."})


@dashboard_bp.route('/api/dashboard/tse_status', methods=['GET'])
def dashboard_tse_status():
    uid = request.args.get('uid')
    if not uid or request.args.get('token') != gen_token(uid):
        return jsonify({"error": "Unauthorized"}), 401
    event_id = get_active_tse_event_id()
    team, reward_claimed = get_tse_team_for_user(event_id, uid)
    return _nocache(jsonify({
        "event_id": event_id,
        "team": {
            "team_id": team["id"],
            "member_count": len(team["members"]),
            "members": [m.get("name") or m.get("userId") for m in team["members"]],
            "orders_completed": len(team.get("orderProgress") or []),
            "reward_claimed": bool(reward_claimed),
        } if team else None
    }))


@dashboard_bp.route('/api/dashboard/relaunch_tse_orderboard', methods=['POST'])
def dashboard_relaunch_tse_orderboard():
    data = request.json or {}
    if not verify_session(data):
        return jsonify({"error": "Unauthorized"}), 401
    uid = data.get('uid')
    event_id = int(data.get('event_id') or 0) or get_active_tse_event_id()
    team = relaunch_tse_orderboard(event_id, uid)
    team_id = team['id']
    return jsonify({
        "msg": f"Fresh Team Orderboard #{team_id} launched! Reopen the Team Orderboard in-game (or restart) to start.",
        "team_id": team_id,
        "event_id": event_id,
    })


@dashboard_bp.route('/api/dashboard/request_tse_party', methods=['POST'])
def dashboard_request_tse_party():
    data = request.json or {}
    if not verify_session(data):
        return jsonify({"error": "Unauthorized"}), 401
    uid = data.get('uid')
    message = (data.get('message') or '').strip()[:200]
    event_id = int(data.get('event_id') or 0) or get_active_tse_event_id()
    team, _ = get_tse_team_for_user(event_id, uid)
    if not team:
        team, _ = create_tse_team_for_user(event_id, uid)
    team_id = team['id']
    _, created = create_tse_party_request(event_id, team_id, uid, message)
    msg = (
        f"Party request #{team_id} posted! Discord players can now join your Social Event team."
        if created else f"Party request for team #{team_id} is already open!"
    )
    return jsonify({"msg": msg, "team_id": team_id, "event_id": event_id})


def _verify_discord_dash(discord_id, discord_token):
    return bool(discord_id and discord_token == f"tok_discord_{discord_id}")


@dashboard_bp.route('/api/dashboard/discord_account', methods=['GET'])
def dashboard_discord_account():
    discord_id = request.args.get('discord_id', '').strip()
    if not _verify_discord_dash(discord_id, request.args.get('discord_token', '').strip()):
        return jsonify({"error": "Unauthorized"}), 401
    details = get_discord_account_details(discord_id)
    if not details:
        return jsonify({"linked": False, "master_uid": None, "token": None, "linked_uids": [], "devices": [], "active_session": None, "stats": None})
    return jsonify({
        "linked": True,
        "master_uid": details["master_uid"],
        "token": gen_token(details["master_uid"]),
        "linked_uids": details["linked_uids"],
        "devices": details["devices"],
        "active_session": details["active_session"],
        "stats": details["stats"],
    })


@dashboard_bp.route('/api/dashboard/discord_link_uid', methods=['POST'])
def dashboard_discord_link_uid():
    data = request.json or {}
    discord_id = str(data.get('discord_id') or '').strip()
    if not _verify_discord_dash(discord_id, str(data.get('discord_token') or '').strip()):
        return jsonify({"error": "Unauthorized"}), 401
    target_uid = str(data.get('target_uid') or '').strip()
    if not target_uid:
        return jsonify({"error": "Please enter a UID."}), 400
    ok, status, info = link_uid_to_discord_account(
        discord_id,
        str(data.get('discord_username') or ''),
        str(data.get('discord_avatar') or ''),
        target_uid,
        password=str(data.get('password') or ''),
        keep_save_of=str(data.get('keep_save_of') or 'ask'),
    )
    if not ok:
        if status == "choose_save":
            return jsonify({"status": "choose_save", **info})
        err_map = {
            "not_found": "UID not found in database. Launch the game online with that UID first.",
            "wrong_password": "Incorrect password for that UID.",
            "linked_to_other_discord": "That UID is already linked to a different Discord account.",
        }
        return jsonify({"error": err_map.get(status, f"Could not link UID ({status}).")}), 400
    master_uid = info.get("master_uid")
    return jsonify({"status": status, "master_uid": master_uid, "token": gen_token(master_uid) if master_uid else None, "msg": f"UID {target_uid} is now linked to your shared save!"})


@dashboard_bp.route('/api/dashboard/discord_unlink_uid', methods=['POST'])
def dashboard_discord_unlink_uid():
    data = request.json or {}
    discord_id = str(data.get('discord_id') or '').strip()
    if not _verify_discord_dash(discord_id, str(data.get('discord_token') or '').strip()):
        return jsonify({"error": "Unauthorized"}), 401
    target_uid = str(data.get('target_uid') or '').strip()
    if not target_uid:
        return jsonify({"error": "Missing target_uid."}), 400
    ok, status = unlink_uid_from_discord_account(discord_id, target_uid)
    if not ok:
        return jsonify({"error": f"Could not unlink UID ({status})."}), 400
    new_master = get_uid_by_discord_id(discord_id)
    return jsonify({"status": status, "master_uid": new_master, "token": gen_token(new_master) if new_master else None, "msg": f"UID {target_uid} unlinked from your Discord account."})


@dashboard_bp.route('/api/dashboard/discord_release_session', methods=['POST'])
def dashboard_discord_release_session():
    data = request.json or {}
    uid = data.get('uid')
    discord_id = str(data.get('discord_id') or '').strip()
    if not (verify_session(data) or _verify_discord_dash(discord_id, str(data.get('discord_token') or '').strip())):
        return jsonify({"error": "Unauthorized"}), 401
    target = uid or (get_uid_by_discord_id(discord_id) if discord_id else None)
    if not target:
        return jsonify({"error": "No save linked."}), 404
    release_device_session(target)
    return jsonify({"msg": "Active device session lock released! You can now log in from another device."})




