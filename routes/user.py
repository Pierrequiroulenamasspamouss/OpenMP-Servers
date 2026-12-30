from flask import Blueprint, request, jsonify, redirect, render_template
from datetime import datetime, timedelta
import uuid
import os
import json
import time
import requests
from urllib.parse import quote
from config import Config
from utils.db import (
    player_exists, get_uid_by_discord_id, primary_uid, resolve_master_uid,
    get_db_connection, link_discord_direct, get_player_island_stats,
    check_and_acquire_device_session, record_player_device,
)

PENDING_DISCORD_TTL_SECONDS = 3600  # 1 hour

user_bp = Blueprint('user', __name__)
pending_discord_logins = {}
pending_dashboard_auth = {}


def _pop_pending_discord_profile(user_id, external_id=""):
    raw = pending_discord_logins.pop(user_id, None)
    profile = raw['profile'] if isinstance(raw, dict) and 'profile' in raw else (raw or {})
    if not profile and external_id:
        for p_raw in pending_discord_logins.values():
            p_profile = p_raw['profile'] if isinstance(p_raw, dict) and 'profile' in p_raw else (p_raw or {})
            if str(p_profile.get('id')) == str(external_id):
                return p_profile
    return profile

def _extract_device_info(req, data):
    ua = req.headers.get("User-Agent", "")
    ua_lower = ua.lower()
    platform = (
        data.get("platform")
        or data.get("deviceType")
        or data.get("os")
        or req.headers.get("X-Platform")
        or ""
    )
    if not platform:
        if "android" in ua_lower:
            platform = "Android"
        elif "iphone" in ua_lower or "ipad" in ua_lower or "ios" in ua_lower:
            platform = "iOS"
        elif "windows" in ua_lower:
            platform = "Windows"
        elif "mac" in ua_lower:
            platform = "macOS"
        elif "unity" in ua_lower:
            platform = "UnityClient"
        else:
            platform = "Unknown"

    forwarded = req.headers.get("X-Forwarded-For", "")
    ip = forwarded.split(",")[0].strip() if forwarded else (req.remote_addr or "")

    return {
        "platform": platform,
        "model": data.get("deviceModel") or data.get("model") or data.get("hardware") or "",
        "os_version": data.get("osVersion") or data.get("operatingSystem") or "",
        "client_version": data.get("clientVersion") or data.get("version") or req.headers.get("X-Client-Version") or "",
        "device_id": data.get("deviceId") or data.get("deviceUniqueIdentifier") or data.get("udid") or "",
        "user_agent": ua,
        "ip": ip,
    }


@user_bp.route('/rest/user/login', methods=['POST'])
@user_bp.route('/rest/user/session', methods=['POST'])
def login():
    try:
        data = request.get_json(force=True, silent=True) or {}
    except Exception:
        data = {}
    
    print(f"[LOGIN] Raw Request Data: {request.data.decode('utf-8', errors='ignore')}")
    from utils.db import primary_uid
    uid_str = primary_uid(data.get('userId', data.get('UserID', '1000000000'))) or '1000000000'
    
    # Check if this user already has an entry in the database
    is_new = not player_exists(uid_str)
    
    print(f"[LOGIN] UserID={uid_str} | isNewUser={is_new}")

    if not is_new:
        dev_info = _extract_device_info(request, data)
        dev_key = dev_info["device_id"] or f"{dev_info['platform']}|{dev_info['model']}|{dev_info['user_agent']}"
        dev_label = f"{dev_info['platform']} ({dev_info['model']})" if dev_info["model"] else dev_info["platform"]
        try:
            from utils.db import check_and_acquire_device_session, record_player_device
            allowed, active_info = check_and_acquire_device_session(uid_str, dev_key, device_label=dev_label)
            if not allowed:
                print(f"[LOGIN] Rejected concurrent login for {uid_str} from {dev_label}; active={active_info}", flush=True)
                return jsonify({
                    "error": {
                        "code": 409,
                        "responseCode": 409,
                        "message": "CONCURRENT_LOGIN",
                        "description": "Account is currently active on another device. Close the other session or release it from the Dashboard.",
                        "details": active_info or {},
                    }
                }), 409
            record_player_device(uid_str, dev_info)
        except Exception as e:
            print(f"[LOGIN] Device log error: {e}", flush=True)
    
    # Fetch existing social identities to prevent NRE in client
    from utils.db import get_db_connection, resolve_master_uid
    conn = get_db_connection()
    master_uid = resolve_master_uid(uid_str, conn)
    social_identities = []
    if master_uid:
        row = conn.execute("SELECT DISCORD FROM players WHERE uid = ?", (master_uid,)).fetchone()
        if row and row['DISCORD']:
            try:
                d = json.loads(row['DISCORD'])
                social_identities.append({
                    "id": d.get('id'),
                    "externalId": d.get('id'),
                    "userId": uid_str,
                    "type": 4 # facebook (mocked)
                })
            except Exception:
                pass
    conn.close()

    return jsonify({
        "userId": uid_str, 
        "sessionId": str(uuid.uuid4()),
        "synergyId": f"syn_{uid_str}",
        "isNewUser": is_new, 
        "isTester": True, 
        "country": "US",
        "tosVersion": "1.0", 
        "privacyVersion": "1.0",
        "socialIdentities": social_identities
    })

