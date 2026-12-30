import time
from Unit_tests.base_test import BaseServerTestCase
from utils.db import get_db_connection, compute_auto_sell_seconds


class TestShopAndChat(BaseServerTestCase):
    def _set_discord_username(self, uid, discord_username):
        conn = get_db_connection()
        conn.execute(
            "UPDATE players SET discord_username = ? WHERE uid = ?",
            (discord_username, uid),
        )
        conn.commit()
        conn.close()

    def test_chat_prefers_discord_username(self):
        uid = "1000555666"
        self.create_dummy_player(uid=uid, name="FallbackBob")
        self._set_discord_username(uid, "RealDiscordBob")

        # Direct userId post
        r1 = self.client.post("/chat", json={"userId": uid, "text": "hello world"})
        self.assertEqual(r1.status_code, 200)

        # Legacy "Minion <uid>" post
        r2 = self.client.post("/chat", data={"user": f"Minion {uid}", "text": "legacy msg"})
        self.assertEqual(r2.status_code, 200)

        # Unlinked user fallback
        r3 = self.client.post("/chat", data={"user": "Minion 99991234", "text": "anon msg"})
        self.assertEqual(r3.status_code, 200)

        res = self.client.get("/chat")
        self.assertEqual(res.status_code, 200)
        messages = res.get_json()["messages"]
        self.assertEqual(len(messages), 3)
        self.assertEqual(messages[0]["user"], "RealDiscordBob")
        self.assertEqual(messages[1]["user"], "RealDiscordBob")
        self.assertEqual(messages[2]["user"], "Minion 1234")

    def test_auto_sell_speed_scales_with_price(self):
        fast = compute_auto_sell_seconds(price=5, quantity=1, base_price=20)
        normal = compute_auto_sell_seconds(price=20, quantity=1, base_price=20)
        slow = compute_auto_sell_seconds(price=40, quantity=1, base_price=20)
        self.assertLess(fast, normal)
        self.assertLess(normal, slow)

    def test_shop_listing_buy_and_collect_flow(self):
        seller = "seller_101"
        buyer = "buyer_202"
        self.create_dummy_player(uid=seller, name="SellerMinion")
        self.create_dummy_player(uid=buyer, name="BuyerMinion")
        self._set_discord_username(seller, "SellerDiscord")

        # Create listing
        create_res = self.client.post("/api/shop/listings", json={
            "seller_uid": seller,
            "item_def_id": 500,
            "quantity": 3,
            "price": 120,
            "base_price": 100,
        })
        self.assertEqual(create_res.status_code, 201)
        listing = create_res.get_json()["listing"]
        listing_id = listing["id"]
        self.assertEqual(listing["sellerName"], "SellerDiscord")
        self.assertEqual(listing["status"], "active")
        self.assertIsNotNone(listing["autoSellAt"])

        # Visible to buyer, excluded for seller
        buyer_view = self.client.get(f"/api/shop/listings?exclude_uid={buyer}").get_json()["listings"]
        self.assertEqual(len(buyer_view), 1)
        seller_view = self.client.get(f"/api/shop/listings?exclude_uid={seller}").get_json()["listings"]
        self.assertEqual(len(seller_view), 0)

        # Cannot buy own listing
        self_buy = self.client.post(f"/api/shop/listings/{listing_id}/buy", json={"buyer_uid": seller})
        self.assertEqual(self_buy.status_code, 400)

        # Buyer purchases listing
        buy_res = self.client.post(f"/api/shop/listings/{listing_id}/buy", json={"buyer_uid": buyer})
        self.assertEqual(buy_res.status_code, 200)
        self.assertEqual(buy_res.get_json()["listing"]["status"], "sold")
        self.assertFalse(buy_res.get_json()["listing"]["isNpcSale"])

        # Double-buy rejected
        dup_buy = self.client.post(f"/api/shop/listings/{listing_id}/buy", json={"buyer_uid": "other_303"})
        self.assertEqual(dup_buy.status_code, 409)

        # Seller collects proceeds
        collect_res = self.client.post(f"/api/shop/listings/{listing_id}/collect", json={"seller_uid": seller})
        self.assertEqual(collect_res.status_code, 200)
        self.assertEqual(collect_res.get_json()["sandDollars"], 120)

        # Double-collect rejected
        dup_collect = self.client.post(f"/api/shop/listings/{listing_id}/collect", json={"seller_uid": seller})
        self.assertEqual(dup_collect.status_code, 409)

    def test_shop_cancel_and_npc_auto_sell(self):
        seller = "seller_npc"
        self.create_dummy_player(uid=seller, name="NpcSeller")

        # Cancel flow
        r1 = self.client.post("/api/shop/listings", json={
            "seller_uid": seller, "item_def_id": 501, "quantity": 1, "price": 50
        })
        l1 = r1.get_json()["listing"]["id"]
        cancel_res = self.client.post(f"/api/shop/listings/{l1}/cancel", json={"seller_uid": seller})
        self.assertEqual(cancel_res.status_code, 200)
        self.assertEqual(cancel_res.get_json()["listing"]["status"], "cancelled")

        # NPC auto-sell fallback
        r2 = self.client.post("/api/shop/listings", json={
            "seller_uid": seller, "item_def_id": 502, "quantity": 2, "price": 30
        })
        l2 = r2.get_json()["listing"]["id"]
        conn = get_db_connection()
        conn.execute("UPDATE marketplace_listings SET auto_sell_at = ? WHERE id = ?", (int(time.time()) - 1, l2))
        conn.commit()
        conn.close()

        my_listings = self.client.get(f"/api/shop/my-listings/{seller}").get_json()["listings"]
        sold = next(x for x in my_listings if x["id"] == l2)
        self.assertEqual(sold["status"], "sold")
        self.assertTrue(sold["isNpcSale"])
        self.assertEqual(sold["buyerUid"], "npc_market")

        summary = self.client.get("/api/shop/summary").get_json()
        self.assertEqual(summary["activeCount"], 0)
        self.assertEqual(summary["soldCount"], 1)
        self.assertEqual(summary["cancelledCount"], 1)
