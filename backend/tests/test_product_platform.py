import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from app.api import create_app
from app.core.config import Settings
from app.core.storage import Store
from app.product_platform.client import BASE_URL, ProductPlatformClient, ProductPlatformError, sign_params
from app.product_platform.service import ProductPlatformService, TOKEN_KEY


class ClientTests(unittest.TestCase):
    def client(self, handler, token="fixture-token"):
        transport = httpx.Client(base_url=BASE_URL, transport=httpx.MockTransport(handler))
        self.addCleanup(transport.close)
        return ProductPlatformClient(token, transport)

    def test_signing_preserves_empty_zero_and_unicode(self):
        # Independent fixed input, containing no user data or captured credential.
        values = {"keyword": "测试", "timestamp": 1234, "start": 0,
                  "hasLive": "", "brand_name": "", "sign_type": "md5"}
        self.assertEqual(sign_params(values), "EC3CECF9038B923C380FF4962EC965CC")
        self.assertNotEqual(sign_params(values), sign_params({k: v for k, v in values.items() if v != ""}))

    def test_signed_post_sends_both_tokens_and_validates_results(self):
        def handle(request):
            self.assertEqual(request.url.params["access-token"], "fixture-token")
            self.assertEqual(request.headers["member-token"], "fixture-token")
            values = json.loads(request.content)
            signature = values.pop("sign")
            self.assertEqual(values["keyword"], "测试商品")
            self.assertEqual(values["mainIpId"], "scope-a")
            self.assertEqual(values["brand_name"], "")
            self.assertEqual(signature, sign_params(values))
            return httpx.Response(200, json={"success": True, "data": {"data": [{"id": "first"}]}})
        self.assertEqual(self.client(handle).search("测试商品", "scope-a"), [{"id": "first"}])

    def test_product_images_reads_encoded_images_from_product_detail(self):
        source = "https://p3-aio.ecombdimg.com/item-a.jpg?signature=fixture"
        def handle(request):
            self.assertEqual(request.url.path, "/prod/qiongqi/xd/frontend/product/detail/v2")
            self.assertEqual(request.url.params["xdBizId"], "biz-a")
            self.assertEqual(request.url.params["access-token"], "fixture-token")
            return httpx.Response(200, json={"success": True, "data": {
                "images": json.dumps({"img": [source, "https://p9-aio.ecombdimg.com/item-b.jpg"]}),
            }})
        self.assertEqual(self.client(handle).product_images("biz-a"), [
            source, "https://p9-aio.ecombdimg.com/item-b.jpg",
        ])

    def test_add_to_showcase_accepts_success_with_empty_results(self):
        def handle(request):
            self.assertEqual(request.url.path, "/prod/qiongqi/xd/frontend/product/talentStoreProductAdd")
            self.assertEqual(request.url.params["access-token"], "fixture-token")
            values = json.loads(request.content)
            signature = values.pop("sign")
            self.assertEqual(values["ipId"], "scope-a")
            self.assertEqual(values["platformProductIdList"], ["product-a"])
            self.assertEqual(values["memberTalentIdList"], [123])
            self.assertEqual(signature, sign_params(values))
            return httpx.Response(200, json={"success": True, "data": {"results": []}})
        self.assertIsNone(self.client(handle).add_to_showcase("scope-a", "product-a", "123"))

    def test_add_to_showcase_rejects_malformed_success_response(self):
        client = self.client(lambda request: httpx.Response(200, json={"success": True, "data": {"results": None}}))
        with self.assertRaises(ProductPlatformError) as error:
            client.add_to_showcase("scope-a", "product-a", "123")
        self.assertEqual(error.exception.status, 502)

    def test_login_uses_platform_get_contract(self):
        def handle(request):
            self.assertEqual(request.url.path, "/prod/qiongqi/openapi/member/mobile/login")
            self.assertEqual(request.url.params["smsCode"], "123456")
            return httpx.Response(200, json={"success": True, "data": "new-fixture-token"})
        self.assertEqual(self.client(handle, "").login("13800000000", "123456"), "new-fixture-token")

    def test_httpx_diagnostic_log_omits_login_query_and_credentials(self):
        client = self.client(lambda request: httpx.Response(200, json={"success": True, "data": "new-token"}))
        with self.assertLogs("httpx", level="INFO") as logs:
            client.login("13800000000", "123456")
        output = "\n".join(logs.output)
        for value in ("13800000000", "123456", "fixture-token", "sign="):
            self.assertNotIn(value, output)
        self.assertIn("mobile/login", output)

    def test_http_and_business_401_require_login_but_permission_errors_do_not(self):
        for response in (
            httpx.Response(401),
            httpx.Response(200, json={"success": False, "code": "401", "message": "系统未登录"}),
        ):
            with self.assertRaises(ProductPlatformError) as error:
                self.client(lambda request: response).search("测试", "scope-a")
            self.assertEqual(error.exception.code, "PRODUCT_PLATFORM_AUTH_REQUIRED")
        with self.assertRaises(ProductPlatformError) as error:
            self.client(lambda request: httpx.Response(200, json={
                "success": False, "code": 403, "message": "当前登录账号没有访问权限",
            })).search("测试", "scope-a")
        self.assertNotEqual(error.exception.code, "PRODUCT_PLATFORM_AUTH_REQUIRED")

    def test_malformed_and_transport_failures_do_not_masquerade_as_empty_results(self):
        for payload in (
            {"success": True, "data": {}},
            {"success": True, "data": {"data": ["bad"]}},
            {"success": True, "data": {"total": "1", "data": None}},
            {"success": True, "data": {"total": "0"}},
            {"success": True, "data": {"data": None}},
            {"success": True, "data": {"total": "0", "data": ""}},
        ):
            with self.assertRaises(ProductPlatformError) as error:
                self.client(lambda request: httpx.Response(200, json=payload)).search("测试", "scope-a")
            self.assertEqual(error.exception.status, 502)
        def disconnected(request):
            raise httpx.ConnectError("request-url-with-sensitive-fields", request=request)
        with self.assertRaises(ProductPlatformError) as error:
            self.client(disconnected).search("测试", "scope-a")
        self.assertNotIn("sensitive", str(error.exception))
        self.assertIsNone(error.exception.__cause__)

    def test_zero_total_with_null_rows_is_an_empty_search_result(self):
        for total in ("0", 0):
            with self.subTest(total=total):
                payload = {"success": True, "code": None, "data": {
                    "start": 0, "length": 20, "total": total, "totalPage": 0, "data": None, "cursor": None,
                }}
                client = self.client(lambda request: httpx.Response(200, json=payload))
                self.assertEqual(client.search("独束大码女装【雪境牧歌】复古双面穿羽绒服保暖外套25DS84191", "scope-a"), [])

    def test_upstream_error_redacts_submitted_fields(self):
        client = self.client(lambda request: httpx.Response(200, json={
            "success": False, "message": "失败 13800000000 123456 fixture-token",
        }))
        with self.assertRaises(ProductPlatformError) as error:
            client.login("13800000000", "123456")
        for value in ("13800000000", "123456", "fixture-token"):
            self.assertNotIn(value, str(error.exception))

    def test_product_promotion_url_resolves_detail_url_and_prefers_exact_redu_product(self):
        requests = []
        detail_url = (
            "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html"
            "?id=3858270307383116234&ins_activity_param=xvlCj90qHkU"
            "&origin_type=pc_buyin_group&pick_source=v.MgRpWc"
        )

        def handle(request):
            requests.append(request)
            self.assertEqual(request.url.params["access-token"], "fixture-token")
            self.assertEqual(request.headers["member-token"], "fixture-token")
            payload = json.loads(request.content)
            if request.url.path == "/prod/live/live/product/queryByParam":
                self.assertEqual(payload, {"productId": "3858270307383116234", "start": 0, "length": 5})
                return httpx.Response(200, json={"success": True, "data": {"total": 2, "data": [
                    {"id": 1001, "productId": "3858270307383116234", "reduProductId": "9999999999999999999"},
                    {"id": 5254928, "productId": "3858270307383116234", "reduProductId": "3858270307383116234"},
                ]}})
            if request.url.path == "/prod/live/live/segment/getProduct":
                self.assertEqual(payload, {"liveProductId": 5254928, "ipId": "1215"})
                return httpx.Response(200, json={"success": True, "data": {
                    "id": "3226195",
                    "platformProductId": "3858270307383116234",
                    "detailUrl": f"  {detail_url}  ",
                }})
            raise AssertionError(request.url.path)

        with self.assertLogs("httpx", level="INFO") as logs:
            resolved = self.client(handle).product_promotion_url("3858270307383116234", "1215", expected_xd_id="3226195")
        self.assertEqual(resolved, detail_url)
        self.assertEqual([r.url.path for r in requests], [
            "/prod/live/live/product/queryByParam",
            "/prod/live/live/segment/getProduct",
        ])
        self.assertNotIn("fixture-token", "\n".join(logs.output))

    def test_product_promotion_url_returns_none_for_missing_mismatched_or_unsafe_results(self):
        # Empty live product list should not call getProduct (avoiding silent default fallback).
        called = []

        def empty_live(request):
            called.append(request.url.path)
            return httpx.Response(200, json={"success": True, "data": {"total": 0, "data": []}})

        self.assertIsNone(self.client(empty_live).product_promotion_url("3858270307383116234", "1215"))
        self.assertEqual(called, ["/prod/live/live/product/queryByParam"])

        # Mismatched product returned by getProduct must be rejected.
        def mismatched(request):
            if request.url.path.endswith("/queryByParam"):
                return httpx.Response(200, json={"success": True, "data": {"data": [
                    {"id": 4950535, "productId": "3854809012482736376", "reduProductId": "3858270307383116234"},
                ]}})
            return httpx.Response(200, json={"success": True, "data": {
                "id": "3226195",
                "platformProductId": "3858270307383116234",
                "detailUrl": "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=3858270307383116234",
            }})

        self.assertIsNone(
            self.client(mismatched).product_promotion_url("3854809012482736376", "1215", expected_xd_id="3226192")
        )

        # Non-HTTPS or blank detailUrl must be rejected.
        def unsafe_url(request):
            if request.url.path.endswith("/queryByParam"):
                return httpx.Response(200, json={"success": True, "data": {"data": [
                    {"id": 5254928, "productId": "3858270307383116234", "reduProductId": "3858270307383116234"},
                ]}})
            return httpx.Response(200, json={"success": True, "data": {
                "id": "3226195",
                "platformProductId": "3858270307383116234",
                "detailUrl": "javascript:alert(1)",
            }})

        self.assertIsNone(self.client(unsafe_url).product_promotion_url("3858270307383116234", "1215"))


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.secrets = {}
        def write_secret(name, value):
            if value:
                self.secrets[name] = value
            else:
                self.secrets.pop(name, None)
        for name, replacement in (("read_secret", self.secrets.get), ("write_secret", write_secret)):
            p = patch(f"app.product_platform.service.{name}", side_effect=replacement)
            p.start(); self.addCleanup(p.stop)
        self.app = create_app(Settings(Path(self.temp.name)), token="local-session")
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.headers = {"X-Session-Token": "local-session"}
        self.remote = patch("app.product_platform.service.ProductPlatformClient").start()
        self.addCleanup(patch.stopall)
        self.remote.return_value.login.return_value = "new-fixture-token"
        self.remote.return_value.member_info.return_value = {
            "id": 123, "name": "测试账号", "mobile": "13800000000", "password": "must-never-persist",
        }
        self.remote.return_value.member_ips.return_value = [
            {"cooperationIpId": 11, "cooperationIpName": "店铺 A", "memberTalentId": 111, "contactTel": "13800000000"},
            {"cooperationIpId": 22, "cooperationIpName": "店铺 B", "memberTalentId": 222},
        ]

    def post(self, path, payload=None):
        return self.client.post("/api/v1/product-platform/" + path, headers=self.headers, json=payload)

    def login(self):
        result = self.post("login", {"mobile": "13800000000", "sms_code": "123456"})
        self.assertEqual(result.status_code, 200)
        return result.json()

    def test_authenticated_local_boundary_and_validation(self):
        self.assertEqual(self.client.get("/api/v1/product-platform/status").status_code, 401)
        for values in ({"mobile": "bad", "sms_code": "secret-input"}, {"mobile": "13800000000", "sms_code": "bad"}):
            result = self.post("login", values)
            self.assertEqual(result.status_code, 422)
            self.assertNotIn(values["sms_code"], result.text)
        self.assertEqual(self.post("products/search", {"keyword": "  "}).status_code, 422)
        self.assertFalse(self.remote.return_value.login.called)

    def test_login_persists_only_safe_account_data_and_restart_restores_status(self):
        data = self.login()
        self.assertTrue(data["logged_in"])
        self.assertEqual(data["mobile"], "138****0000")
        self.assertEqual(self.secrets[TOKEN_KEY], "new-fixture-token")
        self.assertEqual(data["main_ip_id"], "11")
        new_service = ProductPlatformService(Store(self.app.state.settings.database))
        self.assertEqual(new_service.status(), data)
        result = self.client.get("/api/v1/product-platform/status", headers=self.headers)
        self.assertEqual(result.headers["cache-control"], "no-store")
        persisted = json.dumps(self.app.state.store.list("config"))
        for secret in ("13800000000", "123456", "new-fixture-token", "must-never-persist"):
            self.assertNotIn(secret, persisted)
            self.assertNotIn(secret, result.text)

    def test_search_uses_selected_scope_returns_first_and_preserves_empty_result(self):
        self.login()
        self.assertEqual(self.post("scope", {"main_ip_id": "unknown"}).status_code, 422)
        self.assertEqual(self.post("scope", {"main_ip_id": "22"}).status_code, 200)
        self.remote.return_value.search.return_value = [
            {"id": "first", "title": "测试商品", "price": 0, "productStock": "0",
             "createTime": "2026-11-16 15:27:24", "lastExplainTime": "2026-11-15 16:45:44",
             "promotionStartTime": "2026-11-16 00:00:00", "promotionEndTime": "2029-11-16 00:00:00",
             "unshown": "discard"},
            {"id": "second"},
        ]
        result = self.post("products/search", {"keyword": " 测试商品 "}).json()
        self.remote.return_value.search.assert_called_once_with("测试商品", "22")
        self.assertEqual(result["product"]["id"], "first")
        self.assertEqual(result["product"]["price"], 0)
        self.assertEqual(result["product"]["listing_time"], "2026-11-16 15:27:24")
        self.assertNotIn("lastExplainTime", result["product"])
        self.assertNotIn("promotion_start", result["product"])
        self.assertNotIn("promotion_end", result["product"])
        self.assertNotIn("unshown", result["product"])
        self.assertEqual(result["scope_name"], "店铺 B")
        self.assertIsNone(result["product"]["promotion_url"])
        self.remote.return_value.product_promotion_url.assert_not_called()
        self.remote.return_value.search.return_value = []
        self.assertIsNone(self.post("products/search", {"keyword": "无结果"}).json()["product"])

    def test_search_attaches_promotion_url_and_degrades_gracefully_when_unavailable(self):
        self.login()
        promo_url = (
            "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html"
            "?id=3858270307383116234&ins_activity_param=xvlCj90qHkU"
        )
        self.remote.return_value.search.return_value = [
            {"id": "3226195", "platformProductId": "3858270307383116234", "title": "测试羽绒服", "hasLive": True},
        ]
        self.remote.return_value.product_promotion_url.return_value = promo_url
        found = self.post("products/search", {"keyword": "测试羽绒服"}).json()
        self.assertEqual(found["product"]["promotion_url"], promo_url)
        self.remote.return_value.product_promotion_url.assert_called_once_with(
            "3858270307383116234", "11", expected_xd_id="3226195",
        )

        # Products without live records skip the live promotion lookup and return null.
        self.remote.return_value.product_promotion_url.reset_mock()
        self.remote.return_value.search.return_value = [
            {"id": "2532408", "platformProductId": "3842628064458703119", "title": "无直播商品", "hasLive": False},
        ]
        no_live = self.post("products/search", {"keyword": "无直播商品"}).json()
        self.assertIsNone(no_live["product"]["promotion_url"])
        self.remote.return_value.product_promotion_url.assert_not_called()

        # Failures in the secondary live promotion endpoint do not fail the product search.
        self.remote.return_value.search.return_value = [
            {"id": "3226195", "platformProductId": "3858270307383116234", "title": "测试羽绒服", "hasLive": True},
        ]
        self.remote.return_value.product_promotion_url.side_effect = ProductPlatformError("live failed", status=502)
        degraded = self.post("products/search", {"keyword": "测试羽绒服"})
        self.assertEqual(degraded.status_code, 200, degraded.text)
        self.assertEqual(degraded.json()["product"]["title"], "测试羽绒服")
        self.assertIsNone(degraded.json()["product"]["promotion_url"])

        # Batch availability search_items(include_promotion_url=False) skips promotion lookup.
        self.remote.return_value.product_promotion_url.reset_mock()
        self.remote.return_value.product_promotion_url.side_effect = None
        items, _, _ = self.app.state.product_platform.search_items("测试羽绒服")
        self.assertIsNone(items[0]["promotion_url"])
        self.remote.return_value.product_promotion_url.assert_not_called()

    def test_missing_and_expired_login_have_same_code_and_remove_session(self):
        result = self.post("products/search", {"keyword": "测试"})
        self.assertEqual(result.status_code, 401)
        self.assertEqual(result.json()["detail"]["code"], "PRODUCT_PLATFORM_AUTH_REQUIRED")
        self.login()
        self.remote.return_value.search.side_effect = ProductPlatformError("expired", code="PRODUCT_PLATFORM_AUTH_REQUIRED", status=401)
        self.assertEqual(self.post("products/search", {"keyword": "测试"}).status_code, 401)
        self.assertNotIn(TOKEN_KEY, self.secrets)
        self.assertFalse(self.app.state.product_platform.status()["logged_in"])

    def test_product_images_uses_detail_id_from_search_result(self):
        self.login()
        self.app.state.store.put("asset", {
            "id": "asset_covertest", "path": "source.mp4", "name": "source.mp4",
            "sha256": "a" * 64, "duration_us": 1_000_000, "width": 1080,
            "height": 1920, "has_audio": True,
        })
        self.remote.return_value.product_images.return_value = [
            "https://p3-aio.ecombdimg.com/reference.jpg",
        ]
        with patch("app.ai.image_generation.fetch_product_image",
                   return_value=(b"fake-image", "image/jpeg")):
            result = self.client.post(
                "/api/v1/product-platform/products/images",
                headers=self.headers,
                json={"asset_id": "asset_covertest", "product_id": "2280988"},
            )
        self.assertEqual(result.status_code, 200, result.text)
        self.remote.return_value.product_images.assert_called_once_with("2280988")
        self.assertEqual(len(result.json()["images"]), 1)
        self.assertNotIn("platform_product_id", result.request.content.decode())

    def test_product_images_reuses_project_cache_until_explicit_refresh(self):
        self.login()
        self.app.state.store.put("asset", {
            "id": "asset_covertest", "path": "source.mp4", "name": "source.mp4",
            "sha256": "a" * 64, "duration_us": 1_000_000, "width": 1080,
            "height": 1920, "has_audio": True,
        })
        self.remote.return_value.product_images.return_value = [
            "https://p3-aio.ecombdimg.com/reference.jpg",
        ]
        with patch("app.ai.image_generation.fetch_product_image",
                   return_value=(b"fake-image", "image/jpeg")) as fetch:
            payload = {"asset_id": "asset_covertest", "product_id": "2280988"}
            first = self.post("products/images", payload)
            cached = self.post("products/images", payload)
            refreshed = self.post("products/images", {**payload, "refresh": True})
        self.assertEqual(first.status_code, 200, first.text)
        self.assertFalse(first.json()["cached"])
        self.assertTrue(cached.json()["cached"])
        self.assertEqual(cached.json()["images"], first.json()["images"])
        self.assertFalse(refreshed.json()["cached"])
        self.assertNotEqual(refreshed.json()["images"], first.json()["images"])
        self.assertEqual(self.remote.return_value.product_images.call_count, 2)
        self.assertEqual(fetch.call_count, 2)

    def test_add_to_showcase_uses_selected_scope_and_private_member_relation(self):
        self.login()
        self.assertEqual(self.post("scope", {"main_ip_id": "22"}).status_code, 200)
        result = self.post("products/add-to-showcase", {"platform_product_id": "product-a"})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json(), {"added": True})
        self.remote.return_value.member_ips.assert_called()
        self.remote.return_value.add_to_showcase.assert_called_once_with("22", "product-a", "222")
        self.assertNotIn("member_talent_id", result.text)
        self.assertEqual(self.post("products/add-to-showcase", {"platform_product_id": " "}).status_code, 422)

    def test_add_to_showcase_auth_failure_clears_local_login(self):
        self.login()
        self.remote.return_value.add_to_showcase.side_effect = ProductPlatformError(
            "expired", code="PRODUCT_PLATFORM_AUTH_REQUIRED", status=401,
        )
        result = self.post("products/add-to-showcase", {"platform_product_id": "product-a"})
        self.assertEqual(result.status_code, 401)
        self.assertEqual(result.json()["detail"]["code"], "PRODUCT_PLATFORM_AUTH_REQUIRED")
        self.assertFalse(self.app.state.product_platform.status()["logged_in"])
        self.assertNotIn(TOKEN_KEY, self.secrets)

    def test_platform_null_rows_reach_api_as_no_product_and_keep_login(self):
        self.login()
        transport = httpx.Client(base_url=BASE_URL, transport=httpx.MockTransport(lambda request:
            httpx.Response(200, json={"success": True, "data": {
                "start": 0, "length": 20, "total": "0", "totalPage": 0, "data": None, "cursor": None,
            }})))
        self.addCleanup(transport.close)
        remote = ProductPlatformClient("new-fixture-token", transport)
        with patch("app.product_platform.service.ProductPlatformClient", return_value=remote):
            result = self.post("products/search", {"keyword": "独束大码女装【雪境牧歌】复古双面穿羽绒服保暖外套25DS84191"})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertIsNone(result.json()["product"])
        self.assertTrue(self.app.state.product_platform.status()["logged_in"])

    def test_permission_and_network_errors_keep_login_and_allow_retry(self):
        self.login()
        for code, status in ((403, 400), (None, 503)):
            self.remote.return_value.search.side_effect = ProductPlatformError("temporary", code=code, status=status)
            self.assertEqual(self.post("products/search", {"keyword": "测试"}).status_code, status)
            self.assertTrue(self.app.state.product_platform.status()["logged_in"])

    def test_sms_cooldown_only_after_success_and_no_credential_write(self):
        self.remote.return_value.send_code.side_effect = ProductPlatformError("发送失败", status=400)
        self.assertEqual(self.post("send-code", {"mobile": "13800000000"}).status_code, 400)
        self.remote.return_value.send_code.side_effect = None
        self.assertEqual(self.post("send-code", {"mobile": "13800000000"}).status_code, 200)
        self.assertEqual(self.post("send-code", {"mobile": "13800000000"}).status_code, 429)
        self.assertEqual(self.secrets, {})

    def test_empty_scopes_and_logout(self):
        self.remote.return_value.member_ips.return_value = []
        self.assertTrue(self.login()["logged_in"])
        self.assertEqual(self.post("products/search", {"keyword": "测试"}).status_code, 409)
        self.assertFalse(self.post("logout").json()["logged_in"])
        self.assertEqual(self.secrets, {})

    def test_failed_system_store_does_not_mark_logged_in(self):
        with patch("app.product_platform.service.write_secret", side_effect=RuntimeError("secret-value")):
            result = self.post("login", {"mobile": "13800000000", "sms_code": "123456"})
        self.assertEqual(result.status_code, 503)
        self.assertNotIn("secret-value", result.text)
        self.assertFalse(self.app.state.product_platform.status()["logged_in"])
