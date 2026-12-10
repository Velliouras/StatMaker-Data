"""Count match penalties in verified provider timelines; absent means unknown."""
def penalty_stats(events, status, home_id, away_id, home, away):
    # A shootout timeline may contain unmarked kicks. Never mix them with match kicks.
    if status not in {"FT", "AET"} or not events:
        return None
    stats = {side + key: 0 for side in ("H", "A") for key in ("PenTaken", "PenScored", "PenMissed")}
    for event in events:
        if event.get("type") != "Goal" or event.get("detail") not in {"Penalty", "Missed Penalty"}:
            continue
        if "shootout" in str(event.get("comments") or "").lower().replace("-", "").replace(" ", ""):
            continue
        team = event.get("team") or {}
        eid = team.get("id")
        if eid is not None and eid in (home_id, away_id) and home_id != away_id:
            side = "H" if eid == home_id else "A"
        elif team.get("name") in (home, away):
            side = "H" if team["name"] == home else "A"
        else:
            return None
        stats[side + "PenTaken"] += 1
        stats[side + ("PenScored" if event["detail"] == "Penalty" else "PenMissed")] += 1
    return stats