@user_bp.route('/rest/user/register', methods=['POST'])
def register():
    try:
        data = request.get_json(force=True, silent=True) or {}
    except Exception:
        data = {}
        
    # Check if a client-provided UID is present (used for offline-to-online transition)
    requested_uid = data.get('userId')
    if requested_uid:
        new_id_str = requested_uid
        print(f"[REGISTER] Using requested UserID={new_id_str}")
    else:
        new_numeric_id = 1000000000 + int(uuid.uuid4().int % 2000000000)
        new_id_str = str(new_numeric_id)
        print(f"[REGISTER] Generated UserID={new_id_str}", flush=True)
    
    return jsonify({
        "userId": new_id_str,
        "sessionId": str(uuid.uuid4()),
        "id": new_id_str,
        "externalId": new_id_str,
        "synergyId": f"syn_{new_id_str}",
        "secret": "mock",
        "sessionKey": "mock",
        "isNewUser": True,
        "isTester": True,
        "country": "US",
        "type": 0
    })

# TSE routes moved to routes/game.py

@user_bp.route('/rest/v2/user/<user_id>/identity', methods=['POST'])
def link_identity(user_id):
    """
    Account linking with conflict detection.
    Expects AccountLinkRequest: { "credentials": "...", "externalId": "...", "identityType": "..." }
    Returns UserIdentity on success, or 409 with AccountLinkErrorResponse if already linked.
    """
    from utils.db import resolve_master_uid, get_db_connection
    try:
        data = request.get_json(force=True, silent=True) or {}
    except Exception:
        data = {}
        
    external_id = data.get('externalId', '')
    identity_type = data.get('identityType', 'discord')
    
    print(f"[IDENTITY] Linking user {user_id} with {identity_type} ID {external_id}")
    
    # Check if this external ID is already linked to a DIFFERENT player
    master_uid = resolve_master_uid(user_id) or str(user_id)
    
    if identity_type in ['discord', 'facebook'] and external_id:
        existing_uid = get_uid_by_discord_id(external_id)
        if existing_uid and existing_uid != master_uid:
            # This Discord account is already linked to another player
            print(f"[IDENTITY] CONFLICT: Discord {external_id} already linked to {existing_uid}, requesting user is {master_uid}")
            return jsonify({
                "error": {
                    "code": 409,
                    "responseCode": 409,
                    "message": "CONFLICT",
                    "description": "Social account already linked to another user",
                    "details": {
                        "conflictType": str(identity_type),
                        "conflictUserId": str(existing_uid),
                        "conflictIdentityId": str(external_id)
                    },
                    "exceptionDetails": ""
                }
            }), 409
    
    # No conflict — link normally
    if identity_type in ['discord', 'facebook'] and external_id:
        profile = _pop_pending_discord_profile(user_id, external_id)
        link_discord_direct(master_uid, external_id, profile.get('username', ''), profile.get('avatar', ''), force=False)
    
    return jsonify({
        "userId": primary_uid(user_id),
        "externalId": data.get('externalId', 'mock_external_id'),
        "type": identity_type,
        "id": data.get('externalId', 'mock_external_id')
    })

