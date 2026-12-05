import json
import time
import unittest

from Unit_tests.base_test import BaseServerTestCase
import utils.db as db_utils
from routes.user import pending_dashboard_auth
from discord_bot import parse_island_filters, format_playtime


class TestDiscordBotAndDashboard(BaseServerTestCase):
    def test_server_version_007(self):
        resp = self.client.get("/ping")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data["version"], "0.0.7")

        v_resp = self.client.get("/api/version")
        self.assertEqual(v_resp.status_code, 200)
        v_data = v_resp.get_json()
        self.assertEqual(v_data["version"], "0.0.7")
        self.assertEqual(v_data["latestVersion"], "0.0.7")

    def test_island_stats_and_search(self):
        inv1 = [
            {"ID": 0, "Definition": 0, "Quantity": 20500},
            {"ID": 1, "Definition": 1, "Quantity": 120},
            {"ID": 2, "Definition": 2, "Quantity": 4500},
            {"ID": 99, "Definition": 3100, "PurchasedExpansions": [1, 2, 3, 4, 5]},
        ]
        self.create_dummy_player(uid="u_target", name="BananaKing", level=9, xp=4500, playtime=3600, inventory=inv1)
        self.create_dummy_player(uid="u_other", name="Stuart", level=2, xp=100, playtime=60)
        conn = db_utils.get_db_connection()
        conn.execute("UPDATE players SET PlayerLevel = 9, name = 'BananaKing' WHERE uid = 'u_target'")
        conn.execute("UPDATE players SET PlayerLevel = 2, name = 'Stuart' WHERE uid = 'u_other'")
        conn.commit()
        conn.close()

        stats = db_utils.get_player_island_stats("u_target")
        self.assertIsNotNone(stats)
        self.assertEqual(stats["sand_dollars"], 20500)
        self.assertEqual(stats["doubloons"], 120)
        self.assertEqual(stats["expansions_unlocked"], 5)
        self.assertEqual(stats["level"], 9)

        filters = parse_island_filters("level:8-10 sand:20000 slots:5")
        self.assertEqual(filters["level_min"], 8)
        self.assertEqual(filters["level_max"], 10)
        self.assertEqual(filters["sand_dollars"], 20000)
        self.assertEqual(filters["slots"], 5)

        matches = db_utils.search_islands(
            level_min=filters["level_min"],
            level_max=filters["level_max"],
            sand_dollars=filters["sand_dollars"],
            slots=filters["slots"],
        )
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["uid"], "u_target")
        self.assertEqual(format_playtime(3665), "1h 1m")

    def test_link_discord_anti_duplicate_and_conflicts(self):
        self.create_dummy_player(uid="p1", name="IslandOne", level=5)
        self.create_dummy_player(uid="p2", name="IslandTwo", level=10)

        # 1. Clean link
        ok, code, info = db_utils.link_discord_direct("p1", "999001", "Alice", "av1")
        self.assertTrue(ok)
        self.assertEqual(code, "linked")
        self.assertEqual(db_utils.get_uid_by_discord_id("999001"), "p1")

        # 2. Re-linking same Discord to same player does not duplicate
        ok2, code2, _ = db_utils.link_discord_direct("p1", "999001", "Alice", "av1")
        self.assertTrue(ok2)
        self.assertEqual(code2, "already_linked_same")
        row = self.get_db_row("p1")
        d_json = json.loads(row["DISCORD"])
        self.assertEqual(d_json["uids"], ["p1"])

        # 3. Linking same Discord to p2 triggers conflict
        ok3, code3, info3 = db_utils.link_discord_direct("p2", "999001", "Alice", "av1", force=False)
        self.assertFalse(ok3)
        self.assertEqual(code3, "discord_used_elsewhere")
        self.assertEqual(info3["conflict_uid"], "p1")

        # 4. Linking a different Discord to p1 triggers player_has_other_discord
        ok4, code4, info4 = db_utils.link_discord_direct("p1", "888002", "Bob", "av2", force=False)
        self.assertFalse(ok4)
        self.assertEqual(code4, "player_has_other_discord")
        self.assertEqual(info4["existing_discord_id"], "999001")

        # 5. Force move Discord from p1 to p2
        ok5, code5, _ = db_utils.link_discord_direct("p2", "999001", "Alice", "av1", force=True)
        self.assertTrue(ok5)
        self.assertEqual(code5, "linked")
        self.assertEqual(db_utils.get_uid_by_discord_id("999001"), "p2")
        self.assertEqual(self.get_db_row("p1")["DISCORD"], "")

        # 6. Unlink
        self.assertTrue(db_utils.unlink_discord_account("p2"))
        self.assertIsNone(db_utils.get_uid_by_discord_id("999001"))

    def test_dashboard_profile_status_and_discord_conflict_resolution(self):
        self.create_dummy_player(uid="dash_a", name="SaveA", level=4)
        self.create_dummy_player(uid="dash_b", name="SaveB", level=12)
        conn = db_utils.get_db_connection()
        conn.execute("UPDATE players SET PlayerLevel = 4, name = 'SaveA' WHERE uid = 'dash_a'")
        conn.execute("UPDATE players SET PlayerLevel = 12, name = 'SaveB' WHERE uid = 'dash_b'")
        conn.commit()
        conn.close()
        db_utils.link_discord_direct("dash_b", "777123", "Tester", "av")

        resp = self.client.get("/api/dashboard/profile_status?uid=dash_a&token=tok_dash_a")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data["server_version"], "0.0.7")
        self.assertEqual(data["stats"]["level"], 4)

        nonce = "testnonce123"
        pending_dashboard_auth[nonce] = {
            "ts": time.time(),
            "mode": "dashboard_link",
            "status": "conflict",
            "uid": "dash_a",
            "token": "tok_dash_a",
            "conflict_uid": "dash_b",
            "discord_id": "777123",
            "discord_username": "Tester",
            "discord_avatar": "av",
        }

        res_auth = self.client.get(f"/api/dashboard/discord_auth_result?nonce={nonce}")
        self.assertEqual(res_auth.status_code, 200)
        self.assertEqual(res_auth.get_json()["status"], "conflict")

        resolve_resp = self.client.post(
            "/api/dashboard/discord_resolve_conflict",
            json={"uid": "dash_a", "token": "tok_dash_a", "nonce": nonce, "action": "move_to_current"},
        )
        self.assertEqual(resolve_resp.status_code, 200)
        self.assertEqual(resolve_resp.get_json()["status"], "linked")
        self.assertEqual(db_utils.get_uid_by_discord_id("777123"), "dash_a")

    def test_tse_party_requests_and_chat_since_id(self):
        self.create_dummy_player(uid="host_1", name="HostPlayer", level=11)
        self.create_dummy_player(uid="joiner_1", name="JoinerPlayer", level=7)
        conn = db_utils.get_db_connection()
        conn.execute("UPDATE players SET PlayerLevel = 11, name = 'HostPlayer' WHERE uid = 'host_1'")
        conn.execute("UPDATE players SET PlayerLevel = 7, name = 'JoinerPlayer' WHERE uid = 'joiner_1'")
        conn.commit()
        conn.close()

        resp = self.client.post(
            "/rest/tse/event/1/team/0/user/host_1/party_request",
            json={"message": "Need help!"},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertTrue(body["success"])
        self.assertTrue(body["created"])
        team_id = body["teamId"]

        pending = db_utils.get_pending_discord_party_requests()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["team_id"], team_id)

        db_utils.mark_tse_party_discord_posted(pending[0]["id"], "123456789")
        self.assertEqual(len(db_utils.get_pending_discord_party_requests()), 0)

        joined, err = db_utils.join_tse_team(team_id, "joiner_1")
        self.assertTrue(joined)
        self.assertIsNone(err)

        list_resp = self.client.get("/rest/tse/party_requests")
        self.assertEqual(list_resp.status_code, 200)
        reqs = list_resp.get_json()["requests"]
        self.assertEqual(len(reqs), 1)
        self.assertEqual(reqs[0]["memberCount"], 2)

        # Global chat ID polling
        start_id = db_utils.get_max_chat_id()
        db_utils.add_chat_message("host_1", "Hello Discord!")
        msgs = db_utils.get_chat_messages_since_id(start_id)
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["message"], "Hello Discord!")
        self.assertEqual(msgs[0]["username"], "HostPlayer")
        self.assertEqual(msgs[0]["level"], 11)

    def test_device_logging_on_login_and_db_migration(self):
        self.create_dummy_player(uid="dev_u1", name="DeviceTester", level=6)

        resp = self.client.post(
            "/rest/user/login",
            json={"userId": "dev_u1", "platform": "Android", "deviceModel": "Pixel 8", "clientVersion": "0.0.7"},
            headers={"User-Agent": "UnityPlayer/6000.0 (Android)"},
        )
        self.assertEqual(resp.status_code, 200)

        # Release session before logging in from a second device
        db_utils.release_device_session("dev_u1")

        # Log in a second time from Windows
        resp2 = self.client.post(
            "/rest/user/session",
            json={"userId": "dev_u1", "platform": "Windows", "deviceModel": "PC", "clientVersion": "0.0.7"},
            headers={"User-Agent": "UnityPlayer/6000.0 (Windows)"},
        )
        self.assertEqual(resp2.status_code, 200)

        stats = db_utils.get_player_island_stats("dev_u1")
        self.assertEqual(len(stats["devices"]), 2)
        platforms = {d["platform"] for d in stats["devices"]}
        self.assertEqual(platforms, {"Android", "Windows"})

        # Verify init_db() safely migrates an existing DB without the devices column
        conn = db_utils.get_db_connection()
        conn.execute("ALTER TABLE players DROP COLUMN devices")
        conn.commit()
        conn.close()
        db_utils.init_db()
        row = self.get_db_row("dev_u1")
        self.assertIn("devices", row)

    def test_multi_uid_single_shared_save_and_concurrent_login_rejection(self):
        self.create_dummy_player(uid="uid_a", name="PhoneSave", level=5)
        self.create_dummy_player(uid="uid_b", name="PCSave", level=14)
        conn = db_utils.get_db_connection()
        conn.execute("UPDATE players SET PlayerLevel = 5, name = 'PhoneSave', password = 'secret' WHERE uid = 'uid_a'")
        conn.execute("UPDATE players SET PlayerLevel = 14, name = 'PCSave' WHERE uid = 'uid_b'")
        conn.commit()
        conn.close()

        d_id = "555000111"
        d_tok = f"tok_discord_{d_id}"

        # 1. Account with 0 UIDs initially
        r0 = self.client.get(f"/api/dashboard/discord_account?discord_id={d_id}&discord_token={d_tok}")
        self.assertEqual(r0.status_code, 200)
        self.assertFalse(r0.get_json()["linked"])

        # 2. Wrong password on uid_a rejected
        r_bad = self.client.post("/api/dashboard/discord_link_uid", json={
            "discord_id": d_id, "discord_token": d_tok, "target_uid": "uid_a", "password": "wrong"
        })
        self.assertEqual(r_bad.status_code, 400)

        # 3. Link uid_a with correct password
        r1 = self.client.post("/api/dashboard/discord_link_uid", json={
            "discord_id": d_id, "discord_token": d_tok, "target_uid": "uid_a", "password": "secret"
        })
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.get_json()["status"], "linked")

        # 4. Link uid_b -> prompts choose_save
        r2 = self.client.post("/api/dashboard/discord_link_uid", json={
            "discord_id": d_id, "discord_token": d_tok, "target_uid": "uid_b", "keep_save_of": "ask"
        })
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.get_json()["status"], "choose_save")

        # 5. Merge keeping uid_b's higher-level save -> ONE shared row for both uid_a and uid_b
        r3 = self.client.post("/api/dashboard/discord_link_uid", json={
            "discord_id": d_id, "discord_token": d_tok, "target_uid": "uid_b", "keep_save_of": "new"
        })
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(r3.get_json()["status"], "merged")
        self.assertEqual(db_utils.resolve_master_uid("uid_a"), db_utils.resolve_master_uid("uid_b"))
        self.assertEqual(db_utils.get_player_island_stats("uid_a")["level"], 14)

        # 6. Concurrent login rejection: Device 1 logs in with uid_a, Device 2 tries uid_b
        l1 = self.client.post(
            "/rest/user/login",
            json={"userId": "uid_a", "platform": "Android", "deviceId": "dev_android_1"},
        )
        self.assertEqual(l1.status_code, 200)

        l2 = self.client.post(
            "/rest/user/login",
            json={"userId": "uid_b", "platform": "Windows", "deviceId": "dev_win_2"},
        )
        self.assertEqual(l2.status_code, 409)
        self.assertEqual(l2.get_json()["error"]["message"], "CONCURRENT_LOGIN")

        # 7. Release lock via Dashboard, then Device 2 can log in
        rel = self.client.post("/api/dashboard/discord_release_session", json={
            "discord_id": d_id, "discord_token": d_tok
        })
        self.assertEqual(rel.status_code, 200)

        l3 = self.client.post(
            "/rest/user/login",
            json={"userId": "uid_b", "platform": "Windows", "deviceId": "dev_win_2"},
        )
        self.assertEqual(l3.status_code, 200)

    def test_consolidated_uid_returns_only_first_uid_to_client(self):
        self.create_dummy_player(uid="1066557658", name="MultiPlayer", level=10)
        self.create_dummy_player(uid="9999999999", name="Anon", level=1)
        conn = db_utils.get_db_connection()
        conn.execute(
            "UPDATE players SET uid = '1066557658, 1795443141, 2712230254', ID = '1066557658, 1795443141, 2712230254', DISCORD = ? WHERE uid = '1066557658'",
            (json.dumps({"id": "123456", "uids": ["1066557658", "1795443141", "2712230254"]}),),
        )
        conn.commit()
        conn.close()

        # 1. Forward relink must return only the first UID, not the comma-separated list
        rel = self.client.post(
            "/rest/v2/user/9999999999/identity/anon1",
            json={"toUserId": "1066557658", "identityType": "discord", "externalId": "123456"},
        )
        self.assertEqual(rel.status_code, 200)
        self.assertEqual(rel.get_json()["userId"], "1066557658")

        # 2. Login even if client sends comma-separated userId must normalize to first UID
        login_resp = self.client.post(
            "/rest/user/login",
            json={"userId": "1066557658, 1795443141, 2712230254"},
        )
        self.assertEqual(login_resp.status_code, 200)
        self.assertEqual(login_resp.get_json()["userId"], "1066557658")

        # 3. Gamestate even if requested with comma-separated UID must return clean single ID
        gs = self.client.get("/rest/gamestate/1066557658,%201795443141,%202712230254")
        self.assertEqual(gs.status_code, 200)
        gs_json = gs.get_json()
        self.assertEqual(gs_json["ID"], "1066557658")
        self.assertEqual(gs_json["uid"], "1066557658")


if __name__ == "__main__":
    unittest.main()
