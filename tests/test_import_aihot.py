from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "scripts" / "import_aihot.py"
SPEC = importlib.util.spec_from_file_location("import_aihot", MODULE_PATH)
assert SPEC and SPEC.loader
ia = importlib.util.module_from_spec(SPEC)
sys.modules["import_aihot"] = ia
SPEC.loader.exec_module(ia)


def report_item(item_id: str, title: str, **extra):
    item = {
        "id": item_id,
        "title": title,
        "summary": f"{title} 的摘要",
        "source": {"id": "rss-x", "name": "Example Source"},
        "links": {
            "aihot": f"https://aihot.news/items/{item_id}",
            "original": f"https://example.com/{item_id}",
        },
        "attribution": {"name": "AIHOT", "url": f"https://aihot.news/items/{item_id}"},
    }
    item.update(extra)
    return item


def live_item(item_id: str, title: str, **extra):
    item = {
        "id": item_id,
        "title": title,
        "originalTitle": f"Original {item_id}",
        "summary": f"{title} 的 live 摘要",
        "source": {"name": "Example Source"},
        "links": {
            "aihot": f"https://aihot.news/items/{item_id}",
            "original": f"https://example.com/{item_id}",
        },
        "publishedAt": "2026-12-22T10:00:00.000Z",
        "discoveredAt": "2026-12-22T11:00:00.000Z",
        "category": "ai-models",
        "score": 80,
        "selected": True,
        "reason": "值得看的理由",
    }
    item.update(extra)
    return item


def make_report():
    return {
        "date": "2026-12-23",
        "generatedAt": "2026-12-23T00:00:00.445Z",
        "windowStart": "2026-12-22T00:00:00.000Z",
        "windowEnd": "2026-12-23T00:00:00.000Z",
        "links": {"aihot": "https://aihot.news/daily/2026-12-23"},
        "attribution": {"name": "AIHOT", "url": "https://aihot.news/daily/2026-12-23"},
        "lead": {"title": "头条", "leadParagraph": "头条段落"},
        "sections": [
            {
                "label": "模型发布/更新",
                "items": [report_item("a1", "主报一"), report_item("a2", "主报二")],
            },
            {"label": "技巧与观点", "items": [report_item("a3", "主报三")]},
        ],
        "flashes": [
            {
                "id": "f1",
                "title": "快讯一",
                "source": {"id": "x-y", "name": "X：Someone"},
                "links": {
                    "aihot": "https://aihot.news/items/f1",
                    "original": "https://example.com/f1",
                },
                "publishedAt": "2026-12-22T09:00:00.000Z",
                "attribution": {"name": "AIHOT", "url": "https://aihot.news/items/f1"},
            }
        ],
        "highlights": [],
    }


def make_live():
    return {
        "a1": live_item("a1", "主报一"),
        "a2": live_item("a2", "主报二", category="ai-models"),
        "a3": live_item("a3", "主报三", category="opinion"),
        "f1": live_item("f1", "快讯一", category="ai-products", selected=False),
    }


