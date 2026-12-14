#!/usr/bin/env python3
"""Send simplified 1-bubble daily bilingual news notification to LINE."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

TAIPEI_TZ = ZoneInfo("Asia/Taipei")
PLAYER_URL = "https://lin550family-stack.github.io/daily-news-broadcast/?openExternalBrowser=1"
LINE_PUSH_URL = "https://api.line.me/v2/bot/message/push"


def wait_until_taipei_time(hhmm: str) -> None:
    hour, minute = [int(x) for x in hhmm.split(":", 1)]
    now = datetime.now(TAIPEI_TZ)
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    delta = (target - now).total_seconds()
    if delta > 0:
        # Cap safety wait at 45 minutes in case of misconfiguration
        wait_secs = min(delta, 45 * 60)
        print(f"[info] Current Taipei time {now.strftime('%H:%M:%S')}; sleeping {int(wait_secs)}s until {hhmm} CST...")
        time.sleep(wait_secs)


def main() -> int:
    parser = argparse.ArgumentParser(description="Send daily news LINE push notification.")
    parser.add_argument("--data-file", type=Path, default=Path("data/latest.json"), help="Broadcast JSON file")
    parser.add_argument("--wait-until", default="", help="Optional HH:MM in Asia/Taipei to wait until before sending")
    parser.add_argument("--publish-failed", action="store_true", help="Append warning that today's web update failed")
    args = parser.parse_args()

    skip_marker = Path("/tmp/skip_line_push")
    if skip_marker.is_file():
        print(
            f"[info] Skipping duplicate LINE push (broadcast already published for "
            f"{skip_marker.read_text(encoding='utf-8').strip()})."
        )
        return 0

    token = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "").strip()
    user_id = os.environ.get("LINE_USER_ID", "").strip()
    if not token or not user_id:
        print("Error: LINE_CHANNEL_ACCESS_TOKEN or LINE_USER_ID is missing.", file=sys.stderr)
        return 1

    if args.wait_until:
        wait_until_taipei_time(args.wait_until)

    now = datetime.now(TAIPEI_TZ)
    date_str = now.strftime("%Y-%m-%d")
    weekday_zh = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"][now.weekday()]

    if args.data_file.exists():
        try:
            data = json.loads(args.data_file.read_text(encoding="utf-8"))
            date_str = data.get("date", date_str)
            weekday_zh = data.get("weekday_zh", weekday_zh)
        except Exception:
            pass

    if args.publish_failed:
        msg_text = (
            f"🎙️ 每日雙語晨間新聞播報（{date_str} {weekday_zh}）\n\n"
            f"⚠️ 今日網頁內容更新發生異常，網頁可能暫時顯示較早日期的播報，請稍後再查看：\n"
            f"{PLAYER_URL}"
        )
    else:
        msg_text = (
            f"🎙️ 每日雙語晨間新聞播報（{date_str} {weekday_zh}）\n\n"
            f"今日台灣 10 大頭條與國際 10 大頭條已更新完成，歡迎點擊下方連結收聽語音播報與閱讀中英文完整內容：\n"
            f"{PLAYER_URL}"
        )

    payload = {
        "to": user_id,
        "messages": [{"type": "text", "text": msg_text}],
    }
    req = urllib.request.Request(
        LINE_PUSH_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            status = resp.status
            body = resp.read().decode("utf-8", errors="replace")
        sent_at = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d %H:%M:%S %Z")
        print(f"[ok] LINE push HTTP {status} at {sent_at}: {body[:200]}")
        return 0 if status == 200 else 1
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:300]
        print(f"[error] LINE push HTTP {exc.code}: {err_body}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
