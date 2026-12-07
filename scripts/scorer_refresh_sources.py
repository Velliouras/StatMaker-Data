"""Read verified fast results and select current scorer archives without API calls."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import time


def load(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def priority_completed(root, leagues):
    """Yield only final fixtures bound to the selected provider league and season."""
    for code, entry in leagues.items():
        doc = load(root / "data/statmaker/priority_refresh" / (code + ".json"))
        try:
            season = int(entry["api_football_season"])
            league_id = int(entry["api_football_league_id"])
        except (KeyError, ValueError, TypeError):
            continue
        if (doc.get("contract") != "statmaker-league-tables-v1" or
                doc.get("leagueCode") != code or doc.get("season") != season or
                doc.get("apiFootballLeagueId") != league_id):
            continue
        for row in doc.get("fixtures") or []:
            if row.get("status") not in {"FT", "AET", "PEN"}:
                continue
            fid, h, a = row.get("fixture_id"), row.get("home_goals"), row.get("away_goals")
            if any(type(x) is not int or x < 0 for x in (fid, h, a)) or not fid:
                continue
            if (not row.get("home_team") or not row.get("away_team") or
                    row["home_team"] == row["away_team"]):
                continue
            try:
                stamp = datetime.fromisoformat(str(row.get("date_utc")).replace("Z", "+00:00"))
            except (ValueError, TypeError):
                continue
            if stamp.tzinfo is None:
                continue
            yield code, season, row


def recent_final(root, entry, now, hours=6):
    for _, _, row in priority_completed(root, {entry["league_code"]: entry}):
        stamp = datetime.fromisoformat(row["date_utc"].replace("Z", "+00:00"))
        if now - timedelta(hours=hours) <= stamp <= now:
            return True
    return False


def select_scorer_archives(rows):
    """Use the same canonical source in sparse checkout and scorer builds."""
    selected = {}
    for row in rows:
        code = str(row.get("league_code") or "")
        path = str(row.get("output_path") or "")
        if (not code or not path.startswith("data/statmaker/domestic_enriched/")
                or ".." in Path(path).parts):
            continue
        old = selected.get(code)
        rank = lambda r: (r.get("stats_role") == "current_target", str(r.get("app_season", "")))
        if old is None or rank(row) > rank(old):
            selected[code] = row
    return selected


def include_current_archives(root):
    index = load(root / "data/statmaker/domestic_enriched/index.json")
    selected = select_scorer_archives(index.get("leagues", []))
    paths = sorted({"/" + row["output_path"] for row in selected.values()})
    if paths:
        command = ["git", "-c", "http.version=HTTP/1.1", "sparse-checkout", "add", "--stdin"]
        transient_errors = (
            "http2 framing layer", "early eof", "remote end hung up",
            "connection reset", "connection timed out", "operation timed out",
            "failed to connect", "could not resolve host", "tls connection",
            "http 502", "http 503", "http 504",
        )
        for attempt in range(3):
            result = subprocess.run(command, cwd=root, input="\n".join(paths) + "\n",
                                    text=True, capture_output=True)
            if result.returncode == 0:
                break
            retryable = any(message in result.stderr.lower() for message in transient_errors)
            if not retryable or attempt == 2:
                print(result.stderr, flush=True)
                result.check_returncode()
            print("SCORER_ARCHIVE_CHECKOUT_RETRY", attempt + 1, flush=True)
            time.sleep(2 * (attempt + 1))
    print("SCORER_CURRENT_ARCHIVES", len(paths))


if __name__ == "__main__":
    include_current_archives(Path("."))
