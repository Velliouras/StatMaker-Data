"""Small GitHub API client shared by storage publishing and health checks."""
from __future__ import annotations

import json
import os
import time
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


class GithubStorageApi:
    def __init__(self, token=None, opener=urlopen, pause=time.sleep):
        self.token = token or os.getenv("STATMAKER_STORAGE_TOKEN") or os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN")
        if not self.token:
            raise ValueError("Missing GitHub storage credential")
        self.opener, self.pause = opener, pause

    def json(self, method, path, body=None):
        url = path if path.startswith("https://") else "https://api.github.com" + path
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in {"api.github.com", "uploads.github.com"} or parsed.username:
            raise ValueError("Untrusted GitHub API destination")
        payload = None if body is None else json.dumps(body).encode()
        headers = {"Authorization": "Bearer " + self.token, "Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "StatMaker-Storage"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        for attempt in range(3):
            try:
                with self.opener(Request(url, data=payload, headers=headers, method=method), timeout=30) as response:
                    raw = response.read()
                return json.loads(raw) if raw else None
            except HTTPError as error:
                retry = error.code in {429, 502, 503, 504} or (error.code == 403 and error.headers.get("Retry-After"))
                if not retry or attempt == 2:
                    raise
                self.pause(min(20, max(1, int(error.headers.get("Retry-After", 2 * (attempt + 1))))))

    def pages(self, path, key=None):
        rows, page = [], 1
        while True:
            data = self.json("GET", path + ("&" if "?" in path else "?") + f"per_page=100&page={page}")
            batch = data[key] if key else data
            rows.extend(batch)
            if len(batch) < 100:
                return rows
            page += 1