class BuildPayloadTests(unittest.TestCase):
    def test_flatten_order_rank_and_kinds(self):
        payload = ia.build_payload(make_report(), make_live())
        self.assertEqual([i["upstream_id"] for i in payload["items"]],
                         ["a1", "a2", "a3", "f1"])
        self.assertEqual([i["rank"] for i in payload["items"]], [1, 2, 3, 4])
        self.assertEqual([i["edition_kind"] for i in payload["items"]],
                         ["main", "main", "main", "flash"])
        self.assertEqual([i["selected"] for i in payload["items"]],
                         [True, True, True, False])
        self.assertEqual(payload["date"], "2026-12-23")
        self.assertEqual(payload["generated_at"], "2026-12-23T00:00:00.445Z")
        self.assertEqual(payload["title"], "2026-12-23 AI 每日简报")
        self.assertEqual(payload["upstream"]["report_url"],
                         "https://aihot.news/daily/2026-12-23")
        self.assertEqual(payload["import_warnings"], [])

    def test_category_mapping_and_tags(self):
        payload = ia.build_payload(make_report(), make_live())
        by_id = {i["upstream_id"]: i for i in payload["items"]}
        self.assertEqual(by_id["a1"]["category"], "model_release")
        self.assertEqual(by_id["a1"]["category_label"], "模型发布/更新")
        self.assertEqual(by_id["a1"]["tags"], ["模型发布/更新"])
        self.assertEqual(by_id["a3"]["category"], "tips")
        # Flash label/category come from the live item's category code.
        self.assertEqual(by_id["f1"]["category"], "product_update")
        self.assertEqual(by_id["f1"]["category_label"], "产品发布/更新")
        self.assertEqual(by_id["f1"]["tags"], ["快讯", "产品发布/更新"])
        self.assertEqual(by_id["f1"]["upstream_section"], "快讯")

    def test_enrichment_and_summary_origin(self):
        payload = ia.build_payload(make_report(), make_live())
        by_id = {i["upstream_id"]: i for i in payload["items"]}
        self.assertEqual(by_id["a1"]["title"], "Original a1")
        self.assertEqual(by_id["a1"]["why_it_matters_cn"], "值得看的理由")
        self.assertEqual(by_id["a1"]["published_at"], "2026-12-22T10:00:00.000Z")
        # Main summary comes from the report; flash summary from the live item.
        self.assertEqual(by_id["a1"]["summary_cn"], "主报一 的摘要")
        self.assertEqual(by_id["a1"]["summary_origin"], "report")
        self.assertEqual(by_id["f1"]["summary_cn"], "快讯一 的 live 摘要")
        self.assertEqual(by_id["f1"]["summary_origin"], "live_item")

    def test_duplicate_upstream_id_skipped(self):
        report = make_report()
        report["flashes"].append(dict(report["sections"][0]["items"][0]))
        payload = ia.build_payload(report, make_live())
        self.assertEqual(len(payload["items"]), 4)
        self.assertEqual(payload["skipped_duplicates"], ["主报一"])

    def test_missing_reason_warns_but_keeps_item(self):
        live = make_live()
        live["a2"]["reason"] = None
        payload = ia.build_payload(make_report(), live)
        self.assertEqual(len(payload["items"]), 4)
        self.assertIn("推荐理由缺失：主报二", payload["import_warnings"])
        by_id = {i["upstream_id"]: i for i in payload["items"]}
        self.assertEqual(by_id["a2"]["why_it_matters_cn"], "")

    def test_live_item_without_summary_or_published_at_is_skipped(self):
        live = make_live()
        live["f1"]["summary"] = None
        live["a2"]["publishedAt"] = None
        payload = ia.build_payload(make_report(), live)
        self.assertEqual([i["upstream_id"] for i in payload["items"]], ["a1", "a3"])
        reasons = {s["title"]: s["reason"] for s in payload["skipped_incomplete_items"]}
        self.assertEqual(reasons["快讯一"], "missing_summary")
        self.assertEqual(reasons["主报二"], "missing_published_at")
        self.assertIn("已跳过缺少摘要的条目：快讯一", payload["import_warnings"])
        self.assertIn("已跳过缺少发布时间的条目：主报二", payload["import_warnings"])

    def test_missing_live_record_keeps_item_with_warning(self):
        # Older than the 7-day items window (backfill): keep, don't drop all.
        payload = ia.build_payload(make_report(), {})
        self.assertEqual(len(payload["items"]), 4)
        self.assertEqual(len(payload["import_warnings"]), 4)
        self.assertTrue(all(w.startswith("富化信息缺失") for w in payload["import_warnings"]))
        flash = payload["items"][-1]
        self.assertEqual(flash["published_at"], "2026-12-22T09:00:00.000Z")
        self.assertEqual(flash["category"], "flash")

    def test_unknown_section_label_falls_back(self):
        report = make_report()
        report["sections"][0]["label"] = "新栏目"
        payload = ia.build_payload(report, make_live())
        self.assertEqual(payload["items"][0]["category"], "other")
        self.assertEqual(payload["items"][0]["category_label"], "新栏目")


class ManifestTests(unittest.TestCase):
    def payload(self, date="2026-12-23", count=2, generated="2026-12-23T00:00:00.445Z"):
        return {
            "date": date,
            "title": f"{date} AI 每日简报",
            "generated_at": generated,
            "items": [{}] * count,
        }

    def test_merge_preserves_history_and_rebuilds_months(self):
        existing = {
            "updated_at": "2026-11-30T00:00:00.000Z",
            "days": [
                {"date": "2026-11-30", "title": "2026-11-30 AI 每日简报",
                 "count": 3, "path": "data/daily/2026-11-30.json",
                 "generated_at": "2026-11-30T00:00:00.000Z"},
            ],
            "months": [],
        }
        merged = ia.merge_manifest(existing, self.payload())
        self.assertEqual([d["date"] for d in merged["days"]],
                         ["2026-12-23", "2026-11-30"])
        self.assertEqual(merged["updated_at"], "2026-12-23T00:00:00.445Z")
        self.assertEqual(
            [(m["month"], m["label"], m["total"]) for m in merged["months"]],
            [("2026-12", "2026年12月", 2), ("2026-11", "2026年11月", 3)],
        )

    def test_merge_is_idempotent_and_backfill_keeps_updated_at(self):
        merged = ia.merge_manifest(None, self.payload())
        again = ia.merge_manifest(merged, self.payload())
        self.assertEqual(merged, again)
        backfilled = ia.merge_manifest(
            merged,
            self.payload("2026-12-01", 5, "2026-12-01T00:00:00.000Z"),
        )
        self.assertEqual(backfilled["updated_at"], "2026-12-23T00:00:00.445Z")
        self.assertEqual([d["date"] for d in backfilled["days"]],
                         ["2026-12-23", "2026-12-01"])


