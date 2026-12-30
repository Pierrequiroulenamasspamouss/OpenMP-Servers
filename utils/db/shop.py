import time
from utils.db.connection import get_db_connection, resolve_master_uid, resolve_display_name


def compute_auto_sell_seconds(price: int, quantity: int, base_price: int = None) -> int:
    """Computes the NPC fallback sale delay (in seconds) based on asking price.

    Mirrors the original fake-shop behavior: lower prices sell quickly, higher
    prices take longer, while still allowing real players to buy immediately.
    """
    ref_price = int(base_price) if base_price and int(base_price) > 0 else max(1, int(quantity) * 10)
    ratio = max(0.1, float(price) / float(ref_price))
    if ratio <= 0.5:
        return 60
    if ratio <= 1.0:
        return int(60 + (ratio - 0.5) * 480)  # 60s -> 300s (5m)
    if ratio <= 1.5:
        return int(300 + (ratio - 1.0) * 3000)  # 5m -> 30m
    return min(86400, int(1800 + (ratio - 1.5) * 10800))  # 30m -> up to 24h


def _format_seller_name(row) -> str:
    return resolve_display_name(
        row["seller_uid"],
        name=row["seller_name"],
        custom_name=row["seller_custom_name"],
        discord_username=row["seller_discord_username"],
    )


def _row_to_listing(row) -> dict:
    return {
        "id": row["id"],
        "sellerUid": row["seller_uid"],
        "sellerName": _format_seller_name(row) if "seller_name" in row.keys() else row["seller_uid"],
        "itemDefId": row["item_def_id"],
        "quantity": row["quantity"],
        "price": row["price"],
        "status": row["status"],
        "buyerUid": row["buyer_uid"],
        "isNpcSale": row["buyer_uid"] == "npc_market",
        "createdAt": row["created_at"],
        "soldAt": row["sold_at"],
        "autoSellAt": row["auto_sell_at"],
        "collected": bool(row["collected"]),
    }


def _process_auto_sales(conn, now: int = None) -> int:
    """Marks expired active listings as bought by the fallback NPC shop."""
    ts = int(now if now is not None else time.time())
    cur = conn.execute(
        '''
        UPDATE marketplace_listings
        SET status = 'sold', buyer_uid = 'npc_market', sold_at = ?
        WHERE status = 'active' AND auto_sell_at IS NOT NULL AND auto_sell_at <= ?
        ''',
        (ts, ts),
    )
    return cur.rowcount


def create_listing(seller_uid, item_def_id, quantity, price, base_price=None, auto_sell=True):
    seller_uid = resolve_master_uid(seller_uid) or str(seller_uid).strip()
    item_def_id = int(item_def_id)
    quantity = int(quantity)
    price = int(price)

    if not seller_uid:
        return None, "missing_seller_uid"
    if item_def_id <= 0:
        return None, "invalid_item_def_id"
    if quantity <= 0:
        return None, "invalid_quantity"
    if price <= 0:
        return None, "invalid_price"

    now = int(time.time())
    auto_sell_at = None
    if auto_sell:
        auto_sell_at = now + compute_auto_sell_seconds(price, quantity, base_price=base_price)

    conn = get_db_connection()
    cur = conn.execute(
        '''
        INSERT INTO marketplace_listings
            (seller_uid, item_def_id, quantity, price, status, created_at, auto_sell_at, collected)
        VALUES (?, ?, ?, ?, 'active', ?, ?, 0)
        ''',
        (seller_uid, item_def_id, quantity, price, now, auto_sell_at),
    )
    listing_id = cur.lastrowid
    conn.commit()
    conn.close()

    return get_listing_by_id(listing_id), None


def get_listing_by_id(listing_id: int):
    conn = get_db_connection()
    if _process_auto_sales(conn) > 0:
        conn.commit()
    row = conn.execute(
        '''
        SELECT m.*,
               p.name AS seller_name,
               p.custom_name AS seller_custom_name,
               p.discord_username AS seller_discord_username
        FROM marketplace_listings m
        LEFT JOIN players p ON m.seller_uid = p.uid
        WHERE m.id = ?
        ''',
        (int(listing_id),),
    ).fetchone()
    conn.close()
    return _row_to_listing(row) if row else None


def get_active_listings(item_def_id=None, exclude_seller_uid=None, limit=50, offset=0, sort="newest"):
    order_map = {
        "newest": "m.created_at DESC, m.id DESC",
        "price_asc": "m.price ASC, m.created_at DESC",
        "price_desc": "m.price DESC, m.created_at DESC",
    }
    order_by = order_map.get(sort, order_map["newest"])

    conn = get_db_connection()
    if _process_auto_sales(conn) > 0:
        conn.commit()

    clauses = ["m.status = 'active'"]
    params = []

    if item_def_id is not None:
        clauses.append("m.item_def_id = ?")
        params.append(int(item_def_id))

    if exclude_seller_uid:
        resolved = resolve_master_uid(exclude_seller_uid, conn) or str(exclude_seller_uid).strip()
        clauses.append("m.seller_uid != ?")
        params.append(resolved)

    where_sql = " AND ".join(clauses)
    limit = max(1, min(200, int(limit)))
    offset = max(0, int(offset))

    rows = conn.execute(
        f'''
        SELECT m.*,
               p.name AS seller_name,
               p.custom_name AS seller_custom_name,
               p.discord_username AS seller_discord_username
        FROM marketplace_listings m
        LEFT JOIN players p ON m.seller_uid = p.uid
        WHERE {where_sql}
        ORDER BY {order_by}
        LIMIT ? OFFSET ?
        ''',
        (*params, limit, offset),
    ).fetchall()
    conn.close()
    return [_row_to_listing(r) for r in rows]


