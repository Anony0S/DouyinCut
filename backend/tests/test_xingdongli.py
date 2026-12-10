import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from app.ai.providers import CloudConfig
from app.api import create_app
from app.core.config import Settings
from app.core.domain import Asset, Canvas, Clip, Plan
from app.product_platform import xingdongli


class XingdongliTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.app = create_app(Settings(Path(workspace.name)), token="local-test")
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.headers = {"X-Session-Token": "local-test"}
        self.token = ""
        self.requests = []
        self.expired = False
        self.sms_error = None
        self.login_token = "fixture-token"
        self.scopes = [{"id": 42, "nickname": "达人 A"}]
        self.addCleanup(patch.stopall)
        patch.object(xingdongli, "read_secret", side_effect=lambda _: self.token).start()
        patch.object(xingdongli, "write_secret", side_effect=self.store_token).start()
        patch.object(xingdongli.XingdongliService, "_client", side_effect=self.remote_client).start()

    def store_token(self, key, token):
        self.assertEqual(key, xingdongli.TOKEN_KEY)
        self.token = token

    def remote_client(self, token=None):
        headers = {**xingdongli.MINI_PROGRAM_HEADERS, "member-token": token} if token else dict(xingdongli.MINI_PROGRAM_HEADERS)
        return httpx.Client(base_url=xingdongli.ORIGIN,
                            headers=headers,
                            transport=httpx.MockTransport(self.remote_request))

    def remote_request(self, request):
        self.requests.append(request)
        path = request.url.path
        if path == "/frontend/member/send-sms":
            if self.sms_error:
                return httpx.Response(200, json={"success": False, "code": 400, "message": self.sms_error})
            return httpx.Response(200, json={"success": True, "message": None, "code": None, "data": None})
        if path == "/frontend/member/wechat-sms-login":
            payload = json.loads(request.content)
            if payload.get("smsCode") == "000000":
                return httpx.Response(200, json={
                    "success": False, "code": 400,
                    "message": f"验证码错误 {payload.get('mobile')} {payload.get('smsCode')}",
                })
            return httpx.Response(200, json={
                "success": True, "message": None, "code": None,
                "data": {
                    "token": self.login_token,
                    "member": {"id": 1, "mobile": payload.get("mobile"), "nickname": "测试账号", "weixinOpenid": "private"},
                },
            })
        if request.headers.get("member-token") == "invalid":
            return httpx.Response(401, json={"message": "invalid"})
        if path == "/frontend/member/get":
            value = {"id": 1, "mobile": "13800001234", "nickname": "测试账号", "weixinOpenid": "private"}
        elif path == "/frontend/contract/contractIp":
            value = self.scopes
        elif path == "/frontend/product/list-by-ip":
            if self.expired:
                return httpx.Response(200, json={"success": False, "code": 401, "message": "expired"})
            value = {"total": 21, "data": [
                {"id": "relation", "productId": "9912345678901234567", "productName": "测试商品",
                 "productImg": "https://lf26-cm.ecombdstatic.com/product.jpg", "todaySale": 0,
                 "productPrice": 12.5, "createTime": " 2026-11-23 16:30:22 ",
                 "promotionUrl": "https://example.com/product?id=9912345678901234567&source=fixture"},
                {"productId": "2", "productName": "原 CDN 商品",
                 "productImg": "https://lf3-cm.ecombdstatic.com/product.jpg"},
                {"productId": "3", "productName": "其他来源商品",
                 "productImg": "https://lf26-cm.ecombdstatic.com.example.com/product.jpg", "promotionUrl": "  "},
            ]}
            keyword = json.loads(request.content)["searchProduct"]
            if keyword == "无图":
                value = {"total": 1, "data": value["data"][-1:]}
            elif keyword == "无结果":
                value = {"total": 0, "data": []}
        else:
            raise AssertionError(path)
        return httpx.Response(200, json={"success": True, "data": value})

    def send_code(self, mobile="13800001234"):
        return self.client.post("/api/v1/product-platform/xingdongli/send-code", headers=self.headers,
                                json={"mobile": mobile})

    def login(self, mobile="13800001234", sms_code="123456"):
        return self.client.post("/api/v1/product-platform/xingdongli/login", headers=self.headers,
                                json={"mobile": mobile, "sms_code": sms_code})

    def bind(self, ip_id="42"):
        return self.client.post("/api/v1/live/monitors", headers=self.headers,
                                json={"url": "https://live.douyin.com/123", "name": "测试直播间",
                                      "product_platform": {"platform": "xingdongli", "ip_id": ip_id}})

    def search(self, monitor_id, keyword, start=0, **options):
        return self.client.post("/api/v1/product-platform/products/search", headers=self.headers,
                                json={"monitor_id": monitor_id, "keyword": keyword, "start": start, **options})

    def test_sms_send_code_protocol_cooldown_and_log_redaction(self):
        self.assertEqual(self.client.post("/api/v1/product-platform/xingdongli/send-code",
                                          json={"mobile": "13800001234"}).status_code, 401)
        self.assertEqual(self.send_code("bad").status_code, 422)
        self.sms_error = "手机号 13800001234 发送失败"
        failed = self.send_code("13800001234")
        self.assertEqual(failed.status_code, 400)
        self.assertNotIn("13800001234", failed.text)
        self.assertIn("[已隐藏]", failed.text)

        self.sms_error = None
        with self.assertLogs("httpx", level="INFO") as logs:
            sent = self.send_code("13800001234")
        self.assertEqual(sent.status_code, 200, sent.text)
        self.assertEqual(sent.json()["sent"], True)
        self.assertEqual(sent.json()["retry_after_seconds"], 60)
        self.assertNotIn("13800001234", "\n".join(logs.output))
        self.assertIn("/frontend/member/send-sms", "\n".join(logs.output))

        request = self.requests[-1]
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.url.path, "/frontend/member/send-sms")
        self.assertEqual(request.url.params["mobile"], "13800001234")
        self.assertEqual(json.loads(request.content), {})
        self.assertNotIn("member-token", request.headers)
        self.assertNotIn("cookie", request.headers)
        self.assertIn("MiniProgramEnv/Windows", request.headers["user-agent"])
        self.assertTrue(request.headers["referer"].endswith("/page-frame.html"))
        self.assertEqual(self.token, "")

        throttled = self.send_code("13800001234")
        self.assertEqual(throttled.status_code, 429)

    def test_sms_login_verifies_session_persists_safely_and_preserves_existing_on_failure(self):
        self.assertEqual(self.client.get("/api/v1/product-platform/xingdongli").status_code, 401)
        for bad in ({"mobile": "bad", "sms_code": "123456"}, {"mobile": "13800001234", "sms_code": "bad-code"}):
            invalid = self.client.post("/api/v1/product-platform/xingdongli/login", headers=self.headers, json=bad)
            self.assertEqual(invalid.status_code, 422)
            self.assertNotIn("bad-code", invalid.text)

        status = self.login().json()
        self.assertTrue(status["logged_in"])
        self.assertEqual(status["mobile"], "138****1234")
        self.assertEqual(status["scopes"], [{"id": "42", "name": "达人 A"}])
        self.assertNotIn(self.token, json.dumps(status))
        self.assertNotIn("13800001234", json.dumps(status))
        self.assertNotIn("123456", json.dumps(status))
        self.assertNotIn("weixinOpenid", status)
        self.assertEqual([request.url.path for request in self.requests],
                         ["/frontend/member/wechat-sms-login", "/frontend/member/get", "/frontend/contract/contractIp"])
        login_request = self.requests[0]
        self.assertEqual(login_request.method, "POST")
        self.assertEqual(json.loads(login_request.content), {"mobile": "13800001234", "smsCode": "123456"})
        self.assertNotIn("member-token", login_request.headers)
        self.assertNotIn("cookie", login_request.headers)
        for request in self.requests[1:]:
            self.assertEqual(request.headers["member-token"], self.token)
            self.assertIn("MiniProgramEnv/Windows", request.headers["user-agent"])
            self.assertTrue(request.headers["referer"].endswith("/page-frame.html"))
            self.assertNotIn("cookie", request.headers)
        config = self.app.state.store.get("config", xingdongli.CONFIG_ID)
        self.assertNotIn(self.token, json.dumps(config))
        self.assertNotIn("13800001234", json.dumps(config))
        self.assertNotIn("123456", json.dumps(config))

        wrong_code = self.login("13800001234", "000000")
        self.assertEqual(wrong_code.status_code, 400)
        self.assertNotIn("13800001234", wrong_code.text)
        self.assertNotIn("000000", wrong_code.text)
        self.assertEqual(self.token, "fixture-token")

        self.login_token = "invalid"
        self.assertEqual(self.login().status_code, 401)
        self.assertEqual(self.token, "fixture-token")

        self.login_token = ""
        self.assertEqual(self.login().status_code, 502)
        self.assertEqual(self.token, "fixture-token")
        self.assertEqual(self.client.get("/api/v1/product-platform/xingdongli", headers=self.headers).json(), status)

    def test_failed_system_store_does_not_mark_logged_in(self):
        with patch.object(xingdongli, "write_secret", side_effect=RuntimeError("secret-value")):
            result = self.login()
        self.assertEqual(result.status_code, 503)
        self.assertNotIn("secret-value", result.text)
        self.assertFalse(self.client.get("/api/v1/product-platform/xingdongli", headers=self.headers).json()["logged_in"])

    def test_room_search_and_listing_use_the_bound_authorized_ip(self):
        self.assertEqual(self.bind().status_code, 401)
        self.assertEqual(self.login().status_code, 200)
        self.assertEqual(self.bind("77").status_code, 409)
        room = self.bind()
        self.assertEqual(room.status_code, 201)
        monitor_id = room.json()["id"]
        response = self.search(monitor_id, " 测试 ", 20)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(self.requests[-1].content), {
            "ipId": 42, "start": 20, "length": 20, "searchProduct": "测试",
            "sortType": "time", "sortOrder": "desc", "onlyHasMaterial": False,
        })
        first, original_source, other_source = response.json()["products"]
        self.assertEqual(first["platform_product_id"], "9912345678901234567")
        self.assertEqual(first["cover"], "https://lf26-cm.ecombdstatic.com/product.jpg")
        self.assertEqual(first["listing_time"], "2026-11-23 16:30:22")
        self.assertEqual(first["promotion_url"], "https://example.com/product?id=9912345678901234567&source=fixture")
        self.assertEqual(response.json()["product"]["promotion_url"], first["promotion_url"])
        self.assertIsNone(original_source["promotion_url"])
        self.assertIsNone(other_source["promotion_url"])
        self.assertEqual(original_source["cover"], "https://lf3-cm.ecombdstatic.com/product.jpg")
        self.assertIsNone(original_source["listing_time"])
        self.assertIsNone(other_source["cover"])
        self.assertFalse(response.json()["can_add_to_showcase"])
        self.assertEqual(self.search(monitor_id, "").status_code, 200)
        self.assertEqual(json.loads(self.requests[-1].content)["searchProduct"], "")
        for sort_type in ("todaySales", "sales", "7Sales", "30Sales"):
            with self.subTest(sort_type=sort_type):
                self.assertEqual(self.search(monitor_id, "测试", 20, sort_type=sort_type).status_code, 200)
                query = json.loads(self.requests[-1].content)
                self.assertEqual((query["sortType"], query["sortOrder"], query["start"]), (sort_type, "desc", 20))
        self.assertEqual(self.search(monitor_id, "测试", 20, sort_type="7Sales", sort_order="asc").status_code, 200)
        self.assertEqual(json.loads(self.requests[-1].content)["sortOrder"], "asc")

    def test_cover_search_saves_the_first_results_image_for_cover_generation(self):
        self.login()
        monitor_id = self.bind().json()["id"]
        store = self.app.state.store
        asset = Asset(id="asset_fixture", path="source.mp4", name="source", sha256="digest",
                      duration_us=2_000_000, width=320, height=240, has_audio=True, source_monitor_id=monitor_id)
        store.put("asset", asset.model_dump())
        plan = Plan(product_id="product", canvas=Canvas(width=320, height=240),
                    clips=[Clip(source_asset_id=asset.id, source_start_us=0, source_end_us=1_000_000,
                                timeline_start_us=0, candidate_id="candidate")])
        store.put("plan", plan.model_dump())
        store.put("config", {"id": "cloud", "config": CloudConfig(
            image_base_url="https://images.example/v1", image_model="cover-model").model_dump()})
        payload = {"asset_id": asset.id, "keyword": "测试"}

        def cover_search(**changes):
            return self.client.post("/api/v1/product-platform/products/search", headers=self.headers,
                                    json={**payload, **changes})

        fetch_path = "app.ai.image_generation.fetch_xingdongli_product_image"
        with patch(fetch_path, return_value=(b"\xff\xd8\xfffixture", "image/jpeg")) as fetch:
            result = cover_search()
            self.assertEqual(result.status_code, 200, result.text)
            reference, = result.json()["reference_images"]
            fetch.assert_called_once_with("https://lf26-cm.ecombdstatic.com/product.jpg",
                                          allowed_hosts=xingdongli.PRODUCT_IMAGE_HOSTS)
            self.assertEqual(json.loads(self.requests[-1].content)["ipId"], 42)
            self.assertEqual(cover_search().json()["reference_images"], [reference])
            self.assertEqual(cover_search(keyword="无图").json()["reference_images"], [])
            self.assertEqual(cover_search(keyword="无结果").json()["reference_images"], [])
            self.assertEqual(fetch.call_count, 1)
            self.assertNotEqual(cover_search(refresh=True).json()["reference_images"], [reference])
            self.assertEqual(fetch.call_count, 2)

        with patch(fetch_path, side_effect=ValueError("星动力商品图片超过 20 MiB")) as fetch:
            unavailable = cover_search(refresh=True)
            self.assertEqual(unavailable.status_code, 200, unavailable.text)
            self.assertEqual(unavailable.json()["product"]["title"], "测试商品")
            self.assertEqual(unavailable.json()["reference_images"], [])
            self.assertEqual(unavailable.json()["reference_image_error"], "星动力商品图片超过 20 MiB")
            self.assertTrue(cover_search().json()["reference_images"])
            self.assertEqual(fetch.call_count, 1)

        self.assertEqual(self.client.get(reference["url"], headers=self.headers).content, b"\xff\xd8\xfffixture")
        with patch("app.api.read_secret", return_value="fixture-key"):
            queued = self.client.post(f"/api/v1/assets/{asset.id}/covers", headers=self.headers, json={
                "plan_id": plan.id, "revision": plan.revision, "reference_id": reference["id"], "prompt": "生成封面",
            })
        self.assertEqual(queued.status_code, 202, queued.text)
        self.assertEqual(Path(queued.json()["payload"]["reference_path"]).read_bytes(), b"\xff\xd8\xfffixture")

    def test_refresh_revalidates_scope_and_search_detects_expired_login(self):
        self.login()
        monitor_id = self.bind().json()["id"]
        self.scopes = []
        refresh = self.client.post("/api/v1/product-platform/xingdongli/refresh", headers=self.headers)
        self.assertEqual(refresh.json()["scopes"], [])
        self.assertEqual(self.search(monitor_id, "测试").status_code, 409)
        self.scopes = [{"id": 42, "nickname": "达人 A"}]
        self.client.post("/api/v1/product-platform/xingdongli/refresh", headers=self.headers)
        self.expired = True
        response = self.search(monitor_id, "测试")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["detail"]["code"], xingdongli.AUTH_REQUIRED)
        self.assertFalse(self.client.get("/api/v1/product-platform/xingdongli", headers=self.headers).json()["logged_in"])
        self.assertEqual(self.client.post("/api/v1/product-platform/xingdongli/logout", headers=self.headers).status_code, 200)
        self.assertFalse(self.token)
