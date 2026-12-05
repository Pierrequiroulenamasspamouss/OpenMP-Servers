### 🖥️ [SERVER] (v0.0.7)
A Flask-based private server implementation for Minions Paradise (OpenMP).
- **routes/**: API endpoints for game state, user profiles, Dashboard, global chat, sales/marketplace, and TSE events.
- **utils/**: Database handlers (SQLite), profile generation, rolling backups, and logging utilities.
- **discord_bot.py**: Discord bot (`!banana`, `!islandhelp`, `!link`, `!unlink`, `!party`, `!joinparty`, `!leaderboard`, `!event`, `!server`) + two-way global chat bridge & TSE party invites.
- **html/dashboard.html**: Web Dashboard with Discord OAuth login & save linking, island stats, inventory editor, and event toggles.
- **marketplace/**: Definitions for in-game shop items and promotional offers.
- **nopromousers.txt**: A list of UIDs for which promotional offers are restricted.