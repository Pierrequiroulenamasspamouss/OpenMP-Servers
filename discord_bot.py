import asyncio
import json
import os
import re
import threading
import time

import discord
from discord.ext import commands, tasks

from config import Config
from utils.db import (
    add_chat_message,
    create_tse_party_request,
    create_tse_team_for_user,
    get_active_tse_event_id,
    get_chat_messages_since_id,
    get_db_connection,
    get_max_chat_id,
    get_open_tse_party_requests,
    get_pending_discord_party_requests,
    get_posted_tse_party_requests,
    get_player_island_stats,
    get_tse_team_by_id,
    get_tse_team_for_user,
    get_uid_by_discord_id,
    init_db,
    join_tse_team,
    leave_tse_team,
    link_discord_direct,
    mark_tse_party_discord_posted,
    resolve_master_uid,
    search_islands,
    unlink_discord_account,
)


def format_playtime(seconds: int) -> str:
    seconds = int(seconds or 0)
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {minutes}m"
    if minutes > 0:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def parse_island_filters(text: str) -> dict:
    """
    Parses flexible filter queries for !islandhelp, e.g.:
      'level:8-10 sand:20000 slots:5 name:Kevin'
      'level 8-10 sand 20000'
    """
    filters = {}
    # Match key:value or key=value pairs
    pairs = re.findall(r"(\w+)\s*[:=]\s*([^\s]+)", text)
    for key, val in pairs:
        k = key.lower()
        v = val.strip().replace(",", "")
        if k in ("level", "lvl", "lv"):
            if "-" in v:
                parts = v.split("-", 1)
                if parts[0].isdigit():
                    filters["level_min"] = int(parts[0])
                if parts[1].isdigit():
                    filters["level_max"] = int(parts[1])
            elif v.isdigit():
                lvl = int(v)
                filters["level_min"] = max(1, lvl - 1)
                filters["level_max"] = lvl + 1
        elif k in ("sand", "sanddollars", "dollars", "coins", "sd"):
            if v.isdigit():
                filters["sand_dollars"] = int(v)
        elif k in ("doubloons", "doubloon", "bananas", "banana", "gems", "hard"):
            if v.isdigit():
                filters["doubloons"] = int(v)
        elif k in ("slots", "expansions", "land", "exp"):
            if v.isdigit():
                filters["slots"] = int(v)
        elif k in ("orders", "completed"):
            if v.isdigit():
                filters["orders"] = int(v)
        elif k in ("name", "player", "island"):
            filters["name"] = val.strip()

    # Fallback: if no key:value pairs were used, treat plain text as name search
    if not pairs and text.strip():
        filters["name"] = text.strip()

    return filters


def build_party_embed(req: dict, team: dict = None) -> discord.Embed:
    members = team.get("members", []) if team else []
    count = len(members)
    is_full = count >= 4 or req.get("status") == "full"

    embed = discord.Embed(
        title=f"🎉 Social Event Party #{req['team_id']}",
        description=req.get("message") or f"**{req.get('host_name', 'A player')}** wants to team up for the Timed Social Event!",
        color=discord.Color.green() if not is_full else discord.Color.light_grey(),
    )
    embed.add_field(name="Host", value=req.get("host_name") or req.get("host_uid"), inline=True)
    embed.add_field(name="Event ID", value=str(req.get("event_id", 1)), inline=True)
    embed.add_field(name="Players", value=f"{count}/4", inline=True)

    if members:
        member_lines = []
        for m in members:
            m_uid = m.get("userId", "")
            stats = get_player_island_stats(m_uid)
            if stats:
                member_lines.append(f"• **{stats['name']}** (Lv. {stats['level']})")
            else:
                member_lines.append(f"• UID `{m_uid}`")
        embed.add_field(name="Current Members", value="\n".join(member_lines), inline=False)

    embed.set_footer(text=f"Team ID: {req['team_id']} • Use !joinparty {req['team_id']} or click Join Party")
    return embed


async def _refresh_party_message(interaction: discord.Interaction, event_id: int, team_id: int, team: dict):
    is_full = len(team.get("members", [])) >= 4 if team else False
    req_stub = {"team_id": team_id, "event_id": event_id, "host_name": "Host", "status": "full" if is_full else "open"}
    if interaction.message and interaction.message.embeds:
        old_embed = interaction.message.embeds[0]
        for f in old_embed.fields:
            if f.name == "Host":
                req_stub["host_name"] = f.value
        req_stub["message"] = old_embed.description
    await interaction.message.edit(embed=build_party_embed(req_stub, team), view=build_party_view(event_id, team_id, is_full))


