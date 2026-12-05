from flask import Blueprint, request, jsonify, send_file, current_app, redirect, render_template

import os
import json
from config import Config
from utils.profile import generate_new_player_profile
from utils.db import (
    update_player_in_db, get_db_connection, init_db, get_player_data,
    get_uid_by_discord_id, resolve_master_uid, get_player_event_flags, LEADERBOARD_JSON_PATH,
    get_tse_team_for_user, create_tse_team_for_user, save_tse_order_progress,
    claim_tse_reward, join_tse_team, leave_tse_team, get_tse_team_by_id,
    get_tse_invitations, create_tse_invitation, reject_tse_invitation
)

game_bp = Blueprint('game', __name__)

# Paths from Config
SERVER_DIR = str(Config.BASE_DIR)
VIDEO_PATH = os.path.join(SERVER_DIR, "assets", "video.mp4")
INTRO_VIDEO_PATH = os.path.join(SERVER_DIR, "assets", "intro.mp4")
DEFINITIONS_PATH = Config.DEFINITIONS_PATH
CONFIG_PATH = os.path.join(SERVER_DIR, "data", "config.json")
MANIFEST_PATH = os.path.join(SERVER_DIR, "DLC_Manifest.json")
MARKETPLACE_PATH = os.path.join(SERVER_DIR, "marketplace", "marketplace.json")
DLC_DIR = os.path.join(SERVER_DIR, "DLC")

@game_bp.route('/DLC/<path:filename>')
def serve_dlc(filename):
    # Try multiple candidate paths to find the DLC files (robust fallback for both local and production)
    candidate_paths = [
        os.path.join(DLC_DIR, filename),
        os.path.join(SERVER_DIR, "DLCs", filename),
        os.path.join(os.path.dirname(SERVER_DIR), "APK, bundles, and bundled APK", "DLCs", filename),
        os.path.join(os.path.dirname(SERVER_DIR), "APK, bundles, and bundled APK", "DLC", filename),
    ]
    for file_path in candidate_paths:
        if os.path.exists(file_path):
            return send_file(file_path)
    return "", 404

@game_bp.route('/video.mp4')
def serve_video():
    if os.path.exists(VIDEO_PATH): 
        return send_file(VIDEO_PATH, mimetype='video/mp4')
    return "", 404

@game_bp.route('/videos/<path:filename>')
def serve_intro_video(filename):
    file_path = os.path.join(SERVER_DIR, "assets", filename)
    if os.path.exists(file_path):
        return send_file(file_path)
    
    if filename.startswith('intro'):
        if os.path.exists(INTRO_VIDEO_PATH):
            return send_file(INTRO_VIDEO_PATH, mimetype='video/mp4')
    return "", 404

@game_bp.route('/configs/<path:path>', methods=['GET'])
@game_bp.route('/rest/config/<path:path>', methods=['GET'])
def get_config(path):
    # path format from client: <env>/<client_version>/<platform>/<variant>/config
    parts = path.strip("/").split("/")
    client_version = parts[1] if len(parts) >= 2 else None
    print(f"[GAME] REQUESTING CONFIG FOR VERSION: '{client_version}' (raw path: {path})", flush=True)
    cfg = Config.get_dynamic_server_config(version=client_version)
    return jsonify(cfg)

@game_bp.route('/marketplace/marketplace.json', methods=['GET'])
def get_marketplace():
    if os.path.exists(MARKETPLACE_PATH):
        return send_file(MARKETPLACE_PATH, mimetype='application/json')
    return jsonify({})

@game_bp.route('/rest/dlc/manifests/<path:filename>', methods=['GET'])
def get_manifest(filename):
    print(f"[GAME] REQUESTING MANIFEST: {filename}", flush=True)
    if os.path.exists(MANIFEST_PATH):
        print(f"[GAME] SERVING REAL MANIFEST from {MANIFEST_PATH}", flush=True)
        return send_file(MANIFEST_PATH, mimetype='application/json')
    print(f"[GAME] WARNING: MANIFEST NOT FOUND at {MANIFEST_PATH}, serving dummy", flush=True)
    return jsonify({ "id": filename.replace(".json", ""), "baseURL": f"{Config.get_base_url()}/assets/", "assets": {}, "bundles": [], "bundledAssets": [] })

