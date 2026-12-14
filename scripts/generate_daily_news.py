#!/usr/bin/env python3
"""Fetch latest Taiwan & International RSS news and compile bilingual broadcast JSON via Gemini API."""

from __future__ import annotations

import argparse
import email.utils
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

TAIPEI_TZ = ZoneInfo("Asia/Taipei")

WEEKDAY_ZH = {
    0: "星期一",
    1: "星期二",
    2: "星期三",
    3: "星期四",
    4: "星期五",
    5: "星期六",
    6: "星期日",
}

WEEKDAY_EN = {
    0: "Monday",
    1: "Tuesday",
    2: "Wednesday",
    3: "Thursday",
    4: "Friday",
    5: "Saturday",
    6: "Sunday",
}

TAIWAN_FEEDS: list[tuple[str, str]] = [
    ("公視新聞 PTS", "https://news.pts.org.tw/xml/newsfeed.xml"),
    ("Focus Taiwan", "https://focustaiwan.tw/rss"),
    ("Taipei Times", "https://www.taipeitimes.com/xml/index.rss"),
    ("中央社 CNA (Google News)", "https://news.google.com/rss/search?q=site:cna.com.tw&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"),
    ("台灣焦點 (Google News)", "https://news.google.com/rss?hl=zh-TW&gl=TW&ceid=TW:zh-Hant"),
]

INTL_FEEDS: list[tuple[str, str]] = [
    ("BBC World", "https://feeds.bbci.co.uk/news/world/rss.xml"),
    ("BBC Business", "https://feeds.bbci.co.uk/news/business/rss.xml"),
    ("BBC Technology", "https://feeds.bbci.co.uk/news/technology/rss.xml"),
    ("NPR World", "https://feeds.npr.org/1004/rss.xml"),
    ("The Guardian World", "https://www.theguardian.com/world/rss"),
    ("World News (Google News)", "https://news.google.com/rss/topics/CAAqJggKIiBDQkFTRWdvSUwyMHZNRGx1YlY4U0FtVnVHZ0pWVXlnQVAB?hl=en-US&gl=US&ceid=US:en"),
]

DEFAULT_MODELS = [
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
]

RETRYABLE_HTTP_CODES = {429, 500, 502, 503, 504}

TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")


def emit_gh_error(message: str) -> None:
    clean = WS_RE.sub(" ", str(message)).strip()[:600]
    print(f"::error title=Daily News Generation Failed::{clean}", file=sys.stderr)
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if summary_path:
        try:
            with open(summary_path, "a", encoding="utf-8") as fh:
                fh.write(f"### Daily News Generation Failed\n\n```\n{clean}\n```\n")
        except OSError:
            pass


def strip_html(text: str) -> str:
    cleaned = html.unescape(text or "")
    cleaned = TAG_RE.sub(" ", cleaned)
    cleaned = WS_RE.sub(" ", cleaned).strip()
    return cleaned


def parse_pub_date(raw: str) -> datetime | None:
    if not raw:
        return None
    raw = raw.strip()
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def fetch_feed(label: str, url: str, timeout: int = 15) -> list[dict[str, Any]]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "DailyNewsBroadcastBot/1.0 (+https://github.com/lin550family-stack/daily-news-broadcast)",
            "Accept": "application/rss+xml, application/xml, text/xml, */*",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_bytes = resp.read()
    except Exception as exc:
        print(f"[warn] Feed failed ({label}): {exc}", file=sys.stderr)
        return []

    try:
        root = ET.fromstring(raw_bytes)
    except ET.ParseError as exc:
        print(f"[warn] XML parse failed ({label}): {exc}", file=sys.stderr)
        return []

    items: list[dict[str, Any]] = []
    # RSS 2.0 <item> or Atom <entry>
    nodes = root.findall(".//item")
    if not nodes:
        nodes = root.findall(".//{http://www.w3.org/2005/Atom}entry")

    for node in nodes[:25]:
        title = (
            node.findtext("title")
            or node.findtext("{http://www.w3.org/2005/Atom}title")
            or ""
        )
        desc = (
            node.findtext("description")
            or node.findtext("{http://www.w3.org/2005/Atom}summary")
            or node.findtext("{http://www.w3.org/2005/Atom}content")
            or ""
        )
        pub_raw = (
            node.findtext("pubDate")
            or node.findtext("{http://www.w3.org/2005/Atom}updated")
            or node.findtext("{http://www.w3.org/2005/Atom}published")
            or ""
        )
        source_el = node.find("source")
        item_source = strip_html(source_el.text) if (source_el is not None and source_el.text) else label

        title_clean = strip_html(title)
        desc_clean = strip_html(desc)[:350]
        if not title_clean:
            continue

        items.append(
            {
                "title": title_clean,
                "summary": desc_clean,
                "source": item_source,
                "published_dt": parse_pub_date(pub_raw),
            }
        )
    return items


