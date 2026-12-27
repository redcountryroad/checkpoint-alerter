#!/usr/bin/env python3
"""Copy a capture into a separate (private) repository, without cloning it.

  python3 scripts/archive.py chart/2026-12-27/2026-12-27_1205.png

Uses GitHub's contents API, so a large archive repo is never downloaded.
Environment (GitHub Actions secrets):
  ARCHIVE_TOKEN   fine-grained token with Contents: Read and write on the archive repo only
  ARCHIVE_REPO    the archive repo, as owner/name
The file is stored at the same relative path, for example chart/2026-12-27/<file>.png.
Errors print only the HTTP status: never the URL, repo name or token.
"""
import base64
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BOT = {"name": "github-actions[bot]", "email": "41898282+github-actions[bot]@users.noreply.github.com"}


def upload(path: Path) -> str:
    rel = path.resolve().relative_to(REPO_ROOT).as_posix()
    body = {
        "message": f"Add {Path(rel).name}",
        "content": base64.b64encode(path.read_bytes()).decode(),
        "committer": BOT,
        "author": BOT,
    }
    req = urllib.request.Request(
        f"https://api.github.com/repos/{os.environ['ARCHIVE_REPO']}/contents/{rel}",
        data=json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {os.environ['ARCHIVE_TOKEN']}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "checkpoint-archive",
        },
        method="PUT",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return f"archived (HTTP {r.status})"
    except urllib.error.HTTPError as e:
        if e.code == 422:
            return "already archived (HTTP 422)"  # the file exists
        raise RuntimeError(f"archive failed (HTTP {e.code})") from None
    except urllib.error.URLError:
        raise RuntimeError("archive failed (network)") from None


def main() -> None:
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_file():
        sys.exit(__doc__)
    try:
        print(upload(Path(sys.argv[1])))
    except RuntimeError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