@game_bp.route('/rest/definitions/<path:filename>', methods=['GET'])
def get_definitions(filename):
    print(f"[GAME] REQUESTING DEFINITIONS: {filename}", flush=True)
    def_path = Config.get_definition_path(filename)
    if def_path and os.path.exists(def_path): 
        size = os.path.getsize(def_path)
        print(f"[GAME] SERVING DEFINITIONS ({size} bytes) from {def_path}", flush=True)
        response = send_file(str(def_path), mimetype='application/json')
        response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
        return response
    print(f"[GAME] WARNING: DEFINITIONS NOT FOUND for {filename}", flush=True)
    return jsonify({})

@game_bp.route('/rest/gamestate/<user_id>', methods=['GET'])
def get_gamestate(user_id):
    from utils.db import get_player_data, get_uid_by_discord_id, refresh_device_session
    refresh_device_session(user_id)
    
    print(f"[GAME] LOADING PROFILE for user {user_id}")
    
    # 1. Try direct UID lookup
    profile = get_player_data(user_id)
    
    # 2. If not found, try Discord ID resolution
    if not profile:
        resolved_uid = get_uid_by_discord_id(user_id)
        if resolved_uid:
            print(f"[GAME] RESOLVED Discord ID {user_id} to UID {resolved_uid}")
            profile = get_player_data(resolved_uid)
            
    # 3. If still not found, generate and save new profile
    if not profile:
        print(f"[GAME] GENERATING NEW PROFILE for user {user_id} using empty_player.json template")
        from utils.profile import generate_new_player_profile
        from utils.db import update_player_in_db
        new_profile = generate_new_player_profile(user_id)
        update_player_in_db(user_id, new_profile)
        profile = new_profile
    if profile:
        from utils.db import get_player_event_flags
        event_flags = get_player_event_flags(user_id)

        # Process Christmas Event: patch SpecialEventItem 110000 into INVENTORY
        # (PlayerData.DeserializeProperty only handles "INVENTORY", not "INSTANCES")
        inventory = profile.get("inventory", [])
        if isinstance(inventory, str):
            try: inventory = json.loads(inventory)
            except: inventory = []
        if not isinstance(inventory, list):
            inventory = []

        # Remove any existing 110000 / SpecialEventItem entry to avoid duplicates
        inventory = [
            i for i in inventory
            if not (
                isinstance(i, dict) and (
                    i.get("Definition") == 110000 or
                    i.get("ID") == 99001100 or
                    "SpecialEventItem" in str(i.get("$type"))
                )
            )
        ]

        is_ftue_completed = int(profile.get("highestFtueLevel", 0) or 0) >= 999999
        if event_flags.get("christmas_event_active") and is_ftue_completed:
            inventory.append({
                "$type": "Kampai.Game.SpecialEventItem, Assembly-CSharp",
                "Definition": 110000,
                "ID": 99001100,
                "HasEnded": False
            })
        else:
            inventory.append({
                "$type": "Kampai.Game.SpecialEventItem, Assembly-CSharp",
                "Definition": 110000,
                "ID": 99001100,
                "HasEnded": True
            })

        profile["inventory"] = inventory

        # Also clear any instances list that may confuse the client (keep it as-is for other data)
        # Remove 110000 from instances if present (redundant and skipped by deserializer anyway)
        raw_instances = profile.get("instances", profile.get("items", []))
        if isinstance(raw_instances, list):
            raw_instances = [i for i in raw_instances if not (isinstance(i, dict) and i.get("Definition") == 110000)]
            if "instances" in profile: profile["instances"] = raw_instances
            if "items" in profile: profile["items"] = raw_instances

        # 2. Process Limited Buildings Unlocks per-player
        all_target_unlock_ids = set(range(4101, 4106)) | set(range(4201, 4217)) | {
            3113, 1000009345, 1000010729, 1000010970, 1000011021, 1000011117,
            1000011349, 1000011652, 1000011700, 1000011706, 1000012546,
            1000012942, 1000012966, 1000012972, 1000012978, 1000012984,
            1000021206, 1000021207, 1000021208, 1000021209, 1000021210,
            1000021211, 1000021212, 1000021213, 1000021214, 1000021215,
            1000021216, 1000021217, 1000021218, 1000021219, 1000021220, 1000021221
        }

        unlocks_list = profile.get("unlocks", [])
        if isinstance(unlocks_list, str):
            try: unlocks_list = json.loads(unlocks_list)
            except: unlocks_list = []
        if not isinstance(unlocks_list, list):
            unlocks_list = []

        existing_unlock_ids = set()
        for u in unlocks_list:
            if isinstance(u, dict):
                if "defID" in u: existing_unlock_ids.add(u["defID"])
                if "ReferencedDefinitionID" in u: existing_unlock_ids.add(u["ReferencedDefinitionID"])
                if "ID" in u: existing_unlock_ids.add(u["ID"])

        if event_flags.get("limited_buildings_unlocked"):
            for u_id in all_target_unlock_ids:
                if u_id not in existing_unlock_ids:
                    unlocks_list.append({
                        "defID": u_id,
                        "quantity": 1,
                        "ReferencedDefinitionID": u_id,
                        "Quantity": 1,
                        "ID": u_id
                    })
        else:
            unlocks_list = [
                u for u in unlocks_list
                if isinstance(u, dict) and u.get("defID") not in all_target_unlock_ids and u.get("ReferencedDefinitionID") not in all_target_unlock_ids and u.get("ID") not in all_target_unlock_ids
            ]

        profile["unlocks"] = unlocks_list

        json_str = json.dumps(profile, ensure_ascii=False, separators=(',', ':'))
        # DEBUG: find HasEnded snippet in outgoing JSON
        ev_idx = json_str.find('"Definition":110000')
        if ev_idx >= 0:
            snippet_start = max(0, ev_idx - 50)
            snippet = json_str[snippet_start:ev_idx + 80]
            print(f"[GAME] SERVER SAVE: lastPlayedTime = {profile.get('lastPlayedTime')} | Event 110000 snippet: {snippet}", flush=True)
        return current_app.response_class(
            response=json_str,
            status=200,
            mimetype='application/json'
        )
    else:
        print(f"[GAME] PROFILE NOT FOUND for user {user_id}, returning 503")
        return jsonify({"error": "Save data not found"}), 503