class JoinPartyButton(discord.ui.DynamicItem[discord.ui.Button], template=r"tse_join:(?P<event_id>\d+):(?P<team_id>\d+)"):
    def __init__(self, event_id: int, team_id: int, disabled: bool = False):
        super().__init__(
            discord.ui.Button(
                label="Party Full" if disabled else "Join Party",
                style=discord.ButtonStyle.secondary if disabled else discord.ButtonStyle.success,
                emoji="🏝️",
                custom_id=f"tse_join:{event_id}:{team_id}",
                disabled=disabled,
            )
        )
        self.event_id = int(event_id)
        self.team_id = int(team_id)

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]):
        return cls(int(match.group("event_id")), int(match.group("team_id")), disabled=item.disabled)

    async def callback(self, interaction: discord.Interaction):
        discord_id = str(interaction.user.id)
        player_uid = get_uid_by_discord_id(discord_id)
        if not player_uid:
            await interaction.response.send_message(
                "❌ Your Discord account is not linked to an island yet! Use `!link <your_uid>` or connect via the Dashboard first.",
                ephemeral=True,
            )
            return

        success, err = join_tse_team(self.team_id, player_uid)
        team = get_tse_team_by_id(self.team_id)
        if not success:
            if err == "TEAM_FULL":
                await interaction.response.send_message("⚠️ This party is already full (4/4)!", ephemeral=True)
            else:
                await interaction.response.send_message(f"❌ Could not join party: {err}", ephemeral=True)
            return

        await _refresh_party_message(interaction, self.event_id, self.team_id, team)
        await interaction.response.send_message(
            f"✅ You joined **Social Event Party #{self.team_id}**! Open the game to play together.",
            ephemeral=True,
        )


class LeavePartyButton(discord.ui.DynamicItem[discord.ui.Button], template=r"tse_leave:(?P<event_id>\d+):(?P<team_id>\d+)"):
    def __init__(self, event_id: int, team_id: int):
        super().__init__(
            discord.ui.Button(
                label="Leave Party",
                style=discord.ButtonStyle.danger,
                emoji="🚪",
                custom_id=f"tse_leave:{event_id}:{team_id}",
            )
        )
        self.event_id = int(event_id)
        self.team_id = int(team_id)

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]):
        return cls(int(match.group("event_id")), int(match.group("team_id")))

    async def callback(self, interaction: discord.Interaction):
        discord_id = str(interaction.user.id)
        player_uid = get_uid_by_discord_id(discord_id)
        if not player_uid:
            await interaction.response.send_message(
                f"❌ Your Discord account isn't linked yet! Use `{Config.DISCORD_COMMAND_PREFIX}link <UID>` first.",
                ephemeral=True,
            )
            return

        team = get_tse_team_by_id(self.team_id)
        member_ids = [str(m.get("id")) for m in (team.get("members", []) if team else [])]
        if str(player_uid) not in member_ids:
            await interaction.response.send_message(
                f"ℹ️ You aren't currently in **Social Event Party #{self.team_id}**.",
                ephemeral=True,
            )
            return

        leave_tse_team(self.team_id, player_uid)
        updated_team = get_tse_team_by_id(self.team_id)
        remaining = updated_team.get("members", []) if updated_team else []

        if len(remaining) == 0:
            try:
                if interaction.message:
                    await interaction.message.delete()
            except Exception:
                pass
            await interaction.response.send_message(
                f"🚪 You left **Social Event Party #{self.team_id}**. Since no players remained, the party was removed.",
                ephemeral=True,
            )
            return

        await _refresh_party_message(interaction, self.event_id, self.team_id, updated_team)
        await interaction.response.send_message(
            f"🚪 You left **Social Event Party #{self.team_id}** (your completed orders on that team were reset).",
            ephemeral=True,
        )


def build_party_view(event_id: int, team_id: int, is_full: bool) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(JoinPartyButton(event_id, team_id, disabled=is_full))
    view.add_item(LeavePartyButton(event_id, team_id))
    return view


class KampaiBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(
            command_prefix=Config.DISCORD_COMMAND_PREFIX,
            intents=intents,
            help_command=None,
        )
        self.last_chat_id = 0

    async def setup_hook(self):
        self.add_dynamic_items(JoinPartyButton, LeavePartyButton)
        try:
            await self.tree.sync()
        except Exception as e:
            print(f"[DISCORD BOT] Slash command sync warning: {e}", flush=True)
        self.last_chat_id = get_max_chat_id()
        self.poll_global_chat.start()
        self.poll_party_requests.start()

    async def on_ready(self):
        print(f"[DISCORD BOT] Logged in as {self.user} (ID: {self.user.id}) | Server v{Config.SERVER_VERSION}", flush=True)
        await self.change_presence(
            activity=discord.Game(name=f"Minions Paradise v{Config.SERVER_VERSION} | {Config.DISCORD_COMMAND_PREFIX}help")
        )

    async def on_message(self, message: discord.Message):
        if message.author.bot:
            return

        # Two-way bridge: forward normal Discord messages from chat channel into in-game global chat
        if (
            Config.DISCORD_CHAT_TWO_WAY
            and Config.DISCORD_CHAT_CHANNEL_ID
            and message.channel.id == Config.DISCORD_CHAT_CHANNEL_ID
            and not message.content.startswith(Config.DISCORD_COMMAND_PREFIX)
            and message.clean_content.strip()
        ):
            linked_uid = get_uid_by_discord_id(str(message.author.id))
            sender_id = linked_uid or f"discord_{message.author.display_name}"
            text = f"[Discord] {message.clean_content.strip()}"[:380]
            try:
                add_chat_message(sender_id, text)
                # Advance last_chat_id so we don't echo the Discord message back to Discord
                self.last_chat_id = max(self.last_chat_id, get_max_chat_id())
            except Exception as e:
                print(f"[DISCORD BOT] Failed to bridge Discord->Game chat: {e}", flush=True)

        await self.process_commands(message)

    @tasks.loop(seconds=3.0)
    async def poll_global_chat(self):
        if not Config.DISCORD_CHAT_CHANNEL_ID:
            return
        channel = self.get_channel(Config.DISCORD_CHAT_CHANNEL_ID)
        if not channel:
            return
        try:
            messages = get_chat_messages_since_id(self.last_chat_id, limit=25)
            for m in messages:
                self.last_chat_id = max(self.last_chat_id, m["id"])
                if str(m["message"]).startswith("[Discord] "):
                    continue
                await channel.send(f"💬 **[Lv.{m['level']}] {m['username']}:** {m['message']}")
        except Exception as e:
            print(f"[DISCORD BOT] Chat poll error: {e}", flush=True)

    @poll_global_chat.before_loop
    async def before_poll_chat(self):
        await self.wait_until_ready()

    @tasks.loop(seconds=5.0)
    async def poll_party_requests(self):
        channel_id = Config.DISCORD_PARTY_CHANNEL_ID or Config.DISCORD_CHAT_CHANNEL_ID
        if not channel_id:
            return
        channel = self.get_channel(channel_id)
        if not channel:
            return
        try:
            pending = get_pending_discord_party_requests()
            for req in pending:
                team = get_tse_team_by_id(req["team_id"])
                is_full = len(team.get("members", [])) >= 4 if team else False
                embed = build_party_embed(req, team)
                view = build_party_view(req["event_id"], req["team_id"], is_full)
                sent = await channel.send(embed=embed, view=view)
                mark_tse_party_discord_posted(req["id"], sent.id)
                if not hasattr(self, "_party_embed_cache"):
                    self._party_embed_cache = {}
                m_ids = tuple(m.get("id") for m in (team.get("members", []) if team else []))
                self._party_embed_cache[req["id"]] = (m_ids, req.get("status"), req.get("event_id"), True)

            # Sync existing posted Discord embeds & delete empty or expired party messages
            if not hasattr(self, "_party_embed_cache"):
                self._party_embed_cache = {}
            active_event_id = get_active_tse_event_id()
            posted = get_posted_tse_party_requests(limit=20)
            for req in posted:
                team = get_tse_team_by_id(req["team_id"])
                members = team.get("members", []) if team else []
                m_ids = tuple(m.get("id") for m in members)
                count = len(members)
                is_expired = (
                    req.get("status") == "closed"
                    or count == 0
                    or (active_event_id > 1 and int(req.get("event_id") or 0) not in (0, active_event_id))
                )
                if is_expired:
                    try:
                        msg = await channel.fetch_message(int(req["discord_message_id"]))
                        await msg.delete()
                    except Exception:
                        pass
                    try:
                        conn = get_db_connection()
                        conn.execute(
                            "UPDATE tse_party_requests SET status = 'closed', discord_message_id = '' WHERE id = ?",
                            (req["id"],),
                        )
                        conn.commit()
                        conn.close()
                    except Exception:
                        pass
                    self._party_embed_cache.pop(req["id"], None)
                    continue

                effective_status = "full" if count >= 4 else "open"
                state_key = (m_ids, effective_status, req.get("event_id"), True)
                if self._party_embed_cache.get(req["id"]) == state_key:
                    continue
                try:
                    msg = await channel.fetch_message(int(req["discord_message_id"]))
                    req_view = dict(req)
                    req_view["status"] = effective_status
                    embed = build_party_embed(req_view, team)
                    view = build_party_view(req["event_id"], req["team_id"], count >= 4)
                    await msg.edit(embed=embed, view=view)
                    self._party_embed_cache[req["id"]] = state_key
                except Exception:
                    self._party_embed_cache[req["id"]] = state_key
        except Exception as e:
            print(f"[DISCORD BOT] Party poll error: {e}", flush=True)

    @poll_party_requests.before_loop
    async def before_poll_party(self):
        await self.wait_until_ready()