class FetchTests(unittest.TestCase):
    def test_fetch_report_waits_for_target_date(self):
        calls = []

        def fake_fetch(url):
            calls.append(url)
            if len(calls) < 3:
                raise ia.HttpStatusError(404, url)
            return {"report": {"date": "2026-12-23"}}

        clock = [0.0]
        report = ia.fetch_report(
            "2026-12-23",
            wait_seconds=600,
            poll_seconds=60,
            fetch=fake_fetch,
            sleep=lambda s: clock.__setitem__(0, clock[0] + s),
            now=lambda: clock[0],
        )
        self.assertEqual(report["date"], "2026-12-23")
        self.assertEqual(len(calls), 3)

    def test_fetch_report_gives_up_after_wait_budget(self):
        def fake_fetch(url):
            return {"report": {"date": "2026-12-22"}}

        clock = [0.0]
        with self.assertRaises(ia.AihotError):
            ia.fetch_report(
                "2026-12-23",
                wait_seconds=120,
                poll_seconds=60,
                fetch=fake_fetch,
                sleep=lambda s: clock.__setitem__(0, clock[0] + s),
                now=lambda: clock[0],
            )

    def test_fetch_live_items_selected_page_then_title_search(self):
        calls = []

        def fake_fetch(url):
            calls.append(url)
            if "mode=selected" in url:
                return {"items": [live_item("a1", "主报一")],
                        "page": {"hasMore": True, "nextCursor": "c2"}}
            return {"items": [live_item("b1", "快讯一")],
                    "page": {"hasMore": False, "nextCursor": None}}

        found = ia.fetch_live_items(
            {"a1": "主报一", "b1": "快讯一"}, fetch=fake_fetch)
        self.assertEqual(sorted(found), ["a1", "b1"])
        self.assertEqual(len(calls), 2)  # no cursor paging
        self.assertIn("q=", calls[1])

    def test_fetch_live_items_enrichment_failure_is_not_fatal(self):
        def fake_fetch(url):
            raise ia.HttpStatusError(522, url)

        found = ia.fetch_live_items({"a1": "主报一"}, fetch=fake_fetch)
        self.assertEqual(found, {})

class RunImportTests(unittest.TestCase):
    def test_run_import_writes_daily_and_merged_manifest(self):
        report = make_report()
        live = make_live()

        def fake_fetch(url):
            if "/dailies/" in url:
                return {"report": report}
            return {"items": list(live.values()),
                    "page": {"hasMore": False, "nextCursor": None}}

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "base"
            out = Path(tmp) / "out"
            base.mkdir()
            (base / "manifest.json").write_text(json.dumps({
                "updated_at": "2026-12-22T00:00:00.000Z",
                "days": [{"date": "2026-12-22", "title": "2026-12-22 AI 每日简报",
                          "count": 22, "path": "data/daily/2026-12-22.json",
                          "generated_at": "2026-12-22T00:00:00.000Z"}],
                "months": [],
            }), encoding="utf-8")
            payload = ia.run_import(
                "2026-12-23",
                output_dir=out,
                manifest_base_dir=base,
                wait_seconds=0,
                fetch=fake_fetch,
            )
            self.assertEqual(len(payload["items"]), 4)
            daily = json.loads((out / "daily" / "2026-12-23.json").read_text("utf-8"))
            manifest = json.loads((out / "manifest.json").read_text("utf-8"))
            self.assertEqual(daily["items"][0]["upstream_id"], "a1")
            self.assertEqual([d["date"] for d in manifest["days"]],
                             ["2026-12-23", "2026-12-22"])


class FetchJsonRetryTest(unittest.TestCase):
    def test_cloudflare_522_is_retried(self):
        # Regression: Actions dry-run 2026-12-23 got HTTP 522 from AIHOT's
        # edge on /items and the importer gave up without retrying.
        calls = []

        class FakeResponse:
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return b'{"ok": true}'

        def opener(request, timeout=None):
            calls.append(request.full_url)
            if len(calls) < 3:
                raise urllib.error.HTTPError(
                    request.full_url, 522, "origin timeout", {}, None)
            return FakeResponse()

        result = ia.fetch_json(
            "https://aihot.news/api/v1/items",
            opener=opener, sleep=lambda _: None)
        self.assertEqual(result, {"ok": True})
        self.assertEqual(len(calls), 3)

    def test_404_is_not_retried(self):
        calls = []

        def opener(request, timeout=None):
            calls.append(request.full_url)
            raise urllib.error.HTTPError(
                request.full_url, 404, "not found", {}, None)

        with self.assertRaises(ia.HttpStatusError):
            ia.fetch_json("https://aihot.news/api/v1/items",
                          opener=opener, sleep=lambda _: None)
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