@game_bp.route('/rest/gamestate/<user_id>', methods=['POST'])
def save_gamestate(user_id):
    try:
        player_data = request.get_json(force=True, silent=True)
        if player_data is None:
            raise ValueError("No JSON data received or invalid JSON")
            
        print(f"[GAME] SAVING PROFILE for user {user_id} to database")
        try:
            from utils.db import ALL_TARGET_UNLOCK_IDS, extract_id
            event_flags = get_player_event_flags(user_id)
            unlocks_list = player_data.get("unlocks") or []
            if isinstance(unlocks_list, list):
                if event_flags.get("limited_buildings_unlocked"):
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
                player_data["unlocks"] = unlocks_list
            # Patch SpecialEventItem 110000 in INVENTORY (not instances — PlayerData only reads inventory)
            inventory = player_data.get("inventory") or []
            if isinstance(inventory, list):
                inventory = [
                    i for i in inventory
                    if not (
                        isinstance(i, dict) and (
                            i.get("Definition") == 110000 or
                            i.get("ID") == 99001100 or
                            "SpecialEventItem" in str(i.get("$type"))
                        )
                    )
                ]
                is_ftue_completed = int(player_data.get("highestFtueLevel", 0) or 0) >= 999999
                if event_flags.get("christmas_event_active") and is_ftue_completed:
                    inventory.append({"$type": "Kampai.Game.SpecialEventItem, Assembly-CSharp", "Definition": 110000, "ID": 99001100, "HasEnded": False})
                else:
                    inventory.append({"$type": "Kampai.Game.SpecialEventItem, Assembly-CSharp", "Definition": 110000, "ID": 99001100, "HasEnded": True})
                player_data["inventory"] = inventory
            # Clear pending transactions so stuck client purchases are not persisted
            player_data["pendingTransactions"] = []
            update_player_in_db(user_id, player_data)
            from utils.db import refresh_device_session
            refresh_device_session(user_id)
        except Exception as e:
            print(f"[GAME] ERROR UPDATING DATABASE: {e}")
            raise
        
        return jsonify({"success": True})
    except Exception as e:
        print(f"[GAME] ERROR SAVING PROFILE: {e}")
        return jsonify({"success": False, "error": str(e)}), 500

@game_bp.route('/ping', methods=['GET'])
def ping():
    return jsonify({"status": "ok", "version": Config.SERVER_VERSION, "message": "Game blueprint is active"})

@game_bp.route('/api/version', methods=['GET'])
def get_version():
    cfg = Config.get_dynamic_server_config(Config.SERVER_VERSION)
    any_cfg = cfg.get("allConfigs", {}).get("anyDeviceType", {})
    return jsonify({
        "version": Config.SERVER_VERSION,
        "latestVersion": any_cfg.get("latestVersion", Config.SERVER_VERSION),
        "updateUrl": any_cfg.get("updateUrl", ""),
        "isPublic": Config.IS_PUBLIC,
    })