@user_bp.route('/rest/v2/user/<user_id>/identity/<anon_id>', methods=['POST'])
def relink_identity_forward(user_id, anon_id):
    """Forward re-link: current player takes over the linked account's data."""
    data = request.get_json(force=True, silent=True) or {}
    to_user_id = data.get('toUserId', '')
    external_id = data.get('externalId', '')
    identity_type = data.get('identityType', 'discord')
    print(f"[RELINK-FORWARD] User {user_id} wants to take over account from {to_user_id} (Discord: {external_id})")
    
    conn = get_db_connection()
    current_master = resolve_master_uid(user_id, conn) or str(user_id)
    conflict_master = resolve_master_uid(to_user_id, conn) or str(to_user_id)
    
    if conflict_master and conflict_master != current_master:
        conflict_row = conn.execute("SELECT DISCORD FROM players WHERE uid = ?", (conflict_master,)).fetchone()
        if identity_type in ('discord', 'facebook') and conflict_row and conflict_row['DISCORD']:
            try:
                d = json.loads(conflict_row['DISCORD'])
                uids = set(d.get('uids', []))
                for u in (*current_master.split(','), *user_id.split(',')):
                    uids.add(u.strip())
                d['uids'] = sorted(uids)
                conn.execute("UPDATE players SET DISCORD = ?, last_updated = CURRENT_TIMESTAMP WHERE uid = ?", (json.dumps(d), conflict_master))
            except Exception:
                pass
        conn.execute("DELETE FROM players WHERE uid = ?", (current_master,))
        conn.commit()
        print(f"[RELINK-FORWARD] Merged UID {user_id} into master record {conflict_master}")
    conn.close()
    return jsonify({"userId": primary_uid(conflict_master), "externalId": external_id, "type": identity_type, "id": external_id})


@user_bp.route('/rest/v2/user/<user_id>/identity/<anon_id>/reverseLink', methods=['POST'])
def relink_identity_reverse(user_id, anon_id):
    """Reverse re-link: current player keeps their own data and takes the Discord link."""
    data = request.get_json(force=True, silent=True) or {}
    to_user_id = data.get('toUserId', '')
    external_id = data.get('externalId', '')
    identity_type = data.get('identityType', 'discord')
    print(f"[RELINK-REVERSE] User {user_id} keeps their data. Discord moves from {to_user_id} to {user_id}")
    
    conn = get_db_connection()
    conflict_master = resolve_master_uid(to_user_id, conn) or str(to_user_id)
    conn.execute("UPDATE players SET DISCORD = '', discord_username = '', discord_avatar = '', last_updated = CURRENT_TIMESTAMP WHERE uid = ?", (conflict_master,))
    master_uid = resolve_master_uid(user_id, conn) or str(user_id)
    profile = _pop_pending_discord_profile(user_id, external_id)
    conn.execute(
        "UPDATE players SET DISCORD = ?, discord_username = ?, discord_avatar = ?, last_updated = CURRENT_TIMESTAMP WHERE uid = ?",
        (json.dumps({"id": external_id, "uids": [str(user_id)]}), profile.get('username', ''), profile.get('avatar', ''), master_uid),
    )
    conn.commit()
    conn.close()
    return jsonify({"userId": primary_uid(user_id), "externalId": external_id, "type": identity_type, "id": external_id})


@user_bp.route('/rest/v2/user/<user_id>/discord/unlink', methods=['POST'])
def unlink_discord(user_id):
    """Unlinks Discord from a player account, keeping progress intact."""
    master_uid = resolve_master_uid(user_id) or str(user_id)
    print(f"[IDENTITY] UNLINKING Discord from user {master_uid}")
    conn = get_db_connection()
    conn.execute("UPDATE players SET DISCORD = '', discord_username = '', discord_avatar = '', last_updated = CURRENT_TIMESTAMP WHERE uid = ?", (master_uid,))
    if ',' in master_uid:
        conn.execute("UPDATE players SET uid = ? WHERE uid = ?", (str(user_id), master_uid))
    conn.commit()
    conn.close()
    return jsonify({"success": True, "userId": primary_uid(user_id)})


