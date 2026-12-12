#!/usr/bin/env python3
"""Publish files to the gh-pages branch via GitHub Git Data REST API using GITHUB_BROADCAST_TOKEN."""

from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO = "lin550family-stack/daily-news-broadcast"
BRANCH = "gh-pages"
API_BASE = f"https://api.github.com/repos/{REPO}"


def gh_api(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    token = os.environ.get("GITHUB_BROADCAST_TOKEN", "")
    if not token:
        raise RuntimeError("GITHUB_BROADCAST_TOKEN environment variable is not set")

    url = f"{API_BASE}{path}"
    curl_cfg_lines = [
        f'header = "Authorization: Bearer {token}"',
        'header = "Accept: application/vnd.github+json"',
        'header = "X-GitHub-Api-Version: 2022-11-28"',
        'header = "User-Agent: daily-news-broadcast-publisher"',
    ]
    cmd = ["curl", "-sS", "-w", "\n%{http_code}", "-X", method, "-K", "-", url]
    if payload is not None:
        curl_cfg_lines.append('header = "Content-Type: application/json"')
        cmd.extend(["--data-binary", "@-"])
        # Note: cannot pass two @- stdins to curl, so pass JSON via --data-raw in argv?
        # Even cleaner: pass token via curl -K <(printf ...) or pass JSON in a temp file and unlink,
        # OR use --data-binary with a temp file and pass -K - on stdin!

    import tempfile

    data_file_path: str | None = None
    try:
        if payload is not None:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as tf:
                json.dump(payload, tf, ensure_ascii=False)
                data_file_path = tf.name
            cmd = ["curl", "-sS", "-w", "\n%{http_code}", "-X", method, "-K", "-", "--data-binary", f"@{data_file_path}", url]

        proc = subprocess.run(
            cmd,
            input="\n".join(curl_cfg_lines) + "\n",
            text=True,
            capture_output=True,
            check=False,
        )
    finally:
        if data_file_path:
            try:
                os.unlink(data_file_path)
            except OSError:
                pass

    if proc.returncode != 0:
        raise RuntimeError(f"curl failed ({proc.returncode}): {proc.stderr.strip()}")

    output = proc.stdout
    if "\n" not in output:
        raise RuntimeError(f"Unexpected curl output for {method} {path}")
    body_str, status_str = output.rsplit("\n", 1)
    status = int(status_str.strip())
    data = json.loads(body_str) if body_str.strip() else {}
    if status < 200 or status >= 300:
        msg = data.get("message", body_str[:300]) if isinstance(data, dict) else body_str[:300]
        raise RuntimeError(f"GitHub API {method} {path} failed with HTTP {status}: {msg}")
    return data


def collect_data_files(repo_root: Path, explicit_files: list[str]) -> list[str]:
    if explicit_files:
        return explicit_files
    found: list[str] = []
    proc = subprocess.run(
        ["git", "status", "--porcelain", "data/"],
        cwd=repo_root,
        text=True,
        capture_output=True,
        check=True,
    )
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        rel = line[3:].strip()
        if " -> " in rel:
            rel = rel.split(" -> ", 1)[1]
        if (repo_root / rel).is_file() and rel not in found:
            found.append(rel)

    if not found:
        diff_proc = subprocess.run(
            ["git", "diff", "--name-only", "origin/gh-pages..HEAD", "--", "data/"],
            cwd=repo_root,
            text=True,
            capture_output=True,
            check=False,
        )
        for line in diff_proc.stdout.splitlines():
            rel = line.strip()
            if rel and (repo_root / rel).is_file() and rel not in found:
                found.append(rel)
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description="Push files to gh-pages via GitHub Git Data API.")
    parser.add_argument("--message", "-m", required=True, help="Git commit message")
    parser.add_argument("files", nargs="*", help="Relative file paths to publish (defaults to modified data/ files)")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    rel_paths = collect_data_files(repo_root, args.files)
    if not rel_paths:
        print("No files to publish.", file=sys.stderr)
        return 1

    ref = gh_api("GET", f"/git/ref/heads/{BRANCH}")
    parent_sha = ref["object"]["sha"]
    parent_commit = gh_api("GET", f"/git/commits/{parent_sha}")
    base_tree_sha = parent_commit["tree"]["sha"]

    tree_entries = []
    for rel in rel_paths:
        full_path = repo_root / rel
        if not full_path.is_file():
            raise FileNotFoundError(f"Missing file: {full_path}")
        encoded = base64.b64encode(full_path.read_bytes()).decode("ascii")
        blob = gh_api("POST", "/git/blobs", {"content": encoded, "encoding": "base64"})
        tree_entries.append(
            {
                "path": rel,
                "mode": "100644",
                "type": "blob",
                "sha": blob["sha"],
            }
        )

    new_tree = gh_api("POST", "/git/trees", {"base_tree": base_tree_sha, "tree": tree_entries})
    new_commit = gh_api(
        "POST",
        "/git/commits",
        {
            "message": args.message,
            "tree": new_tree["sha"],
            "parents": [parent_sha],
        },
    )
    gh_api("PATCH", f"/git/refs/heads/{BRANCH}", {"sha": new_commit["sha"], "force": False})
    print(new_commit["sha"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
