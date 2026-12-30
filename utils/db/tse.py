import sqlite3
import os
import json
import time
import datetime

from config import Config
from utils.db.connection import DEFINITIONS_PATH, get_db_connection, primary_uid, resolve_master_uid, resolve_display_name

def _get_player_uid_variants(user_id, conn):
    """Returns (canonical_uid, all_uid_variants_set) for a player across consolidated/Discord-linked UIDs."""
    raw = str(user_id).strip()
    variants = set()
    if raw:
        variants.add(raw)
        for p in raw.split(','):
            if p.strip():
                variants.add(p.strip())
    master_uid = resolve_master_uid(raw, conn)
    if master_uid:
        variants.add(master_uid)
        for p in str(master_uid).split(','):
            if p.strip():
                variants.add(p.strip())
        row = conn.execute("SELECT DISCORD FROM players WHERE uid = ?", (master_uid,)).fetchone()
        if row and row['DISCORD']:
            try:
                d = json.loads(row['DISCORD'])
                for u in d.get('uids', []):
                    if str(u).strip():
                        variants.add(str(u).strip())
            except Exception:
                pass
    canonical = primary_uid(master_uid or raw) or raw
    variants.add(canonical)
    return canonical, variants


def _build_tse_member_list(conn, team_id):
    """Builds the member list for a TSE team, resolving consolidated player names cleanly."""
    members = conn.execute('SELECT user_id FROM tse_members WHERE team_id = ?', (team_id,)).fetchall()
    member_list = []
    seen_masters = set()
    for m in members:
        mid = str(m['user_id']).strip()
        master_uid = resolve_master_uid(mid, conn)
        dedup_key = master_uid or mid
        if dedup_key in seen_masters:
            continue
        seen_masters.add(dedup_key)

        p_row = conn.execute(
            'SELECT custom_name, discord_username, name FROM players WHERE uid = ?',
            (master_uid or mid,)
        ).fetchone()
        clean_id = primary_uid(mid) or mid
        mname = (
            resolve_display_name(clean_id, name=p_row['name'], custom_name=p_row['custom_name'], discord_username=p_row['discord_username'])
            if p_row else resolve_display_name(clean_id)
        )
        member_list.append({
            "id": clean_id, "externalId": clean_id, "userId": clean_id,
            "name": mname,
            "type": 1,
            "secret": "mock", "sessionKey": "mock",
            "iconUrl": f"{Config.SECONDARY_URL}/api/{clean_id}/icon.png"
        })
    return member_list


def _remove_player_from_team(conn, team_id, uid_variants):
    """Removes all UID variants from team_id, resets their completed orders, and updates/closes the team."""
    placeholders = ",".join(["?"] * len(uid_variants))
    conn.execute(
        f'DELETE FROM tse_members WHERE team_id = ? AND user_id IN ({placeholders})',
        [team_id] + list(uid_variants)
    )
    team_row = conn.execute('SELECT order_progress FROM tse_teams WHERE team_id = ?', (team_id,)).fetchone()
    if team_row:
        try:
            progress = json.loads(team_row['order_progress'] or '[]')
            if isinstance(progress, list):
                filtered = [o for o in progress if str(o.get('completedByUserId', '')).strip() not in uid_variants]
                if len(filtered) != len(progress):
                    conn.execute('UPDATE tse_teams SET order_progress = ? WHERE team_id = ?', (json.dumps(filtered), team_id))
        except Exception:
            pass
    remaining = conn.execute('SELECT COUNT(*) as c FROM tse_members WHERE team_id = ?', (team_id,)).fetchone()['c']
    if remaining == 0:
        conn.execute("UPDATE tse_party_requests SET status = 'closed' WHERE team_id = ?", (team_id,))
        conn.execute('DELETE FROM tse_teams WHERE team_id = ?', (team_id,))
    elif remaining < 4:
        conn.execute("UPDATE tse_party_requests SET status = 'open' WHERE team_id = ? AND status = 'full'", (team_id,))


def _leave_all_tse_teams_for_event(conn, event_id, uid_variants, exclude_team_id=None):
    """Removes all UID variants of a player from any team in event_id (except exclude_team_id)."""
    if not uid_variants:
        return
    placeholders = ",".join(["?"] * len(uid_variants))
    params = [event_id] + list(uid_variants)
    query = f'''
        SELECT DISTINCT t.team_id
        FROM tse_teams t
        JOIN tse_members m ON t.team_id = m.team_id
        WHERE t.event_id = ? AND m.user_id IN ({placeholders})
    '''
    if exclude_team_id is not None:
        query += ' AND t.team_id != ?'
        params.append(exclude_team_id)

    for r in conn.execute(query, params).fetchall():
        _remove_player_from_team(conn, r['team_id'], uid_variants)