def gather_news(feeds: list[tuple[str, str]], max_items: int = 40) -> list[dict[str, str]]:
    now_utc = datetime.now(timezone.utc)
    cutoff = now_utc - timedelta(hours=36)
    seen_titles: set[str] = set()
    recent: list[tuple[datetime, dict[str, str]]] = []
    fallback: list[dict[str, str]] = []

    for label, url in feeds:
        for item in fetch_feed(label, url):
            key = re.sub(r"[\W_]+", "", item["title"].lower())[:40]
            if not key or key in seen_titles:
                continue
            seen_titles.add(key)

            dt = item["published_dt"]
            record = {
                "title": item["title"],
                "summary": item["summary"],
                "source": item["source"],
                "published": dt.astimezone(TAIPEI_TZ).strftime("%Y-%m-%d %H:%M") if dt else "recent",
            }
            if dt and dt >= cutoff:
                recent.append((dt, record))
            else:
                fallback.append(record)

    recent.sort(key=lambda pair: pair[0], reverse=True)
    combined = [rec for _, rec in recent]
    if len(combined) < max_items:
        combined.extend(fallback[: max_items - len(combined)])
    return combined[:max_items]


def build_prompt(
    date_str: str,
    weekday_zh: str,
    weekday_en: str,
    generated_at: str,
    tw_items: list[dict[str, str]],
    intl_items: list[dict[str, str]],
) -> str:
    tw_block = "\n".join(
        f"- [{i+1}] ({it['source']}, {it['published']}) {it['title']} :: {it['summary']}"
        for i, it in enumerate(tw_items)
    )
    intl_block = "\n".join(
        f"- [{i+1}] ({it['source']}, {it['published']}) {it['title']} :: {it['summary']}"
        for i, it in enumerate(intl_items)
    )

    return f"""You are a professional bilingual morning news anchor producing Taiwan's Daily Bilingual Morning News Broadcast for {date_str} ({weekday_zh} / {weekday_en}, Asia/Taipei).

Below are verified headlines collected from reputable news RSS feeds over the past 24-36 hours.

=== TAIWAN CANDIDATE HEADLINES ===
{tw_block}

=== INTERNATIONAL CANDIDATE HEADLINES ===
{intl_block}

Requirements:
1. Select EXACTLY 10 distinct, major Taiwan headlines (politics, economy/semiconductors, society, weather/livelihood, cross-strait/diplomacy) and EXACTLY 10 distinct, major International headlines (global politics, economy/markets, technology, science/climate, major world events).
2. No duplicate topics between Taiwan and International sections. Base every story strictly on the provided candidate headlines above—do NOT fabricate facts or numbers.
3. Write in natural, warm, professional Taiwan Traditional Chinese (繁體中文，使用台灣慣用語如「軟體、記憶體、網路、人工智慧」) and natural broadcast English.
4. NEVER use markdown formatting (no **, __, #, or bullet points) in any field so text-to-speech synthesis reads cleanly.
5. Each item must have:
   - id: "tw-1" .. "tw-10" for taiwan; "intl-1" .. "intl-10" for international
   - number: 1 .. 10 (integer)
   - title_zh: concise Traditional Chinese headline
   - title_en: concise English headline
   - zh: 2 to 3 natural spoken Traditional Chinese broadcast sentences
   - en: 2 to 3 natural spoken English broadcast sentences
   - source: media source name(s)
6. Return ONLY a valid JSON object matching this exact schema:
{{
  "version": 1,
  "date": "{date_str}",
  "timezone": "Asia/Taipei",
  "generated_at": "{generated_at}",
  "weekday_zh": "{weekday_zh}",
  "weekday_en": "{weekday_en}",
  "opening": {{"zh": "...", "en": "..."}},
  "taiwan": [ ... 10 items ... ],
  "international": [ ... 10 items ... ],
  "closing": {{"zh": "...", "en": "..."}}
}}"""


def normalize_item_ids(raw_payload: dict[str, Any]) -> None:
    """Fix minor id/number formatting drift before strict schema validation."""
    for key, prefix in (("taiwan", "tw"), ("international", "intl")):
        items = raw_payload.get(key)
        if isinstance(items, list):
            if len(items) > 10:
                items = items[:10]
                raw_payload[key] = items
            for idx, item in enumerate(items, start=1):
                if isinstance(item, dict):
                    item["id"] = f"{prefix}-{idx}"
                    item["number"] = idx


