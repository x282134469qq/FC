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


if __name__ == "__main__":
    unittest.main()
