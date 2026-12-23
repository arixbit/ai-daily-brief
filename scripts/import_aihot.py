#!/usr/bin/env python3
"""Import one AIHOT daily report into the static site data format.

Pipeline: AIHOT open API -> this script -> public/data/daily/YYYY-MM-DD.json
+ public/data/manifest.json -> Cloudflare Pages (static deploy of public/).

Pure standard library so it runs anywhere, including GitHub Actions with a
bare python3. The legacy RSS + local-model generator lives in
scripts/generate_daily.py and is no longer part of the daily flow.

API notes (https://aihot.news/agent?tab=api):
- Anonymous, read-only, no key. Compression is required (gzip/br).
- Daily report is published 08:00 Asia/Shanghai; fetch once after that.
- Rate limits: ~60 req/min and 150 req/hour per IP across API+RSS+articles.
  This script makes a handful of requests per run and backs off on 429/5xx.
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

API_BASE = "https://aihot.news/api/v1"
USER_AGENT = "aihot-api/2.0.0 ai-daily-brief/1.0 (+https://ai.arixbit.me)"
# Singapore has no DST; a fixed +08:00 offset avoids a tzdata dependency.
SGT = timezone(timedelta(hours=8), name="Asia/Singapore")

# Section label (as printed in the AIHOT daily) -> site category code.
SECTION_CATEGORY = {
    "模型发布/更新": "model_release",
    "产品发布/更新": "product_update",
    "行业动态": "industry",
    "论文研究": "paper_research",
    "技巧与观点": "tips",
    "开发者工具 / Agent 工程": "developer_agent",
    "轻量社区动态": "community_light",
}

# Live-item category code (from /api/v1/items) -> (label, site category code).
# Flashes have no section in the daily report, so their label comes from here.
LIVE_CATEGORY = {
    "ai-models": ("模型发布/更新", "model_release"),
    "ai-products": ("产品发布/更新", "product_update"),
    "industry": ("行业动态", "industry"),
    "paper": ("论文研究", "paper_research"),
    "tip": ("技巧与观点", "tips"),
    "opinion": ("技巧与观点", "tips"),
}

def _is_retryable_status(status: int) -> bool:
    # 429 plus every 5xx, including Cloudflare origin errors (520-524)
    # that AIHOT's edge returns when its origin times out.
    return status == 429 or 500 <= status < 600


class AihotError(RuntimeError):
    """Fatal import problem (bad payload, wrong date after waiting, ...)."""


class HttpStatusError(AihotError):
    def __init__(self, status: int, url: str, retry_after: Optional[float] = None):
        super().__init__(f"HTTP {status} for {url}")
        self.status = status
        self.url = url
        self.retry_after = retry_after


def _parse_retry_after(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None  # HTTP-date form: fall back to our own backoff.


def fetch_json(
    url: str,
    *,
    timeout: float = 30.0,
    max_attempts: int = 6,
    sleep: Callable[[float], None] = time.sleep,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> Any:
    """GET JSON with gzip, retrying 429/5xx and network errors with backoff."""
    delay = 10.0
    last_error: Optional[BaseException] = None
    for attempt in range(1, max_attempts + 1):
        request = urllib.request.Request(
            url,
            headers={
                "Accept": "application/json",
                "Accept-Encoding": "gzip",
                "User-Agent": USER_AGENT,
            },
        )
        try:
            with opener(request, timeout=timeout) as response:
                raw = response.read()
                if response.headers.get("Content-Encoding", "").lower() == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            retry_after = _parse_retry_after(
                exc.headers.get("Retry-After") if exc.headers else None
            )
            last_error = HttpStatusError(exc.code, url, retry_after)
            if not _is_retryable_status(exc.code) or attempt == max_attempts:
                raise last_error from exc
            wait = min(retry_after if retry_after is not None else delay, 300.0)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            last_error = exc
            if attempt == max_attempts:
                raise AihotError(f"network error fetching {url}: {exc}") from exc
            wait = delay
        sleep(wait)
        delay = min(delay * 2, 120.0)
    raise AihotError(f"failed fetching {url}: {last_error}")


def fetch_report(
    target_date: str,
    *,
    wait_seconds: float = 600.0,
    poll_seconds: float = 60.0,
    fetch: Callable[[str], Any] = fetch_json,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Fetch the daily report for target_date, waiting for upstream if needed.

    The report lands at 08:00 +08:00 and the scheduler fires at 08:03, so a
    short wait absorbs upstream lateness. A 404 (not published yet) or a date
    mismatch is retried until the wait budget runs out.
    """
    url = f"{API_BASE}/dailies/{target_date}"
    deadline = now() + max(0.0, wait_seconds)
    while True:
        try:
            payload = fetch(url)
        except HttpStatusError as exc:
            if exc.status != 404:
                raise
            payload = None
        report = (payload or {}).get("report") if isinstance(payload, dict) else None
        if isinstance(report, dict) and report.get("date") == target_date:
            return report
        if now() >= deadline:
            got = report.get("date") if isinstance(report, dict) else None
            raise AihotError(
                f"AIHOT daily for {target_date} not available "
                f"(upstream returned date={got!r}) after waiting {wait_seconds:.0f}s"
            )
        sleep(min(poll_seconds, max(0.0, deadline - now())))