bot = KampaiBot()


@bot.command(name="help", aliases=["commands"])
async def cmd_help(ctx: commands.Context):
    p = Config.DISCORD_COMMAND_PREFIX
    embed = discord.Embed(
        title="🍌 Minions Paradise — Bot Commands",
        description=f"Server Version: **{Config.SERVER_VERSION}**",
        color=discord.Color.gold(),
    )
    embed.add_field(name=f"{p}banana [uid/name]", value="View your island statistics (UID, Level, Sand Dollars, Doubloons, Playtime, etc.).", inline=False)
    embed.add_field(name=f"{p}islandhelp [filters]", value=f"Find a lost island! Example: `{p}islandhelp level:8-10 sand:20000 slots:5`", inline=False)
    embed.add_field(name=f"{p}link <uid> [password]", value="Link your Discord account to your game save (safe, no duplicates).", inline=False)
    embed.add_field(name=f"{p}unlink", value="Unlink your Discord account from your current game save.", inline=False)
    embed.add_field(name=f"{p}party [message]", value="Post a Social Event (TSE) party invite so others can join!", inline=False)
    embed.add_field(name=f"{p}joinparty <team_id>", value="Join an open Social Event party.", inline=False)
    embed.add_field(name=f"{p}leaderboard", value="Show the top 10 islands on the server.", inline=False)
    embed.add_field(name=f"{p}event / {p}server", value="Check active Timed Social Events and server status.", inline=False)
    await ctx.send(embed=embed)


@bot.command(name="banana")
async def cmd_banana(ctx: commands.Context, *, query: str = None):
    target_uid = None
    if query:
        q = query.strip()
        resolved = resolve_master_uid(q)
        if resolved:
            target_uid = resolved
        else:
            matches = search_islands(name=q, limit=1)
            if matches:
                target_uid = matches[0]["uid"]
    else:
        target_uid = get_uid_by_discord_id(str(ctx.author.id))
        if not target_uid:
            await ctx.send(
                f"🍌 Your Discord isn't linked to an island yet! Use `{Config.DISCORD_COMMAND_PREFIX}link <your_uid>` or connect via the Dashboard."
            )
            return

    stats = get_player_island_stats(target_uid) if target_uid else None
    if not stats:
        await ctx.send("❌ Could not find an island matching that UID or name.")
        return

    embed = discord.Embed(
        title=f"🏝️ {stats['name']}'s Island",
        color=discord.Color.gold(),
    )
    embed.add_field(name="UID", value=f"`{stats['uid']}`", inline=True)
    embed.add_field(name="Level", value=f"**{stats['level']}** ({stats['xp']:,} XP)", inline=True)
    embed.add_field(name="Playtime", value=format_playtime(stats["playtime"]), inline=True)
    embed.add_field(name="Sand Dollars", value=f"🪙 {stats['sand_dollars']:,}", inline=True)
    embed.add_field(name="Doubloons", value=f"🪙 {stats['doubloons']:,}", inline=True)
    embed.add_field(name="Expansions / Unlocks", value=f"{stats['expansions_unlocked']} / {stats['unlocks_count']}", inline=True)
    embed.add_field(name="Completed Orders", value=str(stats["completed_orders"]), inline=True)
    embed.add_field(name="Completed Quests", value=str(stats["completed_quests"]), inline=True)
    embed.add_field(
        name="Discord Link",
        value=f"✅ @{stats['discord_username']}" if stats["discord_id"] else "❌ Not Linked",
        inline=True,
    )
    if stats["last_updated"]:
        embed.set_footer(text=f"Last saved: {stats['last_updated']}")
    await ctx.send(embed=embed)