def _find_definitions_file():
    """Returns the first existing definitions JSON file path."""
    candidates = [
        DEFINITIONS_PATH,
        str(getattr(Config, 'DEFINITIONS_DIR', '') and (Config.DEFINITIONS_DIR / '0.json')),
        str(Config.BASE_DIR / 'data' / 'definitions' / '0.json'),
        str(Config.BASE_DIR / 'data' / 'definitions.json'),
    ]
    for p in candidates:
        if p and os.path.isfile(p):
            return p
    defs_dir = getattr(Config, 'DEFINITIONS_DIR', None)
    if defs_dir and os.path.isdir(defs_dir):
        for name in sorted(os.listdir(defs_dir)):
            if name.endswith('.json'):
                return os.path.join(str(defs_dir), name)
    return None


def get_active_tse_event_id():
    """Returns the currently active Timed Social Event ID from definitions JSON."""
    defs_path = _find_definitions_file()
    if defs_path:
        try:
            now = int(time.time())
            with open(defs_path, 'r', encoding='utf-8') as f:
                defs = json.load(f)
            events = defs.get('timedSocialEventDefinitions') or defs.get('timedSocialEvents') or []
            for ev in events:
                if int(ev.get('startTime', 0)) <= now <= int(ev.get('finishTime', 0)):
                    return int(ev.get('id', 0))
            if events:
                return int(events[0].get('id', 1))
        except Exception:
            pass

    # Fallback: most recent non-trivial event_id in tse_teams
    try:
        conn = get_db_connection()
        row = conn.execute(
            "SELECT event_id FROM tse_teams WHERE event_id > 1 ORDER BY team_id DESC LIMIT 1"
        ).fetchone()
        conn.close()
        if row and row['event_id']:
            return int(row['event_id'])
    except Exception:
        pass
    return 1


def get_tse_team_for_user(event_id, user_id):
    """Get a user's team for an event from DB. Returns (team_dict, reward_claimed) or (None, False)."""
    conn = get_db_connection()
    _, uid_variants = _get_player_uid_variants(user_id, conn)
    placeholders = ",".join(["?"] * len(uid_variants))
    row = conn.execute(f'''
        SELECT t.team_id, t.event_id, t.order_progress, m.reward_claimed
        FROM tse_teams t
        JOIN tse_members m ON t.team_id = m.team_id
        WHERE t.event_id = ? AND m.user_id IN ({placeholders})
        ORDER BY t.team_id DESC
        LIMIT 1
    ''', [event_id] + list(uid_variants)).fetchone()
    
    if not row:
        conn.close()
        return None, False
    
    team_id = row['team_id']
    order_progress = json.loads(row['order_progress'] or '[]')
    reward_claimed = bool(row['reward_claimed'])
    member_list = _build_tse_member_list(conn, team_id)
    conn.close()
    
    team = {
        "id": team_id,
        "socialEventId": event_id,
        "members": member_list,
        "orderProgress": order_progress
    }
    return team, reward_claimed