@game_bp.route('/api/leaderboard', methods=['GET'])
@game_bp.route('/api/leaderboard/', methods=['GET'])
def get_leaderboard():
    """
    Returns the top 10 players ranked by level then XP.
    Response format: { UID: { Level: X, TimePlayed: Y, Name: Z }, ... }
    Caches the result in leaderboard.json
    """
    from utils.db import LEADERBOARD_JSON_PATH, init_db, get_db_connection, _parse_inventory_stats

    try:
        init_db() # Ensure DB exists
        conn = get_db_connection()
        rows = conn.execute('''
            SELECT uid, PlayerLevel, xp, Time_played as playtime, name, inventory
            FROM players
        ''').fetchall()
        conn.close()

        ranked = []
        for p in rows:
            _, _, _, _, inv_level, inv_xp = _parse_inventory_stats(p['inventory'])
            lvl = inv_level if inv_level > 0 else int(p['PlayerLevel'] or 1)
            pxp = inv_xp if inv_xp > 0 else int(p['xp'] or 0)
            ranked.append({
                "uid": p['uid'],
                "level": lvl,
                "xp": pxp,
                "playtime": p['playtime'] or 0,
                "name": p['name']
            })
        ranked.sort(key=lambda x: (x["level"], x["xp"], x["playtime"]), reverse=True)

        leaderboard = {}
        for p in ranked[:10]:
            leaderboard[p['uid']] = {
                "Level": p['level'],
                "time played": p['playtime'],
                "Name": p['name']
            }
        
        # Save to leaderboard.json
        try:
            with open(LEADERBOARD_JSON_PATH, 'w') as f:
                json.dump(leaderboard, f, indent=2)
        except Exception as e:
            print(f"[GAME] ERROR SAVING leaderboard.json: {e}")

        return jsonify(leaderboard)
    except Exception as e:
        print(f"[GAME] ERROR FETCHING LEADERBOARD: {e}")
        return jsonify({"error": str(e)}), 500

@game_bp.route('/api/<uid>/icon.png', methods=['GET'])
def get_player_icon(uid):
    """
    Redirects to the player's Discord avatar if available,
    otherwise redirects to a placeholder avatar.
    """
    from utils.db import get_player_data, resolve_master_uid
    
    # Resolve internal UID if necessary
    master_uid = resolve_master_uid(uid) or uid
    profile = get_player_data(master_uid)
    
    if profile and profile.get('DISCORD'):
        try:
            # DISCORD field is stored as a JSON string
            discord_data = profile['DISCORD']
            if isinstance(discord_data, str):
                discord_data = json.loads(discord_data)
            
            discord_id = discord_data.get('id')
            avatar_hash = discord_data.get('avatar')
            
            if discord_id and avatar_hash:
                return redirect(f"https://cdn.discordapp.com/avatars/{discord_id}/{avatar_hash}.png")
        except Exception as e:
            print(f"[GAME] Error parsing Discord data for {uid}: {e}")
            
    # Fallback: UI Avatars with the player's name
    name = profile.get('name', 'Player') if profile else 'Player'
    return redirect(f"https://ui-avatars.com/api/?name={name}&background=random")

@game_bp.route('/rest/gamestate/<user_id>/reset', methods=['POST'])

def reset_gamestate(user_id):
    player_file = os.path.join(SERVER_DIR, 'player_data', f'{user_id}.json')
    if os.path.exists(player_file):
        os.remove(player_file)
        print(f"[GAME] RESET PROFILE for user {user_id}")
    return jsonify({"success": True})
@game_bp.route('/contents/featured', methods=['GET'])
def get_featured_contents():
    from utils.db import is_nopromo_user
    user_id = request.args.get('user_id') or request.args.get('uid') or request.headers.get('X-SWRVE-ID')
    
    if user_id and is_nopromo_user(user_id):
        print(f"[GAME] Restricted user {user_id} requesting featured content - Returning expired one", flush=True)
        return jsonify({
            "id": 0,
            "title": "Expired Content",
            "description": "None",
            "type": "featured",
            "mime_type": "text/html",
            "created_at": "2000-01-01T00:00:00Z",
            "updated_at": "2000-01-01T00:00:00Z",
            "expires_in": "2000-01-01T00:00:00Z",
            "urls": { "html5": request.host_url },
            "featured": False
        })

    print("[GAME] REQUESTING FEATURED CONTENTS", flush=True)
    return jsonify({
        "id": 1,
        "title": "Featured Content",
        "description": "Featured content for DCN",
        "type": "featured",
        "mime_type": "text/html",
        "created_at": "2026-03-16T17:00:00Z",
        "updated_at": "2026-03-16T17:00:00Z",
        "expires_in": "2026-03-17T17:00:00Z",
        "urls": {
            "html5": "https://www.google.com" # Dummy URL, but must be present and non-empty
        },
        "featured": True
    })