@bot.command(name="islandhelp")
async def cmd_islandhelp(ctx: commands.Context, *, query: str = None):
    if not query:
        p = Config.DISCORD_COMMAND_PREFIX
        await ctx.send(
            "🔍 **Island Recovery Helper**\n"
            "Tell me what you remember about your island! Reply within 60s (or run the command again) with any of these filters:\n"
            f"• `level:8-10` (or `level:9`)\n"
            f"• `sand:20000` (around 20,000 Sand Dollars)\n"
            f"• `doubloons:50`\n"
            f"• `slots:5` (number of land expansions/slots unlocked)\n"
            f"• `name:Kevin`\n\n"
            f"Example: `{p}islandhelp level:8-10 sand:20000 slots:5`"
        )

        def check(m: discord.Message):
            return m.author.id == ctx.author.id and m.channel.id == ctx.channel.id and not m.content.startswith(p)

        try:
            reply = await bot.wait_for("message", timeout=60.0, check=check)
            query = reply.content
        except asyncio.TimeoutError:
            return

    filters = parse_island_filters(query)
    if not filters:
        await ctx.send("⚠️ I couldn't parse any filters from that. Try e.g. `level:8-10 sand:20000`.")
        return

    results = search_islands(
        level_min=filters.get("level_min"),
        level_max=filters.get("level_max"),
        sand_dollars=filters.get("sand_dollars"),
        doubloons=filters.get("doubloons"),
        slots=filters.get("slots"),
        name=filters.get("name"),
        orders=filters.get("orders"),
        limit=5,
    )

    if not results:
        await ctx.send("😕 No islands matched those criteria. Try widening your level range or sand dollar estimate!")
        return

    embed = discord.Embed(
        title="🔍 Matching Islands Found",
        description=f"Showing top {len(results)} match(es). Use `{Config.DISCORD_COMMAND_PREFIX}link <UID>` to claim yours!",
        color=discord.Color.blue(),
    )
    for idx, r in enumerate(results, 1):
        link_str = f"Linked (@{r['discord_username']})" if r["discord_linked"] else "Unlinked"
        embed.add_field(
            name=f"{idx}. {r['name']} — UID `{r['uid']}`",
            value=(
                f"Lv. **{r['level']}** | Sand Dollars: {r['sand_dollars']:,} | Doubloons: {r['doubloons']:,} | "
                f"Expansions: {r['expansions_unlocked']} | Playtime: {format_playtime(r['playtime'])} | {link_str}"
            ),
            inline=False,
        )
    await ctx.send(embed=embed)


