from utils.db.connection import get_db_connection, resolve_master_uid, resolve_display_name
from utils.db.players import _parse_inventory_stats


def _normalize_chat_user_id(user_id):
    uid_str = str(user_id or "").strip()
    if uid_str.lower().startswith("minion "):
        candidate = uid_str[7:].strip()
        if candidate.isdigit():
            uid_str = candidate
    if uid_str and not uid_str.startswith("discord_"):
        master_uid = resolve_master_uid(uid_str)
        if master_uid:
            return master_uid
    return uid_str


def _row_display_name(row):
    return resolve_display_name(
        row["user_id"],
        name=row["username"],
        custom_name=row["custom_name"],
        discord_username=row["discord_username"],
    )


def add_chat_message(user_id, message):
    """Adds a message to the global chat."""
    normalized_uid = _normalize_chat_user_id(user_id)
    conn = get_db_connection()
    conn.execute(
        'INSERT INTO global_chat (user_id, message) VALUES (?, ?)',
        (normalized_uid, message)
    )
    conn.commit()
    conn.close()


def get_chat_messages(limit=50, since=None):
    """Returns the latest messages from the global chat."""
    conn = get_db_connection()
    join_expr = "p.uid = CASE WHEN c.user_id LIKE 'Minion %' THEN TRIM(SUBSTR(c.user_id, 8)) ELSE c.user_id END"
    if since:
        query = f'''
            SELECT c.user_id, c.message, c.timestamp,
                   p.name as username, p.custom_name, p.discord_username, p.discord_avatar
            FROM global_chat c
            LEFT JOIN players p ON {join_expr}
            WHERE c.timestamp > ?
            ORDER BY c.timestamp DESC, c.id DESC
            LIMIT ?
        '''
        params = (since, limit)
    else:
        query = f'''
            SELECT c.user_id, c.message, c.timestamp,
                   p.name as username, p.custom_name, p.discord_username, p.discord_avatar
            FROM global_chat c
            LEFT JOIN players p ON {join_expr}
            ORDER BY c.timestamp DESC, c.id DESC
            LIMIT ?
        '''
        params = (limit,)
    
    rows = conn.execute(query, params).fetchall()
    conn.close()
    
    messages = []
    for r in rows:
        messages.append({
            "userId": r['user_id'],
            "username": _row_display_name(r),
            "message": r['message'],
            "timestamp": r['timestamp'],
            "avatar": r['discord_avatar']
        })
    return messages


def get_chat_messages_since_id(last_id=0, limit=50):
    """Returns global chat messages with id > last_id ordered oldest-first for bot bridging."""
    conn = get_db_connection()
    rows = conn.execute('''
        SELECT c.id, c.user_id, c.message, c.timestamp,
               p.name as username, p.custom_name, p.discord_username, p.PlayerLevel, p.inventory
        FROM global_chat c
        LEFT JOIN players p ON p.uid = CASE WHEN c.user_id LIKE 'Minion %' THEN TRIM(SUBSTR(c.user_id, 8)) ELSE c.user_id END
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
            "username": _row_display_name(r),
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

