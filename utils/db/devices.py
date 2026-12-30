import json
import time
import datetime

from utils.db.connection import get_db_connection, resolve_master_uid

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