def create_tse_team_for_user(event_id, user_id):
    """Create a new team for a user (leaving any previous team in the same event). Returns (team_dict, False)."""
    conn = get_db_connection()
    canonical_uid, uid_variants = _get_player_uid_variants(user_id, conn)
    _leave_all_tse_teams_for_event(conn, event_id, uid_variants)
    cursor = conn.execute(
        'INSERT INTO tse_teams (event_id, order_progress) VALUES (?, ?)',
        (event_id, '[]')
    )
    team_id = cursor.lastrowid
    conn.execute(
        'INSERT INTO tse_members (team_id, user_id) VALUES (?, ?)',
        (team_id, canonical_uid)
    )
    conn.commit()
    member_list = _build_tse_member_list(conn, team_id)
    conn.close()
    
    team = {
        "id": team_id,
        "socialEventId": event_id,
        "members": member_list,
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
    _, uid_variants = _get_player_uid_variants(user_id, conn)
    placeholders = ",".join(["?"] * len(uid_variants))
    row = conn.execute(
        f'SELECT id, reward_claimed FROM tse_members WHERE team_id = ? AND user_id IN ({placeholders})',
        [team_id] + list(uid_variants)
    ).fetchone()
    if not row:
        conn.close()
        return False
    if row['reward_claimed']:
        conn.close()
        return False  # Already claimed
    conn.execute(
        f'UPDATE tse_members SET reward_claimed = 1 WHERE team_id = ? AND user_id IN ({placeholders})',
        [team_id] + list(uid_variants)
    )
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
    member_list = _build_tse_member_list(conn, team_id)
    conn.close()
    
    return {
        "id": team_id,
        "socialEventId": event_id,
        "members": member_list,
        "orderProgress": order_progress
    }


def join_tse_team(team_id, user_id):
    """Add a user to a team, automatically leaving any other team in the same event."""
    conn = get_db_connection()
    team_row = conn.execute('SELECT event_id FROM tse_teams WHERE team_id = ?', (team_id,)).fetchone()
    if not team_row:
        conn.close()
        return False, "TEAM_NOT_FOUND"
    event_id = team_row['event_id']

    canonical_uid, uid_variants = _get_player_uid_variants(user_id, conn)
    placeholders = ",".join(["?"] * len(uid_variants))

    # Already a member under any UID variant?
    already = conn.execute(
        f'SELECT 1 FROM tse_members WHERE team_id = ? AND user_id IN ({placeholders})',
        [team_id] + list(uid_variants)
    ).fetchone()
    if already:
        # Still clean up any duplicate memberships in other teams for the same event
        _leave_all_tse_teams_for_event(conn, event_id, uid_variants, exclude_team_id=team_id)
        conn.commit()
        conn.close()
        return True, None

    # Check if team is full (max 4 members)
    count = conn.execute('SELECT COUNT(*) FROM tse_members WHERE team_id = ?', (team_id,)).fetchone()[0]
    if count >= 4:
        conn.close()
        return False, "TEAM_FULL"

    # Leave any other team in the same event first so a player is never in two parties at once
    _leave_all_tse_teams_for_event(conn, event_id, uid_variants, exclude_team_id=team_id)
    
    try:
        conn.execute('INSERT INTO tse_members (team_id, user_id) VALUES (?, ?)', (team_id, canonical_uid))
        conn.execute(
            f'DELETE FROM tse_invitations WHERE team_id = ? AND invitee_uid IN ({placeholders})',
            [team_id] + list(uid_variants)
        )
        new_count = conn.execute('SELECT COUNT(*) FROM tse_members WHERE team_id = ?', (team_id,)).fetchone()[0]
        if new_count >= 4:
            conn.execute("UPDATE tse_party_requests SET status = 'full' WHERE team_id = ? AND status = 'open'", (team_id,))
        conn.commit()
    except sqlite3.IntegrityError:
        pass
    
    conn.close()
    return True, None


def leave_tse_team(team_id, user_id):
    """Remove a user (all linked UIDs) from a team, resetting only their orders."""
    conn = get_db_connection()
    _, uid_variants = _get_player_uid_variants(user_id, conn)
    _remove_player_from_team(conn, team_id, uid_variants)
    conn.commit()
    conn.close()
    return True


def relaunch_tse_orderboard(event_id, user_id):
    """Leaves any existing TSE team(s) for this player in event_id, clears any claimed reward entry
    for event_id in socialRewards, and creates a brand-new fresh 0/9 Team Orderboard party."""
    conn = get_db_connection()
    canonical_uid, uid_variants = _get_player_uid_variants(user_id, conn)
    master_uid = resolve_master_uid(user_id, conn)

    # 1. Remove player from any existing team(s) in this event (keeps shared teams alive for others)
    _leave_all_tse_teams_for_event(conn, event_id, uid_variants)

    # 2. Clear any socialRewards entry for event_id in player's save row so client doesn't treat it as claimed
    if master_uid:
        p_row = conn.execute('SELECT socialRewards FROM players WHERE uid = ?', (master_uid,)).fetchone()
        if p_row and p_row['socialRewards']:
            try:
                sr = json.loads(p_row['socialRewards'])
                if isinstance(sr, list):
                    filtered_sr = [x for x in sr if int(x.get('eventID', -1)) != int(event_id)]
                    if len(filtered_sr) != len(sr):
                        conn.execute(
                            'UPDATE players SET socialRewards = ?, last_updated = CURRENT_TIMESTAMP WHERE uid = ?',
                            (json.dumps(filtered_sr), master_uid)
                        )
            except Exception:
                pass

    # 3. Create a brand-new fresh team
    cursor = conn.execute(
        'INSERT INTO tse_teams (event_id, order_progress) VALUES (?, ?)',
        (event_id, '[]')
    )
    team_id = cursor.lastrowid
    conn.execute(
        'INSERT INTO tse_members (team_id, user_id, reward_claimed) VALUES (?, ?, 0)',
        (team_id, canonical_uid)
    )
    conn.commit()
    member_list = _build_tse_member_list(conn, team_id)
    conn.close()

    return {
        "id": team_id,
        "socialEventId": event_id,
        "members": member_list,
        "orderProgress": []
    }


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


def check_and_generate_social_events():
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


def create_tse_party_request(event_id, team_id, host_uid, message=""):
    """Creates a public TSE party request so Discord players can join."""
    conn = get_db_connection()
    master_uid = resolve_master_uid(host_uid, conn) or str(host_uid)
    p_row = conn.execute("SELECT name, custom_name, discord_username FROM players WHERE uid = ?", (master_uid,)).fetchone()
    host_name = (
        resolve_display_name(host_uid, name=p_row["name"], custom_name=p_row["custom_name"], discord_username=p_row["discord_username"])
        if p_row else resolve_display_name(host_uid)
    )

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


def get_posted_tse_party_requests(limit=20):
    """Returns recently posted Discord party requests so the bot can keep their embeds in sync."""
    conn = get_db_connection()
    rows = conn.execute(
        "SELECT * FROM tse_party_requests WHERE discord_message_id IS NOT NULL AND discord_message_id != '' ORDER BY id DESC LIMIT ?",
        (limit,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]