def fetch_live_items(
    wanted: dict[str, str],
    *,
    fetch: Callable[[str], Any] = fetch_json,
) -> dict[str, dict[str, Any]]:
    """Best-effort enrichment lookup: id -> live item, wanted maps id->title.

    Enrichment fields (originalTitle, reason, publishedAt, category) only
    exist on live items, not in the daily report. Every /items request is
    heavy (~6s origin time) and AIHOT's edge intermittently 522s on it from
    GitHub Actions runners (three dry-runs on 2026-12-23), so keep the
    request count minimal and never let enrichment failure kill the issue:
    one selected-mode page (a daily issue's items are nearly all selected),
    then a title search per missing id. Anything still missing is returned
    absent; the caller records a per-item warning and publishes degraded
    fields rather than no issue at all.
    """
    found: dict[str, dict[str, Any]] = {}
    if not wanted:
        return found

    def collect(payload: Any) -> None:
        items = payload.get("items") if isinstance(payload, dict) else None
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict) and item.get("id") in wanted:
                    found[item["id"]] = item

    try:
        params = {"mode": "selected", "window": "7d", "limit": "100"}
        collect(fetch(f"{API_BASE}/items?{urllib.parse.urlencode(params)}"))
    except AihotError:
        pass  # fall through to per-title searches below

    for item_id, title in wanted.items():
        if item_id in found or not title:
            continue
        try:
            params = {"mode": "all", "window": "7d", "limit": "5", "q": title}
            collect(fetch(f"{API_BASE}/items?{urllib.parse.urlencode(params)}"))
        except AihotError:
            continue
    return found