# --- SWRVE MOCKS ---
@game_bp.route('/api/1/user_resources_and_campaigns', methods=['GET'])
def swrve_resources_and_campaigns():
    """
    Returns a dummy Swrve campaign that triggers on orderboard completion.
    """
    return jsonify({
        "version": 1,
        "cdn_root": f"{request.host_url}assets/",
        "game_data": {
            "1": { "app_store_url": request.host_url }
        },
        "rules": {
            "delay_first_message": 0,
            "max_messages_per_session": 99999,
            "min_delay_between_messages": 0
        },
        "campaigns": [
            {
                "id": 12345,
                "name": "Mock Social Quest Message",
                "rules": {
                    "show_at_session_start": False,
                    "triggers": [
                        { "event_name": "gameplay.orderboard.none.completed" },
                        { "event_name": "gameplay.orderboard.completed" }
                    ]
                },
                "messages": [
                    {
                        "id": 1,
                        "name": "SocialQuestMessage",
                        "priority": 1,
                        "formats": [
                            {
                                "name": "landscape",
                                "orientation": "landscape",
                                "size": {"x": 1024, "y": 768},
                                "images": [],
                                "buttons": [
                                    {
                                        "id": 1,
                                        "name": "close",
                                        "type": "dismiss",
                                        "rect": {"x": 0, "y": 0, "w": 50, "h": 50}
                                    }
                                ]
                            }
                        ]
                    }
                ]
            }
        ]
    })

@game_bp.route('/api/1/user_resources_diff', methods=['GET'])
def swrve_resources_diff():
    return jsonify([])

@game_bp.route('/1/batch', methods=['POST'])
def swrve_batch():
    return "", 200

@game_bp.route('/rest/tse/event/<int:event_id>/team/user/<user_id>', methods=['GET'])
def get_tse_state(event_id, user_id):
    print(f"[TSE] GET state: event={event_id} user={user_id}", flush=True)
    team, reward_claimed = get_tse_team_for_user(event_id, user_id)
    invitations = get_tse_invitations(user_id)
    
    if team:
        print(f"[TSE] Found team={team['id']} members={len(team['members'])} orders={len(team['orderProgress'])}", flush=True)
    else:
        print(f"[TSE] No team found for user={user_id} in event={event_id}", flush=True)
    
    response = {
        "eventId": event_id,
        "team": team,
        "userEvent": {
            "rewardClaimed": reward_claimed,
            "invitations": invitations
        },
        "error": None
    }
    return jsonify(response)

@game_bp.route('/rest/tse/event/<int:event_id>/team/user/<user_id>', methods=['POST'])
def create_tse_team(event_id, user_id):
    print(f"[TSE] POST create team: event={event_id} user={user_id}", flush=True)
    team, reward_claimed = create_tse_team_for_user(event_id, user_id)
    print(f"[TSE] Created team={team['id']}", flush=True)
    response = {
        "eventId": event_id,
        "team": team,
        "userEvent": {"rewardClaimed": reward_claimed, "invitations": []},
        "error": None
    }
    return jsonify(response)

@game_bp.route('/rest/tse/event/<int:event_id>/team/<int:team_id>/user/<user_id>/join', methods=['POST'])
def join_tse_team_route(event_id, team_id, user_id):
    print(f"[TSE] JOIN: event={event_id} team={team_id} user={user_id}", flush=True)
    success, error_type = join_tse_team(team_id, user_id)
    if not success:
        print(f"[TSE] JOIN FAILED: {error_type}", flush=True)
        return jsonify({"eventId": event_id, "team": None, "userEvent": None, "error": {"type": error_type}})
    
    team = get_tse_team_by_id(team_id)
    print(f"[TSE] JOIN OK: team now has {len(team['members'])} members", flush=True)
    return jsonify({"eventId": event_id, "team": team, "userEvent": {"rewardClaimed": False, "invitations": []}, "error": None})

