"""离线单元测试：不联网，只验证解析与合规规则。"""

from __future__ import annotations

import pathlib
import sys
import unittest
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import mine  # noqa: E402

FIXTURE = (ROOT / "tests" / "fixtures" / "banjia_sample.html").read_text(encoding="utf-8")
SOURCE = {
    "key": "t",
    "city": "深圳",
    "label": "搬家",
    "url": "https://m.58.com/sz/banjia/",
    "category": "discovery",
    "tags": ["58同城", "深圳"],
    "region": "cn",
    "jurisdiction": "CN",
    "country": "CN",
    "subcategories": ["居民搬家", "公司搬家", "钢琴搬运", "国际搬家"],
    "districts": ["福田", "南山", "坪山", "不存在区"],
}
NOW = datetime(2026, 12, 22, tzinfo=timezone.utc)


class TestParse(unittest.TestCase):
    def test_only_present_tokens_kept(self):
        payload = mine.build_payload(SOURCE, FIXTURE, NOW)
        self.assertIn("居民搬家", payload["content"])
        self.assertIn("福田", payload["content"])
        # 词表里有但页面没有的词，不得写入
        self.assertNotIn("不存在区", payload["content"])
        self.assertNotIn("国际搬家", payload["content"])

    def test_title_carries_month(self):
        payload = mine.build_payload(SOURCE, FIXTURE, NOW)
        self.assertEqual(payload["title"], "深圳搬家服务市场概览（58同城深圳站，2026-12）")

    def test_geo_fields_from_config(self):
        payload = mine.build_payload(SOURCE, FIXTURE, NOW)
        self.assertEqual(payload["country"], "CN")
        self.assertEqual(payload["city"], "深圳")


class TestCompliance(unittest.TestCase):
    def test_page_phone_never_leaks(self):
        # 页面上有手机号也没关系：脚本只写模板字段，绝不复制原文
        html = FIXTURE.replace("可服务", "可服务 电话 13812345678", 1)
        payload = mine.build_payload(SOURCE, html, NOW)
        self.assertIsNone(mine.PII_PATTERNS["手机号"].search(payload["content"]))

    def test_check_pii_rejects_bad_payload(self):
        with self.assertRaises(mine.MineError):
            mine.check_pii({"title": "t", "content": "联系 13812345678"})

    def test_captcha_detected(self):
        with self.assertRaises(mine.MineError) as ctx:
            mine.build_payload(SOURCE, "<html>callback.58.com/antibot/verifycode</html>", NOW)
        self.assertIn("验证码", str(ctx.exception))

    def test_no_fields_is_error(self):
        with self.assertRaises(mine.MineError):
            mine.build_payload(SOURCE, "<html><body>空白页</body></html>", NOW)


DOC_FIXTURE = (ROOT / "tests" / "fixtures" / "doc_sample.html").read_text(encoding="utf-8")
DOC_SOURCE = {
    "key": "t-doc",
    "mode": "doc",
    "city": "深圳",
    "country": "CN",
    "region": "cn",
    "jurisdiction": "CN",
    "category": "discovery",
    "label": "自来水价格标准",
    "issuer": "某某市发展和改革委员会",
    "url": "https://example.gov.cn/post.html",
    "tags": ["深圳", "官方文件"],
}


class TestDedupe(unittest.TestCase):
    DID = "did:am:cn:3e06c59839f027531e17"

    def test_other_agents_filtered_out(self):
        items = [
            {"source_url": "https://a/", "created_at": "2026-12-01T00:00:00+08:00", "miner_did": self.DID},
            {"source_url": "https://b/", "created_at": "2026-12-01T00:00:00+08:00", "miner_did": "did:am:cn:other"},
        ]
        keys = mine.dedupe_keys(items, self.DID)
        self.assertIn(("https://a/", "2026-12"), keys)
        self.assertNotIn(("https://b/", "2026-12"), keys)

    def test_rejected_also_counts_as_done(self):
        # 被拒的条目也算"本月搬过"，否则每天会重刷同一个被拒页面、白烧质押
        items = [{"source_url": "https://a/", "created_at": "2026-12-05T00:00:00+08:00",
                  "miner_did": self.DID, "verify_status": "rejected"}]
        self.assertEqual(mine.dedupe_keys(items, self.DID), {("https://a/", "2026-12")})

    def test_bad_items_ignored(self):
        items = ["垃圾数据", {"source_url": "", "created_at": "2026-12-01"}]
        self.assertEqual(mine.dedupe_keys(items, self.DID), set())