@bot.command(name="link")
async def cmd_link(ctx: commands.Context, uid: str = None, password: str = None):
    discord_id = str(ctx.author.id)
    discord_username = ctx.author.name
    discord_avatar = ctx.author.avatar.key if ctx.author.avatar else ""

    if not uid:
        existing = get_uid_by_discord_id(discord_id)
        if existing:
            stats = get_player_island_stats(existing)
            lvl = stats["level"] if stats else "?"
            await ctx.send(f"✅ Your Discord is already linked to UID `{existing}` (Lv. {lvl}).")
        else:
            await ctx.send(
                f"ℹ️ Usage: `{Config.DISCORD_COMMAND_PREFIX}link <your_uid> [password_if_set]`\n"
                f"You can also connect your save on the web Dashboard!"
            )
        return

    # Delete command message if a password was supplied in a public channel
    if password and ctx.guild is not None:
        try:
            await ctx.message.delete()
        except Exception:
            pass

    stats = get_player_island_stats(uid)
    if not stats:
        await ctx.send(f"❌ Player UID `{uid}` was not found in the database. Launch the game online at least once first!")
        return

    if stats["has_password"]:
        conn = get_db_connection()
        row = conn.execute("SELECT password FROM players WHERE uid = ?", (stats["uid"],)).fetchone()
        conn.close()
        if not password or (row and row["password"] != password):
            await ctx.send("🔒 This save is password-protected! Provide your password: `!link <uid> <password>` or link via the Dashboard.")
            return

    ok, status_code, info = link_discord_direct(
        uid, discord_id, discord_username, discord_avatar, force=False
    )
    if ok:
        if status_code == "already_linked_same":
            await ctx.send(f"ℹ️ Your Discord is already linked to UID `{info['uid']}`! No duplicate link created.")
        else:
            await ctx.send(f"✅ Successfully linked your Discord to **{stats['name']}** (`{info['uid']}`, Lv. {stats['level']})!")
    elif status_code == "discord_used_elsewhere":
        await ctx.send(
            f"⚠️ Your Discord is already linked to a different island (`{info['conflict_uid']}`). "
            f"Use `{Config.DISCORD_COMMAND_PREFIX}unlink` first or use the Dashboard to switch saves."
        )
    elif status_code == "player_has_other_discord":
        await ctx.send(
            "❌ That island is already linked to another Discord account! Unlink it from the Dashboard first if you own it."
        )
    else:
        await ctx.send(f"❌ Could not link account ({status_code}).")


@bot.command(name="unlink")
async def cmd_unlink(ctx: commands.Context):
    discord_id = str(ctx.author.id)
    uid = get_uid_by_discord_id(discord_id)
    if not uid:
        await ctx.send("ℹ️ Your Discord account is not linked to any island.")
        return
    if unlink_discord_account(uid):
        await ctx.send(f"✅ Unlinked your Discord from UID `{uid}`. Your island save remains intact.")
    else:
        await ctx.send("❌ Failed to unlink account.")


async def _send_private(ctx: commands.Context, content: str):
    """Sends a response visible only to the caller (ephemeral for /slash, DM or auto-deleting for !prefix)."""
    if ctx.interaction is not None:
        await ctx.send(content, ephemeral=True)
        return
    try:
        await ctx.message.delete()
    except Exception:
        pass
    try:
        await ctx.author.send(content)
    except Exception:
        await ctx.send(content, delete_after=8)


@bot.hybrid_command(name="party", description="Post a Social Event party invite to the party channel")
async def cmd_party(ctx: commands.Context, *, message: str = ""):
    uid = get_uid_by_discord_id(str(ctx.author.id))
    if not uid:
        await _send_private(ctx, f"❌ Link your island first with `{Config.DISCORD_COMMAND_PREFIX}link <uid>`!")
        return

    event_id = get_active_tse_event_id()
    team, _ = get_tse_team_for_user(event_id, uid)
    if not team:
        team, _ = create_tse_team_for_user(event_id, uid)

    team_id = team["id"]
    req_id, created = create_tse_party_request(event_id, team_id, uid, message[:200])
    if not created:
        await _send_private(ctx, f"ℹ️ Your party **#{team_id}** is already listed as open!")
        return

    # If posted in a different channel than party channel, confirm privately; background loop will post to party channel
    # Or if no party channel is configured, post right in this channel
    target_channel_id = Config.DISCORD_PARTY_CHANNEL_ID or Config.DISCORD_CHAT_CHANNEL_ID
    if not target_channel_id:
        req = {"id": req_id, "event_id": event_id, "team_id": team_id, "host_uid": uid, "host_name": ctx.author.display_name, "message": message[:200], "status": "open"}
        view = build_party_view(event_id, team_id, len(team.get("members", [])) >= 4)
        sent = await ctx.channel.send(embed=build_party_embed(req, team), view=view)
        mark_tse_party_discord_posted(req_id, sent.id)
        if ctx.interaction is not None:
            await ctx.send(f"🎉 Party **#{team_id}** posted!", ephemeral=True)
    else:
        await _send_private(ctx, f"🎉 Party **#{team_id}** created and queued for the party channel!")