@user_bp.route('/token', methods=['POST'])
def get_dcn_token():
    expires_str = (datetime.now() + timedelta(hours=24)).strftime('%Y-%m-%dT%H:%M:%S')
    return jsonify({"Token": "mock_dcn_token_12345", "Expires_In": expires_str})

# --- DISCORD LIVE LOGIN ---
def get_discord_config():
    return {
        'DISCORD_CLIENT_ID': os.getenv('DISCORD_CLIENT_ID', '1576400682637066250'),
        'DISCORD_CLIENT_SECRET': os.getenv('DISCORD_CLIENT_SECRET', ''),
        'DISCORD_REDIRECT_URI': os.getenv('DISCORD_REDIRECT_URI', 'http://localhost:44733/auth/discord/callback'),
        'DISCORD_REDIRECT_URI_public': os.getenv('DISCORD_REDIRECT_URI_public', 'http://bluebridge.homeonthewater.com:44733/auth/discord/callback')
    }

def get_discord_redirect_uri(request):
    config = get_discord_config()
    # If server is in public mode or request comes from public domain, use public redirect URI
    if Config.IS_PUBLIC or (request.host and 'bluebridge.homeonthewater.com' in request.host):
        return config.get('DISCORD_REDIRECT_URI_public')
    return config.get('DISCORD_REDIRECT_URI')

@user_bp.route('/auth/discord/login', methods=['GET'])
@user_bp.route('/auth/facebook/login', methods=['GET'])
def discord_login():
    config = get_discord_config()
    client_id = config.get('DISCORD_CLIENT_ID')
    redirect_uri = get_discord_redirect_uri(request)
    if not redirect_uri or not client_id:
        return "Discord config not set properly", 500
    if isinstance(redirect_uri, bytes):
        redirect_uri = redirect_uri.decode('utf-8')
    
    mode = request.args.get('mode', '').strip()
    uid = request.args.get('uid', '').strip()
    token = request.args.get('token', '').strip()

    if mode in ('dashboard_login', 'dashboard_link'):
        if mode == 'dashboard_link' and (not uid or token != f"tok_{uid}"):
            return "Unauthorized dashboard link request", 401
        state_val = quote(f"dash|{mode}|{uuid.uuid4().hex}|{uid}")
    else:
        state_val = quote(uid)
    
    return redirect(
        f"https://discord.com/api/oauth2/authorize?client_id={client_id}"
        f"&redirect_uri={quote(redirect_uri)}&response_type=code&scope=identify&state={state_val}"
    )

