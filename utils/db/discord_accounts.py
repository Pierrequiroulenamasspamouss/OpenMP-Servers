import json
import time

from utils.db.connection import MINION_NAMES, get_db_connection, resolve_master_uid
from utils.db.devices import _parse_devices_list
from utils.db.players import get_player_island_stats

def get_uid_by_discord_id(discord_id):
    conn = get_db_connection()
    row = conn.execute("SELECT uid FROM players WHERE DISCORD LIKE ?", (f'%"id": "{discord_id}"%',)).fetchone()
    conn.close()
    return row['uid'] if row else None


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
    row = conn.execute("SELECT uid FROM players WHERE DISCORD LIKE ?", (f'%"id": "{discord_id}"%',)).fetchone()
    existing_uid = row['uid'] if row else None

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
                "totalAccumulatedGameplayDuration", "PlayerLevel", "xp",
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

