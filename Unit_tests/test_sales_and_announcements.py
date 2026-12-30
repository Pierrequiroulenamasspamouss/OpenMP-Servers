import json
import os
from tests.base_test import BaseServerTestCase
from config import Config

class TestSalesAndAnnouncements(BaseServerTestCase):
    def test_market_prices(self):
        res = self.client.get("/rest/market_prices")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(isinstance(data, dict))

    def test_sales_fetch_active_packs(self):
        uid = "sales_user_1"
        self.create_dummy_player(uid=uid)

        res = self.client.get(f"/rest/sales/{uid}/v2")
        self.assertEqual(res.status_code, 200)
        sales = res.get_json()
        self.assertTrue(isinstance(sales, list))
        self.assertGreater(len(sales), 0)

    def test_server_announcement_configuration(self):
        # Configure a test server announcement popup
        announcement_payload = {
            "enabled": True,
            "title": "Hello world",
            "message": "Welcome players!",
            "pack_id": "55000",
            "free_gift": True
        }
        post_res = self.client.post("/api/admin/announcement", json=announcement_payload)
        self.assertEqual(post_res.status_code, 200)

        # GET announcement
        get_res = self.client.get("/api/admin/announcement")
        self.assertEqual(get_res.status_code, 200)
        self.assertEqual(get_res.get_json()["title"], "Hello world")

        # Now fetch sales for a player: verify pack 55000 is injected with custom title
        uid = "ann_player"
        self.create_dummy_player(uid=uid)

        sales_res = self.client.get(f"/rest/sales/{uid}/v2")
        self.assertEqual(sales_res.status_code, 200)
        sales = sales_res.get_json()

        ann_pack = next((s for s in sales if str(s.get("SaleId")) == "55000"), None)
        self.assertIsNotNone(ann_pack)
        sale_def = json.loads(ann_pack["SaleDefinition"])
        self.assertEqual(sale_def.get("localizedKey"), "Hello world")
        self.assertTrue(sale_def.get("freeGift"))
        self.assertFalse(sale_def.get("DISABLED", False))

        # Disable announcement
        self.client.post("/api/admin/announcement", json={"enabled": False})