def get_seller_listings(seller_uid, include_collected=False):
    conn = get_db_connection()
    if _process_auto_sales(conn) > 0:
        conn.commit()

    resolved = resolve_master_uid(seller_uid, conn) or str(seller_uid).strip()
    if include_collected:
        where_sql = "m.seller_uid = ?"
    else:
        where_sql = "m.seller_uid = ? AND (m.status = 'active' OR (m.status = 'sold' AND m.collected = 0))"

    rows = conn.execute(
        f'''
        SELECT m.*,
               p.name AS seller_name,
               p.custom_name AS seller_custom_name,
               p.discord_username AS seller_discord_username
        FROM marketplace_listings m
        LEFT JOIN players p ON m.seller_uid = p.uid
        WHERE {where_sql}
        ORDER BY m.created_at DESC, m.id DESC
        ''',
        (resolved,),
    ).fetchall()
    conn.close()
    return [_row_to_listing(r) for r in rows]


def buy_listing(listing_id: int, buyer_uid: str):
    """Atomically purchases an active listing by another player."""
    conn = get_db_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        now = int(time.time())
        _process_auto_sales(conn, now=now)

        resolved_buyer = resolve_master_uid(buyer_uid, conn) or str(buyer_uid).strip()
        row = conn.execute(
            "SELECT * FROM marketplace_listings WHERE id = ?",
            (int(listing_id),),
        ).fetchone()
        if not row:
            conn.rollback()
            return None, "listing_not_found"
        if row["status"] != "active":
            conn.rollback()
            return None, "listing_unavailable"
        if row["seller_uid"] == resolved_buyer:
            conn.rollback()
            return None, "cannot_buy_own_listing"

        cur = conn.execute(
            '''
            UPDATE marketplace_listings
            SET status = 'sold', buyer_uid = ?, sold_at = ?
            WHERE id = ? AND status = 'active'
            ''',
            (resolved_buyer, now, int(listing_id)),
        )
        if cur.rowcount != 1:
            conn.rollback()
            return None, "listing_unavailable"
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return get_listing_by_id(listing_id), None


def cancel_listing(listing_id: int, seller_uid: str):
    conn = get_db_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        _process_auto_sales(conn)
        resolved_seller = resolve_master_uid(seller_uid, conn) or str(seller_uid).strip()
        row = conn.execute(
            "SELECT * FROM marketplace_listings WHERE id = ?",
            (int(listing_id),),
        ).fetchone()
        if not row:
            conn.rollback()
            return None, "listing_not_found"
        if row["seller_uid"] != resolved_seller:
            conn.rollback()
            return None, "not_listing_owner"
        if row["status"] != "active":
            conn.rollback()
            return None, "listing_not_active"

        conn.execute(
            "UPDATE marketplace_listings SET status = 'cancelled' WHERE id = ? AND status = 'active'",
            (int(listing_id),),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return get_listing_by_id(listing_id), None


def collect_listing_proceeds(listing_id: int, seller_uid: str):
    conn = get_db_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        _process_auto_sales(conn)
        resolved_seller = resolve_master_uid(seller_uid, conn) or str(seller_uid).strip()
        row = conn.execute(
            "SELECT * FROM marketplace_listings WHERE id = ?",
            (int(listing_id),),
        ).fetchone()
        if not row:
            conn.rollback()
            return None, "listing_not_found"
        if row["seller_uid"] != resolved_seller:
            conn.rollback()
            return None, "not_listing_owner"
        if row["status"] != "sold":
            conn.rollback()
            return None, "listing_not_sold"
        if row["collected"]:
            conn.rollback()
            return None, "already_collected"

        conn.execute(
            "UPDATE marketplace_listings SET collected = 1 WHERE id = ?",
            (int(listing_id),),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    listing = get_listing_by_id(listing_id)
    return {
        "listing": listing,
        "sandDollars": listing["price"],
        "isNpcSale": listing["isNpcSale"],
    }, None


def get_shop_summary():
    conn = get_db_connection()
    if _process_auto_sales(conn) > 0:
        conn.commit()

    counts = conn.execute(
        '''
        SELECT status, COUNT(*) AS cnt
        FROM marketplace_listings
        GROUP BY status
        '''
    ).fetchall()
    by_status = {r["status"]: r["cnt"] for r in counts}

    cheapest_rows = conn.execute(
        '''
        SELECT item_def_id, MIN(price) AS min_price, COUNT(*) AS listing_count
        FROM marketplace_listings
        WHERE status = 'active'
        GROUP BY item_def_id
        ORDER BY item_def_id ASC
        '''
    ).fetchall()
    conn.close()

    return {
        "activeCount": by_status.get("active", 0),
        "soldCount": by_status.get("sold", 0),
        "cancelledCount": by_status.get("cancelled", 0),
        "cheapestByItem": [
            {
                "itemDefId": r["item_def_id"],
                "minPrice": r["min_price"],
                "listingCount": r["listing_count"],
            }
            for r in cheapest_rows
        ],
    }
