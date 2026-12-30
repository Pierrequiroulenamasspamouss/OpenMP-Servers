from flask import Blueprint, request, jsonify
from utils.db import (
    create_listing,
    get_listing_by_id,
    get_active_listings,
    get_seller_listings,
    buy_listing,
    cancel_listing,
    collect_listing_proceeds,
    get_shop_summary,
)

shop_bp = Blueprint("shop", __name__)

_ERROR_STATUS = {
    "listing_not_found": 404,
    "not_listing_owner": 403,
    "cannot_buy_own_listing": 400,
    "listing_unavailable": 409,
    "listing_not_active": 409,
    "listing_not_sold": 409,
    "already_collected": 409,
}


@shop_bp.route("/api/shop/listings", methods=["GET"])
def list_shop_listings():
    item_def_id = request.args.get("item_def_id", type=int)
    exclude_uid = request.args.get("exclude_uid") or None
    sort = request.args.get("sort", default="newest")
    limit = request.args.get("limit", default=50, type=int)
    offset = request.args.get("offset", default=0, type=int)

    listings = get_active_listings(
        item_def_id=item_def_id,
        exclude_seller_uid=exclude_uid,
        limit=limit,
        offset=offset,
        sort=sort,
    )
    return jsonify({"listings": listings})


@shop_bp.route("/api/shop/listings", methods=["POST"])
def create_shop_listing():
    data = request.get_json(force=True, silent=True) or {}
    seller_uid = data.get("seller_uid") or data.get("sellerUid") or data.get("userId")
    item_def_id = data.get("item_def_id") or data.get("itemDefId")
    quantity = data.get("quantity")
    price = data.get("price")
    base_price = data.get("base_price") or data.get("basePrice")
    auto_sell = data.get("auto_sell", data.get("autoSell", True))

    if not seller_uid or item_def_id is None or quantity is None or price is None:
        return jsonify({"success": False, "error": "missing_required_fields"}), 400

    try:
        listing, err = create_listing(
            seller_uid=seller_uid,
            item_def_id=item_def_id,
            quantity=quantity,
            price=price,
            base_price=base_price,
            auto_sell=bool(auto_sell),
        )
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "invalid_numeric_field"}), 400

    if err:
        return jsonify({"success": False, "error": err}), 400

    return jsonify({"success": True, "listing": listing}), 201


@shop_bp.route("/api/shop/listings/<int:listing_id>", methods=["GET"])
def get_shop_listing(listing_id):
    listing = get_listing_by_id(listing_id)
    if not listing:
        return jsonify({"success": False, "error": "listing_not_found"}), 404
    return jsonify({"success": True, "listing": listing})


@shop_bp.route("/api/shop/my-listings/<user_id>", methods=["GET"])
def get_my_shop_listings(user_id):
    include_collected = request.args.get("include_collected", "0").lower() in ("1", "true", "yes")
    listings = get_seller_listings(user_id, include_collected=include_collected)
    return jsonify({"listings": listings})


@shop_bp.route("/api/shop/listings/<int:listing_id>/buy", methods=["POST"])
def buy_shop_listing(listing_id):
    data = request.get_json(force=True, silent=True) or {}
    buyer_uid = data.get("buyer_uid") or data.get("buyerUid") or data.get("userId")
    if not buyer_uid:
        return jsonify({"success": False, "error": "missing_buyer_uid"}), 400

    listing, err = buy_listing(listing_id, buyer_uid)
    if err:
        return jsonify({"success": False, "error": err}), _ERROR_STATUS.get(err, 400)
    return jsonify({"success": True, "listing": listing})


@shop_bp.route("/api/shop/listings/<int:listing_id>/cancel", methods=["POST"])
def cancel_shop_listing(listing_id):
    data = request.get_json(force=True, silent=True) or {}
    seller_uid = data.get("seller_uid") or data.get("sellerUid") or data.get("userId")
    if not seller_uid:
        return jsonify({"success": False, "error": "missing_seller_uid"}), 400

    listing, err = cancel_listing(listing_id, seller_uid)
    if err:
        return jsonify({"success": False, "error": err}), _ERROR_STATUS.get(err, 400)
    return jsonify({"success": True, "listing": listing})


@shop_bp.route("/api/shop/listings/<int:listing_id>/collect", methods=["POST"])
def collect_shop_listing(listing_id):
    data = request.get_json(force=True, silent=True) or {}
    seller_uid = data.get("seller_uid") or data.get("sellerUid") or data.get("userId")
    if not seller_uid:
        return jsonify({"success": False, "error": "missing_seller_uid"}), 400

    result, err = collect_listing_proceeds(listing_id, seller_uid)
    if err:
        return jsonify({"success": False, "error": err}), _ERROR_STATUS.get(err, 400)
    return jsonify({"success": True, **result})


@shop_bp.route("/api/shop/summary", methods=["GET"])
def shop_summary():
    return jsonify(get_shop_summary())