@bot.command(name="joinparty")
async def cmd_joinparty(ctx: commands.Context, team_id: int):
    uid = get_uid_by_discord_id(str(ctx.author.id))
    if not uid:
        await ctx.send(f"❌ Link your island first with `{Config.DISCORD_COMMAND_PREFIX}link <uid>`!")
        return

    team = get_tse_team_by_id(team_id)
    if not team:
        await ctx.send(f"❌ Party #{team_id} does not exist.")
        return

    ok, err = join_tse_team(team_id, uid)
    if not ok:
        await ctx.send(f"⚠️ Could not join Party #{team_id}: {err}")
        return
    await ctx.send(f"✅ You joined **Social Event Party #{team_id}**! Launch the game to see your teammates.")


@bot.command(name="leaderboard", aliases=["top", "lb"])
async def cmd_leaderboard(ctx: commands.Context):
    from utils.db import resolve_display_name
    conn = get_db_connection()
    rows = conn.execute(
        "SELECT uid, name, custom_name, discord_username, PlayerLevel, xp FROM players ORDER BY PlayerLevel DESC, xp DESC LIMIT 10"
    ).fetchall()
    conn.close()
    if not rows:
        await ctx.send("No players registered yet.")
        return
    lines = []
    for idx, r in enumerate(rows, 1):
        display = resolve_display_name(
            r["uid"], name=r["name"], custom_name=r["custom_name"], discord_username=r["discord_username"]
        )
        lines.append(f"**{idx}. {display}** — Lv. {r['PlayerLevel'] or 1} ({(r['xp'] or 0):,} XP)")
    embed = discord.Embed(title="🏆 Top 10 Islands", description="\n".join(lines), color=discord.Color.gold())
    await ctx.send(embed=embed)


@bot.command(name="event", aliases=["events"])
async def cmd_event(ctx: commands.Context):
    open_parties = get_open_tse_party_requests()
    event_id = get_active_tse_event_id()
    embed = discord.Embed(
        title="🎊 Timed Social Event Status",
        description=f"Active Event ID: **{event_id}**\nOpen Discord Parties: **{len(open_parties)}**",
        color=discord.Color.purple(),
    )
    for r in open_parties[:5]:
        team = get_tse_team_by_id(r["team_id"])
        cnt = len(team["members"]) if team else 0
        embed.add_field(
            name=f"Party #{r['team_id']} ({cnt}/4)",
            value=f"Host: {r['host_name']} — `{Config.DISCORD_COMMAND_PREFIX}joinparty {r['team_id']}`",
            inline=False,
        )
    await ctx.send(embed=embed)


@bot.command(name="server", aliases=["status"])
async def cmd_server(ctx: commands.Context):
    conn = get_db_connection()
    player_count = conn.execute("SELECT COUNT(*) FROM players").fetchone()[0]
    conn.close()
    embed = discord.Embed(title="🖥️ OpenMP Server Status", color=discord.Color.green())
    embed.add_field(name="Version", value=Config.SERVER_VERSION, inline=True)
    embed.add_field(name="Mode", value="Public" if Config.IS_PUBLIC else "Local", inline=True)
    embed.add_field(name="Registered Islands", value=str(player_count), inline=True)
    await ctx.send(embed=embed)


def start_discord_bot_in_thread():
    """Starts the Discord bot in a background daemon thread if DISCORD_BOT_TOKEN is configured."""
    token = Config.DISCORD_BOT_TOKEN
    if not token or not Config.DISCORD_BOT_ENABLED:
        print("[DISCORD BOT] Disabled or no DISCORD_BOT_TOKEN configured; skipping bot startup.", flush=True)
        return None

    def _runner():
        try:
            init_db()
            bot.run(token, log_handler=None)
        except Exception as e:
            print(f"[DISCORD BOT] Bot exited with error: {e}", flush=True)

    t = threading.Thread(target=_runner, daemon=True, name="DiscordBotThread")
    t.start()
    print("[DISCORD BOT] Starting Discord bot in background thread...", flush=True)
    return t


if __name__ == "__main__":
    if not Config.DISCORD_BOT_TOKEN:
        print("Error: DISCORD_BOT_TOKEN is not set in .env or environment variables.")
        raise SystemExit(1)
    init_db()
    bot.run(Config.DISCORD_BOT_TOKEN)