def _clean(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def build_payload(
    report: dict[str, Any], live_by_id: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """Flatten sections + flashes into the site's daily JSON format."""
    date = report["date"]
    items: list[dict[str, Any]] = []
    warnings: list[str] = []
    skipped_duplicates: list[str] = []
    skipped_incomplete: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    # (raw item, edition_kind, section label or None for flashes)
    queue: list[tuple[dict[str, Any], str, Optional[str]]] = []
    for section in report.get("sections") or []:
        label = _clean(section.get("label"))
        for raw in section.get("items") or []:
            queue.append((raw, "main", label))
    for raw in report.get("flashes") or []:
        queue.append((raw, "flash", None))

    for raw, kind, section_label in queue:
        upstream_id = _clean(raw.get("id"))
        title_cn = _clean(raw.get("title"))
        links = raw.get("links") or {}
        url = _clean(links.get("original"))
        if upstream_id and upstream_id in seen_ids:
            skipped_duplicates.append(title_cn)
            continue
        if upstream_id:
            seen_ids.add(upstream_id)

        live = live_by_id.get(upstream_id)
        if live is None:
            warnings.append(f"富化信息缺失：{title_cn}")

        if kind == "main":
            label = section_label or "行业动态"
            category = SECTION_CATEGORY.get(label, "other")
            tags = [label]
            summary = _clean(raw.get("summary"))
            summary_origin = "report"
            upstream_section = label
        else:
            live_category = _clean((live or {}).get("category"))
            label, category = LIVE_CATEGORY.get(live_category, ("快讯", "flash"))
            tags = ["快讯", label] if label != "快讯" else ["快讯"]
            summary = _clean((live or {}).get("summary"))
            summary_origin = "live_item"
            upstream_section = "快讯"

        published_at = _clean((live or {}).get("publishedAt")) or _clean(
            raw.get("publishedAt")
        )

        # Match the historical importer: an item whose live record exists but
        # has no summary / no publish time is dropped, not published broken.
        # Items with no live record at all (older than the 7-day window, e.g.
        # backfills) are kept with empty fields plus the warning above.
        if live is not None and not summary:
            skipped_incomplete.append(
                {
                    "title": title_cn,
                    "url": url,
                    "edition_kind": kind,
                    "reason": "missing_summary",
                }
            )
            warnings.append(f"已跳过缺少摘要的条目：{title_cn}")
            continue
        if live is not None and not published_at:
            skipped_incomplete.append(
                {
                    "title": title_cn,
                    "url": url,
                    "edition_kind": kind,
                    "reason": "missing_published_at",
                }
            )
            warnings.append(f"已跳过缺少发布时间的条目：{title_cn}")
            continue

        why = _clean((live or {}).get("reason"))
        if live is not None and not why:
            warnings.append(f"推荐理由缺失：{title_cn}")

        upstream_url = _clean(links.get("aihot")) or (
            f"https://aihot.news/items/{upstream_id}" if upstream_id else ""
        )
        attribution = raw.get("attribution") or {
            "name": "AIHOT",
            "url": upstream_url,
        }
        items.append(
            {
                "rank": len(items) + 1,
                "category": category,
                "category_label": label,
                "title": _clean((live or {}).get("originalTitle")) or title_cn,
                "title_cn": title_cn,
                "summary_cn": summary,
                "why_it_matters_cn": why,
                "tags": tags,
                "source": _clean((raw.get("source") or {}).get("name")),
                "url": url,
                "published_at": published_at,
                "selected": kind == "main",
                "edition_kind": kind,
                "upstream_id": upstream_id,
                "upstream_url": upstream_url,
                "upstream_section": upstream_section,
                "upstream_attribution": attribution,
                "summary_origin": summary_origin,
            }
        )

    report_links = report.get("links") or {}
    upstream: dict[str, Any] = {
        "system": "AIHOT",
        "report_url": _clean(report_links.get("aihot"))
        or f"https://aihot.news/daily/{date}",
        "generated_at": report.get("generatedAt", ""),
        "window_start": report.get("windowStart", ""),
        "window_end": report.get("windowEnd", ""),
    }
    if report.get("lead"):
        upstream["lead"] = report["lead"]
    upstream["attribution"] = report.get("attribution") or {
        "name": "AIHOT",
        "url": upstream["report_url"],
    }

    return {
        "date": date,
        "generated_at": report.get("generatedAt", ""),
        "title": f"{date} AI 每日简报",
        "description": "AIHOT 日报，保留原始来源与原文链接。",
        "items": items,
        "source_errors": [],
        "skipped_duplicates": skipped_duplicates,
        "editorial_dropped_items": [],
        "import_warnings": warnings,
        "skipped_incomplete_items": skipped_incomplete,
        "upstream": upstream,
    }


def merge_manifest(
    existing: Optional[dict[str, Any]], payload: dict[str, Any]
) -> dict[str, Any]:
    """Insert/replace one day in the manifest and rebuild the month groups.

    Historical days are preserved; re-running the same date is idempotent.
    """
    days_by_date: dict[str, dict[str, Any]] = {}
    for day in (existing or {}).get("days") or []:
        if isinstance(day, dict) and day.get("date"):
            days_by_date[day["date"]] = day
    date = payload["date"]
    days_by_date[date] = {
        "date": date,
        "title": payload["title"],
        "count": len(payload["items"]),
        "path": f"data/daily/{date}.json",
        "generated_at": payload["generated_at"],
    }
    days = [days_by_date[d] for d in sorted(days_by_date, reverse=True)]

    months: list[dict[str, Any]] = []
    for day in days:
        month = day["date"][:7]
        if not months or months[-1]["month"] != month:
            year, mon = month.split("-")
            months.append(
                {
                    "month": month,
                    "label": f"{year}年{int(mon)}月",
                    "total": 0,
                    "days": [],
                }
            )
        months[-1]["days"].append(day)
        months[-1]["total"] += int(day.get("count") or 0)

    return {
        # Latest day's upstream publish time; backfilling an old date must
        # not move the site's "updated at" backwards.
        "updated_at": days[0]["generated_at"] if days else payload["generated_at"],
        "days": days,
        "months": months,
    }


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def run_import(
    target_date: str,
    *,
    output_dir: Path,
    manifest_base_dir: Path,
    wait_seconds: float = 600.0,
    poll_seconds: float = 60.0,
    fetch: Callable[[str], Any] = fetch_json,
) -> dict[str, Any]:
    report = fetch_report(
        target_date, wait_seconds=wait_seconds, poll_seconds=poll_seconds, fetch=fetch
    )
    wanted = {
        _clean(item.get("id")): _clean(item.get("title"))
        for section in report.get("sections") or []
        for item in section.get("items") or []
    } | {
        _clean(item.get("id")): _clean(item.get("title"))
        for item in report.get("flashes") or []
    }
    wanted.pop("", None)
    live_by_id = fetch_live_items(wanted, fetch=fetch)
    payload = build_payload(report, live_by_id)

    manifest_path = manifest_base_dir / "manifest.json"
    existing = None
    if manifest_path.exists():
        existing = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest = merge_manifest(existing, payload)

    _write_json(output_dir / "daily" / f"{target_date}.json", payload)
    _write_json(output_dir / "manifest.json", manifest)
    return payload


def main(argv: Optional[list[str]] = None) -> int:
    repo_root = Path(__file__).resolve().parents[1]
    default_data_dir = repo_root / "public" / "data"
    parser = argparse.ArgumentParser(
        description="Import one AIHOT daily report into public/data."
    )
    parser.add_argument(
        "--date",
        help="Report date YYYY-MM-DD (default: today in Asia/Singapore)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Write to --output-dir or a temp dir instead of public/data",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="Data directory to write daily/ + manifest.json into "
        "(default: public/data; with --dry-run and no --output-dir, a temp dir)",
    )
    parser.add_argument(
        "--wait-seconds",
        type=float,
        default=600.0,
        help="How long to wait for upstream to publish the target date",
    )
    parser.add_argument(
        "--poll-seconds",
        type=float,
        default=60.0,
        help="Interval between upstream checks while waiting",
    )
    args = parser.parse_args(argv)

    target_date = args.date or datetime.now(SGT).date().isoformat()
    try:
        datetime.strptime(target_date, "%Y-%m-%d")
    except ValueError:
        parser.error(f"--date must be YYYY-MM-DD, got {target_date!r}")

    if args.output_dir:
        output_dir = args.output_dir
    elif args.dry_run:
        output_dir = Path(tempfile.mkdtemp(prefix="ai-daily-dry-run-"))
    else:
        output_dir = default_data_dir
    # Merge against the real archive even in dry-run, so the preview
    # manifest shows exactly what a real run would produce.
    manifest_base = (
        output_dir if (output_dir / "manifest.json").exists() else default_data_dir
    )

    try:
        payload = run_import(
            target_date,
            output_dir=output_dir,
            manifest_base_dir=manifest_base,
            wait_seconds=args.wait_seconds,
            poll_seconds=args.poll_seconds,
        )
    except AihotError as exc:
        print(f"import failed: {exc}", file=sys.stderr)
        return 1

    kinds = {"main": 0, "flash": 0}
    for item in payload["items"]:
        kinds[item["edition_kind"]] = kinds.get(item["edition_kind"], 0) + 1
    print(
        f"{target_date}: {len(payload['items'])} items "
        f"({kinds.get('main', 0)} main, {kinds.get('flash', 0)} flash), "
        f"{len(payload['import_warnings'])} warnings, "
        f"{len(payload['skipped_incomplete_items'])} skipped incomplete, "
        f"{len(payload['skipped_duplicates'])} duplicates"
    )
    for warning in payload["import_warnings"]:
        print(f"  warning: {warning}")
    print(f"wrote {output_dir / 'daily' / (target_date + '.json')}")
    print(f"wrote {output_dir / 'manifest.json'}")
    if args.dry_run:
        print("dry-run: public/data was not modified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