@user_bp.route('/auth/discord/callback', methods=['GET'])
def discord_callback():
    config = get_discord_config()
    client_id = config.get('DISCORD_CLIENT_ID')
    client_secret = config.get('DISCORD_CLIENT_SECRET')
    redirect_uri = get_discord_redirect_uri(request)
    
    code = request.args.get('code')
    raw_state = request.args.get('state', '')
    
    if not code:
        return "Error: No code provided", 400
        
    # 1. Exchange code for token
    token_url = "https://discord.com/api/oauth2/token"
    data = {
        'client_id': client_id,
        'client_secret': client_secret,
        'grant_type': 'authorization_code',
        'code': code,
        'redirect_uri': redirect_uri
    }
    headers = {'Content-Type': 'application/x-www-form-urlencoded'}
    
    token_response = requests.post(token_url, data=data, headers=headers)
    token_data = token_response.json()
    
    if 'access_token' not in token_data:
        return f"Error: Failed to get token - {token_data.get('error_description', token_data.get('error', 'Unknown error'))}", 400
        
    access_token = token_data['access_token']
    
    # 2. Fetch user profile
    user_url = "https://discord.com/api/users/@me"
    user_headers = {'Authorization': f"Bearer {access_token}"}
    user_response = requests.get(user_url, headers=user_headers)
    user_profile = user_response.json()
    
    discord_id = user_profile.get('id')
    if not discord_id:
        return "Error: Failed to fetch Discord profile", 400

    # 2b. Handle Dashboard OAuth flows
    if raw_state.startswith('dash|'):
        parts = raw_state.split('|', 3)
        mode = parts[1] if len(parts) > 1 else ''
        nonce = parts[2] if len(parts) > 2 else uuid.uuid4().hex
        uid = parts[3] if len(parts) > 3 else ''
        discord_username = user_profile.get('username', '')
        discord_avatar = user_profile.get('avatar', '')

        entry = {
            "ts": time.time(),
            "mode": mode,
            "discord_id": str(discord_id),
            "discord_username": discord_username,
            "discord_avatar": discord_avatar,
        }
        if mode == 'dashboard_login':
            master_uid = get_uid_by_discord_id(discord_id)
            stats = None
            if master_uid:
                link_discord_direct(master_uid, discord_id, discord_username, discord_avatar, force=False)
                stats = get_player_island_stats(master_uid)
            entry.update({
                "status": "ok",
                "discord_session": True,
                "discord_token": f"tok_discord_{discord_id}",
                "uid": master_uid,
                "token": f"tok_{master_uid}" if master_uid else None,
                "name": stats["name"] if stats else (discord_username or ("Player" if master_uid else "Discord User")),
                "secured": stats["has_password"] if stats else False,
            })
        elif mode == 'dashboard_link':
            ok, status_code, info = link_discord_direct(uid, discord_id, discord_username, discord_avatar, force=False)
            if ok:
                linked_uid = info.get("uid", uid)
                entry.update({"status": status_code, "uid": linked_uid, "token": f"tok_{linked_uid}"})
            elif status_code == "discord_used_elsewhere":
                conflict_uid = info.get("conflict_uid")
                entry.update({
                    "status": "conflict",
                    "uid": uid,
                    "token": f"tok_{uid}",
                    "conflict_uid": conflict_uid,
                    "conflict_stats": get_player_island_stats(conflict_uid),
                    "current_stats": get_player_island_stats(uid),
                })
            else:
                entry.update({"status": status_code, "uid": uid, "token": f"tok_{uid}"})
        pending_dashboard_auth[nonce] = entry
        return redirect(f"/dashboard?discord_auth={nonce}")
        
    # 3. Store in pending cache so game can run conflict resolution UI
    target_uid = raw_state or discord_id
    pending_discord_logins[target_uid] = {"profile": user_profile, "ts": time.time()}
    print(f"[DISCORD] Auth successful for Discord {user_profile.get('username')} ({discord_id}). Pending link for game UID {target_uid}")
    return render_template('login_complete.html')

@user_bp.route('/auth/discord/status', methods=['GET'])
@user_bp.route('/auth/facebook/status', methods=['GET'])
def discord_status_check():
    """Checks for Discord linkage status for a given UID."""
    uid = request.args.get('uid', '')

    # Purge stale entries (older than TTL)
    now = time.time()
    stale = [k for k, v in list(pending_discord_logins.items())
             if isinstance(v, dict) and 'ts' in v and now - v['ts'] > PENDING_DISCORD_TTL_SECONDS]
    for k in stale:
        print(f"[AUTH] Purging stale pending login for UID {k}")
        del pending_discord_logins[k]

    # Check pending logins first (this is what the game is waiting for)
    if uid in pending_discord_logins:
        entry = pending_discord_logins[uid]
        profile = entry['profile'] if isinstance(entry, dict) and 'profile' in entry else entry
        discord_id = profile.get('id')
        print(f"[AUTH] Status check: UID {uid} has pending Discord link {discord_id}")
        return jsonify({
            "status": "success",
            "token": "discord_pending",
            "uid": discord_id  # Return Discord ID so game uses it as social ID
        })

    from utils.db import resolve_master_uid, get_db_connection
    master_uid = resolve_master_uid(uid)
    
    conn = get_db_connection()
    row = conn.execute("SELECT DISCORD FROM players WHERE uid = ?", (str(master_uid),)).fetchone()
    conn.close()
    
    if row and row['DISCORD']:
        try:
            d = json.loads(row['DISCORD'])
            discord_id = d.get('id')
            return jsonify({"status": "success", "token": "discord_linked", "uid": discord_id})
        except:
            pass
            
    return jsonify({"status": "pending"})