def call_gemini(prompt: str, api_key: str, models: list[str]) -> dict[str, Any]:
    errors: list[str] = []
    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        body = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "temperature": 0.3,
            },
        }
        payload_bytes = json.dumps(body).encode("utf-8")

        for retry in range(1, 3):
            req = urllib.request.Request(
                url,
                data=payload_bytes,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": api_key,
                },
                method="POST",
            )
            try:
                print(f"[info] Calling Gemini model: {model} (try {retry}/2)")
                with urllib.request.urlopen(req, timeout=180) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                candidates = data.get("candidates") or []
                if not candidates:
                    raise RuntimeError(f"Empty candidates from {model}: {str(data)[:300]}")
                parts = candidates[0].get("content", {}).get("parts", [])
                text = "".join(p.get("text", "") for p in parts).strip()
                if text.startswith("```"):
                    text = re.sub(r"^```(?:json)?\s*", "", text)
                    text = re.sub(r"\s*```$", "", text)
                return json.loads(text)
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="replace")[:300]
                msg = f"{model} HTTP {exc.code}: {err_body}"
                print(f"[warn] {msg}", file=sys.stderr)
                errors.append(msg)
                if exc.code in RETRYABLE_HTTP_CODES and retry < 2:
                    wait_s = 10 * retry
                    print(f"[info] Retrying {model} after {wait_s}s...", file=sys.stderr)
                    time.sleep(wait_s)
                    continue
                break
            except Exception as exc:
                msg = f"{model} error: {exc}"
                print(f"[warn] {msg}", file=sys.stderr)
                errors.append(msg)
                break
    raise RuntimeError(f"All Gemini models failed: {' | '.join(errors[-3:])}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate daily bilingual news broadcast JSON.")
    parser.add_argument("--out", type=Path, default=Path("/tmp/daily_broadcast.json"), help="Output JSON path")
    parser.add_argument("--dry-run-rss", action="store_true", help="Only test RSS fetching without calling Gemini")
    args = parser.parse_args()

    now_tpe = datetime.now(TAIPEI_TZ)
    date_str = now_tpe.strftime("%Y-%m-%d")
    weekday_zh = WEEKDAY_ZH[now_tpe.weekday()]
    weekday_en = WEEKDAY_EN[now_tpe.weekday()]
    generated_at = now_tpe.isoformat(timespec="seconds")

    repo_root = Path(__file__).resolve().parent.parent
    existing_today = repo_root / "data" / f"{date_str}.json"
    if os.environ.get("GITHUB_EVENT_NAME") == "schedule" and existing_today.is_file():
        print(f"[info] Broadcast for {date_str} already exists ({existing_today}); skipping duplicate schedule run.")
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(existing_today.read_text(encoding="utf-8"), encoding="utf-8")
        Path("/tmp/skip_line_push").write_text(date_str, encoding="utf-8")
        return 0

    tw_items = gather_news(TAIWAN_FEEDS, max_items=35)
    intl_items = gather_news(INTL_FEEDS, max_items=35)
    print(f"[info] Fetched {len(tw_items)} Taiwan candidates, {len(intl_items)} International candidates")

    if args.dry_run_rss:
        for i, it in enumerate(tw_items[:5], 1):
            print(f"  TW {i}: [{it['source']}] {it['title']}")
        for i, it in enumerate(intl_items[:5], 1):
            print(f"  INTL {i}: [{it['source']}] {it['title']}")
        return 0

    if len(tw_items) < 10 or len(intl_items) < 10:
        raise RuntimeError(f"Not enough RSS candidates (TW={len(tw_items)}, INTL={len(intl_items)})")

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY environment variable is not set")

    env_model = os.environ.get("GEMINI_MODEL", "").strip()
    models = [env_model] + [m for m in DEFAULT_MODELS if m != env_model] if env_model else list(DEFAULT_MODELS)

    # Import validator from sibling script
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import update_broadcast

    prompt = build_prompt(date_str, weekday_zh, weekday_en, generated_at, tw_items, intl_items)

    last_val_err: Exception | None = None
    for attempt in range(1, 3):
        raw_payload = call_gemini(prompt, api_key, models)
        raw_payload["version"] = 1
        raw_payload["date"] = date_str
        raw_payload["timezone"] = "Asia/Taipei"
        raw_payload["generated_at"] = generated_at
        raw_payload["weekday_zh"] = weekday_zh
        raw_payload["weekday_en"] = weekday_en
        normalize_item_ids(raw_payload)
        try:
            normalized = update_broadcast.validate_and_normalize(raw_payload)
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(json.dumps(normalized, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"[ok] Validated and wrote {args.out} for {date_str} ({weekday_zh})")
            return 0
        except Exception as exc:
            print(f"[warn] Attempt {attempt} schema validation failed: {exc}", file=sys.stderr)
            last_val_err = exc

    raise RuntimeError(f"Failed to produce valid broadcast JSON: {last_val_err}")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        emit_gh_error(str(exc))
        raise