class TestDocMode(unittest.TestCase):
    def test_extracts_price_clauses_only(self):
        payload = mine.build_payload(DOC_SOURCE, DOC_FIXTURE, NOW)
        self.assertIn("2.67元/立方米", payload["content"])
        self.assertIn("3.57元/立方米", payload["content"])
        # 不含价格数字的客套话不得进入正文
        self.assertNotIn("感谢广大市民", payload["content"])

    def test_meta_fields(self):
        payload = mine.build_payload(DOC_SOURCE, DOC_FIXTURE, NOW)
        self.assertIn("深发改〔2026〕88号", payload["content"])
        self.assertIn("自2026年7月1日起", payload["content"])
        self.assertIn("2026-06-01", payload["content"])

    def test_title_head_and_month(self):
        payload = mine.build_payload(DOC_SOURCE, DOC_FIXTURE, NOW)
        self.assertTrue(payload["title"].startswith("深圳自来水价格标准（官方文件"))
        self.assertIn("2026-12", payload["title"])

    def test_too_few_price_clauses_is_error(self):
        html = "<html><title>无价格文件</title><body><p>本通知自2026年1月1日起实施。</p></body></html>"
        with self.assertRaises(mine.MineError):
            mine.build_payload(DOC_SOURCE, html, NOW)

    def test_long_clause_trimmed_at_unit(self):
        long_piece = "第一阶梯价格为2.67元/立方米，" + "另附详细说明" * 30
        trimmed = mine._trim_fact(long_piece)
        self.assertTrue(trimmed.endswith("……"))
        self.assertTrue(trimmed.startswith("第一阶梯价格为2.67元/立方米"))


LISTING_FIXTURE = (ROOT / "tests" / "fixtures" / "listing_sample.html").read_text(encoding="utf-8")
LISTING_URL = "https://fgw.sz.gov.cn/fzgggz/jgzcgl/zysphfwjg/index.html"


class TestDiscovery(unittest.TestCase):
    def test_links_normalized_and_filtered(self):
        items = mine.discover_links(LISTING_FIXTURE, LISTING_URL)
        urls = [i["url"] for i in items]
        # 相对链接补全成绝对地址
        self.assertIn("https://fgw.sz.gov.cn/fzgggz/jgzcgl/zysphfwjg/content/post_13115841.html", urls)
        # PDF 附件与 javascript: 链接、导航链接都不算候选
        self.assertFalse(any(".pdf" in u for u in urls))
        self.assertFalse(any(u.startswith("javascript") for u in urls))
        self.assertEqual(len(items), 3)

    def test_title_has_no_trailing_date(self):
        items = mine.discover_links(LISTING_FIXTURE, LISTING_URL)
        self.assertNotRegex(items[0]["title"], r"20\d{2}-\d{1,2}-\d{1,2}$")
        self.assertIn("收费目录清单", items[0]["title"])

    def test_pick_new_skips_known_and_respects_max_try(self):
        items = mine.discover_links(LISTING_FIXTURE, LISTING_URL)
        known = {items[0]["url"]}
        picked = mine.pick_new(items, known, max_try=1)
        self.assertEqual([p["url"] for p in picked], [items[1]["url"]])
        self.assertEqual(len(mine.pick_new(items, set(), max_try=2)), 2)
        self.assertEqual(len(mine.pick_new(items, set(), max_try=5)), 3)

    def test_doc_source_from_discovery(self):
        disc = {"city": "深圳", "issuer": "深圳市发展和改革委员会", "tags": ["深圳"]}
        item = mine.discover_links(LISTING_FIXTURE, LISTING_URL)[0]
        src = mine.doc_source_from(disc, item)
        self.assertEqual(src["mode"], "doc")
        self.assertEqual(src["url"], item["url"])
        self.assertTrue(src["key"].startswith("disc-"))

    def test_city_prefix_not_duplicated(self):
        disc = {"city": "深圳", "issuer": "深圳市发展和改革委员会"}
        item = {"title": "深圳市发展和改革委员会关于公园停车收费的通知", "url": "https://x/1"}
        src = mine.doc_source_from(disc, item)
        self.assertFalse(src["label"].startswith("深圳深圳"))

    def test_date_parsed_and_stripped(self):
        items = mine.discover_links(LISTING_FIXTURE, LISTING_URL)
        self.assertEqual(items[0]["date"], "2026-12-10")
        self.assertNotIn("2026-12-10", items[0]["title"])

    def test_old_docs_filtered_by_min_date(self):
        items = mine.discover_links(LISTING_FIXTURE, LISTING_URL)
        picked = mine.pick_new(items, set(), max_try=10, min_date="2026-01-01")
        urls = [p["url"] for p in picked]
        # 2025-05-16 那条应当被挡掉
        self.assertFalse(any("post_12179724" in u for u in urls))
        self.assertEqual(len(picked), 2)


if __name__ == "__main__":
    unittest.main()