@game_bp.route('/rest/tse/event/<int:event_id>/team/<int:team_id>/user/<user_id>/leave', methods=['POST'])
def leave_tse_team_route(event_id, team_id, user_id):
    leave_tse_team(team_id, user_id)
    return jsonify({"eventId": event_id, "team": None, "userEvent": None, "error": None})

@game_bp.route('/rest/tse/event/<int:event_id>/team/<int:team_id>/user/<user_id>/invite', methods=['POST'])
def invite_tse_user(event_id, team_id, user_id):
    invitee_ids = request.args.get('externalIds', '').split(',')
    for invitee_id in invitee_ids:
        if invitee_id:
            create_tse_invitation(event_id, team_id, user_id, invitee_id)
    
    team = get_tse_team_by_id(team_id)
    return jsonify({"eventId": event_id, "team": team, "userEvent": None, "error": None})

@game_bp.route('/rest/tse/event/<int:event_id>/team/<int:team_id>/user/<user_id>/order', methods=['POST'])
def fill_tse_order(event_id, team_id, user_id):
    order_id = 0
    data = request.get_json(force=True, silent=True)
    if data and isinstance(data, dict):
        order_id = int(data.get('orderId') or data.get('orderid') or 0)
    if not order_id:
        order_id = int(request.args.get('orderId', 0) or request.args.get('orderid', 0))
    print(f"[TSE] FILL ORDER: event={event_id} team={team_id} user={user_id} order={order_id}", flush=True)
    team = get_tse_team_by_id(team_id)
    if not team:
        print(f"[TSE] FILL ORDER: team {team_id} not found", flush=True)
        return jsonify({"error": {"type": "TEAM_NOT_FOUND"}})
    
    existing_ids = [o.get('orderId') or o.get('orderid') for o in team['orderProgress']]
    if order_id in existing_ids:
        print(f"[TSE] FILL ORDER: order {order_id} already filled", flush=True)
        return jsonify({"eventId": event_id, "team": team, "error": {"type": "ORDER_ALREADY_FILLED"}})
    
    team['orderProgress'].append({"orderId": order_id, "completedByUserId": user_id})
    save_tse_order_progress(team_id, team['orderProgress'])
    print(f"[TSE] FILL ORDER: success, total={len(team['orderProgress'])}", flush=True)
    
    return jsonify({"eventId": event_id, "team": team, "userEvent": None, "error": None})

@game_bp.route('/rest/tse/event/<int:event_id>/team/<int:team_id>/user/<user_id>/reward', methods=['POST'])
def claim_tse_reward_route(event_id, team_id, user_id):
    claim_tse_reward(team_id, user_id)
    team = get_tse_team_by_id(team_id)
    return jsonify({"eventId": event_id, "team": team, "userEvent": {"rewardClaimed": True, "invitations": []}, "error": None})

@game_bp.route('/rest/tse/event/<int:event_id>/teams', methods=['POST'])
def get_tse_teams(event_id):
    data = request.json or {}
    team_ids = data.get('teamIds', [])
    teams = []
    for tid in team_ids:
        t = get_tse_team_by_id(tid)
        if t: teams.append(t)
    return jsonify(teams)

@game_bp.route('/join/<int:team_id>', methods=['GET'])
def join_team_web(team_id):
    return render_template('join_team.html', team_id=team_id)


@game_bp.route('/rest/tse/event/<int:event_id>/team/<int:team_id>/user/<user_id>/party_request', methods=['POST'])
def create_party_request_route(event_id, team_id, user_id):
    from utils.db import create_tse_party_request
    data = request.get_json(force=True, silent=True) or {}
    message = (data.get('message') or request.args.get('message') or '').strip()[:200]

    if not team_id:
        team, _ = get_tse_team_for_user(event_id, user_id)
        if not team:
            team, _ = create_tse_team_for_user(event_id, user_id)
        team_id = team['id']

    req_id, created = create_tse_party_request(event_id, team_id, user_id, message)
    team = get_tse_team_by_id(team_id)
    return jsonify({
        "success": True,
        "created": created,
        "requestId": req_id,
        "eventId": event_id,
        "teamId": team_id,
        "team": team,
    })


@game_bp.route('/rest/tse/party_requests', methods=['GET'])
def list_party_requests_route():
    from utils.db import get_open_tse_party_requests
    reqs = get_open_tse_party_requests()
    enriched = []
    for r in reqs:
        team = get_tse_team_by_id(r['team_id'])
        r['memberCount'] = len(team['members']) if team else 0
        enriched.append(r)
    return jsonify({"requests": enriched})
