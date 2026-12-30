"""Database package for Kampai Server, split by domain.

Re-exports all public symbols so existing `from utils.db import ...` and
`import utils.db` callers continue to work seamlessly.
"""

from config import Config

from utils.db.connection import (
    DB_PATH,
    DEFINITIONS_PATH,
    PLAYER_DATA_DIR,
    BACKUP_DIR,
    BACKUP_INTERVAL_SECONDS,
    MAX_ROLLING_BACKUPS,
    LEADERBOARD_JSON_PATH,
    MINION_NAMES,
    ALL_TARGET_UNLOCK_IDS,
    get_db_connection,
    init_db,
    primary_uid,
    resolve_master_uid,
    extract_id,
    get_level_from_xp,
    random_minion_name,
    resolve_display_name,
)

from utils.db.players import (
    player_has_christmas_minion,
    get_player_event_flags,
    sync_limited_building_unlocks,
    sync_christmas_event_item,
    set_player_event_flag,
    update_player_in_db,
    get_player_data,
    player_exists,
    _parse_inventory_stats,
    _extract_discord_info,
    get_player_island_stats,
    search_islands,
)

from utils.db.tse import (
    _get_player_uid_variants,
    _build_tse_member_list,
    _leave_all_tse_teams_for_event,
    get_active_tse_event_id,
    get_tse_team_for_user,
    create_tse_team_for_user,
    save_tse_order_progress,
    claim_tse_reward,
    get_tse_team_by_id,
    join_tse_team,
    leave_tse_team,
    relaunch_tse_orderboard,
    create_tse_invitation,
    get_tse_invitations,
    reject_tse_invitation,
    check_and_generate_social_events,
    create_tse_party_request,
    get_open_tse_party_requests,
    get_pending_discord_party_requests,
    mark_tse_party_discord_posted,
    get_posted_tse_party_requests,
)

from utils.db.discord_accounts import (
    get_uid_by_discord_id,
    link_discord_direct,
    unlink_discord_account,
    get_discord_account_details,
    link_uid_to_discord_account,
    unlink_uid_from_discord_account,
)

from utils.db.devices import (
    _parse_devices_list,
    record_player_device,
    check_and_acquire_device_session,
    refresh_device_session,
    release_device_session,
)

from utils.db.chat import (
    add_chat_message,
    get_chat_messages,
    get_chat_messages_since_id,
    get_max_chat_id,
)

from utils.db.backups import (
    _backup_sort_key,
    get_rolling_backups,
    perform_rolling_backup,
    _backup_scheduler_started,
    _backup_scheduler_lock,
    start_backup_scheduler,
)

from utils.db.shop import (
    compute_auto_sell_seconds,
    create_listing,
    get_listing_by_id,
    get_active_listings,
    get_seller_listings,
    buy_listing,
    cancel_listing,
    collect_listing_proceeds,
    get_shop_summary,
)

if __name__ == "__main__":
    init_db()
