#!/usr/bin/env python3
"""Validate and publish daily bilingual news broadcast JSON files."""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
BOLD_RE = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+", re.MULTILINE)
BULLET_RE = re.compile(r"^\s*[-*]\s+", re.MULTILINE)
MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")

MAX_ARCHIVE_DAYS = 1


def clean_speech_text(value: str) -> str:
    """Strip accidental markdown syntax so Web Speech API reads smoothly."""
    text = value.strip()
    text = BOLD_RE.sub(lambda m: m.group(1) or m.group(2) or "", text)
    text = HEADING_RE.sub("", text)
    text = BULLET_RE.sub("", text)
    text = text.replace("`", "")
    text = MULTI_SPACE_RE.sub(" ", text)
    return text.strip()


def require_non_empty_str(obj: dict[str, Any], key: str, ctx: str) -> str:
    val = obj.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"{ctx}.{key} must be a non-empty string")
    return clean_speech_text(val)


def validate_and_normalize(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("Root JSON payload must be an object")

    version = raw.get("version")
    if version != 1:
        raise ValueError(f"version must be 1 (got {version!r})")

    date_str = raw.get("date")
    if not isinstance(date_str, str) or not DATE_RE.match(date_str):
        raise ValueError(f"date must match YYYY-MM-DD (got {date_str!r})")
    # Verify calendar validity
    datetime.strptime(date_str, "%Y-%m-%d")

    tz_str = raw.get("timezone")
    if tz_str != "Asia/Taipei":
        raise ValueError(f"timezone must be 'Asia/Taipei' (got {tz_str!r})")

    generated_at = require_non_empty_str(raw, "generated_at", "root")
    weekday_zh = require_non_empty_str(raw, "weekday_zh", "root")
    weekday_en = require_non_empty_str(raw, "weekday_en", "root")

    def parse_bilingual(key: str) -> dict[str, str]:
        section = raw.get(key)
        if not isinstance(section, dict):
            raise ValueError(f"root.{key} must be an object with 'zh' and 'en'")
        return {
            "zh": require_non_empty_str(section, "zh", f"root.{key}"),
            "en": require_non_empty_str(section, "en", f"root.{key}"),
        }

    def parse_items(key: str, prefix: str) -> list[dict[str, Any]]:
        items = raw.get(key)
        if not isinstance(items, list) or len(items) != 10:
            count = len(items) if isinstance(items, list) else type(items).__name__
            raise ValueError(f"root.{key} must contain exactly 10 items (got {count})")

        normalized: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for idx, item in enumerate(items, start=1):
            ctx = f"root.{key}[{idx - 1}]"
            if not isinstance(item, dict):
                raise ValueError(f"{ctx} must be an object")

            item_id = require_non_empty_str(item, "id", ctx)
            expected_id = f"{prefix}-{idx}"
            if item_id != expected_id:
                raise ValueError(f"{ctx}.id must be '{expected_id}' (got {item_id!r})")
            if item_id in seen_ids:
                raise ValueError(f"Duplicate item id: {item_id}")
            seen_ids.add(item_id)

            number = item.get("number")
            if number != idx:
                raise ValueError(f"{ctx}.number must be {idx} (got {number!r})")

            normalized.append(
                {
                    "id": item_id,
                    "number": number,
                    "title_zh": require_non_empty_str(item, "title_zh", ctx),
                    "title_en": require_non_empty_str(item, "title_en", ctx),
                    "zh": require_non_empty_str(item, "zh", ctx),
                    "en": require_non_empty_str(item, "en", ctx),
                    "source": require_non_empty_str(item, "source", ctx),
                }
            )
        return normalized

    opening = parse_bilingual("opening")
    taiwan = parse_items("taiwan", "tw")
    international = parse_items("international", "intl")
    closing = parse_bilingual("closing")

    return {
        "version": 1,
        "date": date_str,
        "timezone": "Asia/Taipei",
        "generated_at": generated_at,
        "weekday_zh": weekday_zh,
        "weekday_en": weekday_en,
        "opening": opening,
        "taiwan": taiwan,
        "international": international,
        "closing": closing,
    }


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def update_index(data_dir: Path, payload: dict[str, Any]) -> dict[str, Any]:
    index_path = data_dir / "index.json"
    existing_entries: dict[str, dict[str, Any]] = {}

    if index_path.exists():
        try:
            old_index = json.loads(index_path.read_text(encoding="utf-8"))
            for entry in old_index.get("dates", []):
                if isinstance(entry, dict) and isinstance(entry.get("date"), str):
                    existing_entries[entry["date"]] = entry
        except json.JSONDecodeError:
            existing_entries = {}

    date_str = payload["date"]
    existing_entries[date_str] = {
        "date": date_str,
        "weekday_zh": payload["weekday_zh"],
        "weekday_en": payload["weekday_en"],
        "taiwan_count": len(payload["taiwan"]),
        "international_count": len(payload["international"]),
        "lead_zh": payload["taiwan"][0]["title_zh"],
        "lead_en": payload["taiwan"][0]["title_en"],
        "generated_at": payload["generated_at"],
    }

    sorted_dates = sorted(existing_entries.values(), key=lambda x: x["date"], reverse=True)
    sorted_dates = sorted_dates[:MAX_ARCHIVE_DAYS]

    latest_date = sorted_dates[0]["date"] if sorted_dates else date_str
    index_obj = {
        "latest": latest_date,
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dates": sorted_dates,
    }
    write_json(index_path, index_obj)
    return index_obj


def prune_old_data_files(data_dir: Path, keep_date: str) -> list[str]:
    """Delete dated broadcast JSON files other than keep_date."""
    removed: list[str] = []
    for path in sorted(data_dir.glob("*.json")):
        if DATE_RE.match(path.stem) and path.stem != keep_date:
            try:
                path.unlink()
                removed.append(path.name)
            except OSError:
                pass
    return removed


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate and publish daily bilingual news broadcast JSON."
    )
    parser.add_argument("input_json", type=Path, help="Path to broadcast JSON file")
    parser.add_argument(
        "--validate",
        action="store_true",
        help="Validate schema only without writing to data/",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="Target data directory (defaults to <repo_root>/data)",
    )
    args = parser.parse_args()

    try:
        raw = json.loads(args.input_json.read_text(encoding="utf-8"))
        normalized = validate_and_normalize(raw)
    except Exception as exc:
        print(f"Validation error: {exc}", file=sys.stderr)
        return 1

    if args.validate:
        print(
            f"Valid broadcast JSON: {normalized['date']} "
            f"({len(normalized['taiwan'])} Taiwan, {len(normalized['international'])} International)"
        )
        return 0

    repo_root = Path(__file__).resolve().parent.parent
    data_dir = args.data_dir or (repo_root / "data")

    dated_path = data_dir / f"{normalized['date']}.json"
    latest_path = data_dir / "latest.json"

    write_json(dated_path, normalized)

    # Update latest.json if this date is the newest in the archive
    index_obj = update_index(data_dir, normalized)
    if index_obj["latest"] == normalized["date"] or not latest_path.exists():
        write_json(latest_path, normalized)

    removed = prune_old_data_files(data_dir, index_obj["latest"])
    removed_note = f"; pruned old data: {', '.join(removed)}" if removed else ""
    print(
        f"Published {normalized['date']} -> {dated_path}, {latest_path}, {data_dir / 'index.json'} "
        f"(archive days: {len(index_obj['dates'])}{removed_note})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
