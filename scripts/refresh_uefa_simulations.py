#!/usr/bin/env python3
"""Refresh only UEFA simulations from published results. No provider access."""
from __future__ import annotations
import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from scripts import materialize_prepared_uefa_simulations as sim
from scripts import uefa_club_strengths as strengths

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data/statmaker/app_ready/update_manifest.json"
REPORT = ROOT / "reports/uefa_simulation_refresh.json"
FINGERPRINT_KEY = "preparedUefaSimulationSourceFingerprint"


def bundle_db(manifest, folder):
    artifact = next(a for a in manifest["artifacts"] if a["id"] == "app_ready_betting_bundle")
    path = ROOT / artifact["path"]
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != artifact["sha256"]:
        raise ValueError("Prepared bundle SHA256 mismatch")
    with zipfile.ZipFile(path) as z:
        z.extract("databases/statmaker_prepared_betting.db", folder)
    return Path(folder) / "databases/statmaker_prepared_betting.db"


def unaffected_digest(con):
    """Every non-UEFA table and every domestic match row must remain identical."""
    h = hashlib.sha256()
    excluded = {"prepared_uefa_simulation_meta", "prepared_uefa_team_simulations", "prepared_uefa_strength_evidence"}
    tables = con.execute("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
    counts = {}
    for table, schema in tables:
        if table in excluded or table.startswith("sqlite_"):
            continue
        quoted = '"' + table.replace('"', '""') + '"'
        query = "SELECT * FROM " + quoted
        # UEFA refresh also regenerates period metric rows for UEFA fixtures.
        # Protect all domestic match and metric rows, but allow UEFA-owned rows.
        if table in {"prepared_match_simulations", "prepared_match_metric_simulations"}:
            query += " WHERE competition_id NOT IN ('champions_league','europa_league','conference_league')"
        pk = [r[1] for r in sorted(con.execute("PRAGMA table_info(" + quoted + ")"), key=lambda r: r[5]) if r[5]]
        order = ",".join('"' + k.replace('"', '""') + '"' for k in pk) if pk else "rowid"
        h.update(repr((table, schema)).encode())
        count = 0
        for row in con.execute(query + " ORDER BY " + order):
            h.update(repr(row).encode())
            h.update(b"\n")
            count += 1
        counts[table] = count
    return h.hexdigest(), counts


def defer_refresh(reason, **details):
    # Verify the retained published ZIP without claiming a new simulation run.
    before_raw = MANIFEST.read_bytes()
    published = json.loads(before_raw)
    with tempfile.TemporaryDirectory() as directory:
        bundle_db(published, Path(directory))
    artifact = next(a for a in published["artifacts"] if a["id"] == "app_ready_betting_bundle")
    previous = json.loads(REPORT.read_text()) if REPORT.is_file() else {}
    retained = previous.get("lastSuccessfulRefresh")
    if retained is None and previous.get("protectedTablesUnchanged"):
        retained = previous
    report = dict(status="deferred", reason=str(reason), apiRequestsUsed=0,
                  publicRatingRefreshed=False, publishedBundleRetained=artifact["sha256"],
                  publishedDataPreserved=True, **details)
    if retained:
        report["lastSuccessfulRefresh"] = retained
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    assert MANIFEST.read_bytes() == before_raw, "Deferred refresh changed the published manifest"
    print("::warning::UEFA simulation refresh deferred; retaining the published verified bundle. " + str(reason))
    print("UEFA_SIMULATION_REFRESH_DEFERRED " + json.dumps(report))
    return 0


def main():
    from scripts.app_ready_release_storage import prepare_workspace
    prepare_workspace(ROOT, fresh=True)
    config = json.loads(sim.CONFIG_PATH.read_text())
    pending = []
    for comp in config["competitions"]:
        try:
            sim.cached_competition(comp, int(config["season"]), ROOT)
        except sim.UefaStandingsPending as error:
            pending.append(str(error))
    if pending:
        return defer_refresh("; ".join(pending), deferredInput="official-standings")
    try:
        public_rating_refreshed = strengths.refresh_snapshot(ROOT)
    except strengths.ClubStrengthSourceUnavailable as error:
        return defer_refresh(error, ratingSourceAsOf=error.source_as_of,
                             nextRatingAttemptAt=error.next_attempt)
    fingerprint = sim.cached_source_fingerprint(config)
    before = json.loads(MANIFEST.read_text())
    current_bundle = next(a for a in before["artifacts"] if a["id"] == "app_ready_betting_bundle")
    if (before.get("metadata", {}).get(FINGERPRINT_KEY) == fingerprint
            and before.get("metadata", {}).get("preparedUefaSimulationValidatedBundleSha256") == current_bundle["sha256"]):
        print("UEFA_SIMULATION_CURRENT source=" + fingerprint)
        return 0
    with tempfile.TemporaryDirectory() as td:
        before_db = bundle_db(before, Path(td) / "before")
        with sqlite3.connect(before_db) as con:
            for comp in config["competitions"]:
                fixtures, _, _, _ = sim.cached_competition(comp, int(config["season"]))
                completed = sum(f.status in sim.FINISHED for f in fixtures)
                old = con.execute("SELECT completed_league_matches FROM prepared_uefa_simulation_meta "
                                  "WHERE competition_id=?", (comp["competitionId"],)).fetchone()
                if old and int(old[0]) > completed:
                    print("UEFA_SIMULATION_WAITING_FOR_NEWER_TABLES " + comp["competitionId"])
                    return 0
            protected_before = unaffected_digest(con)
            previous = con.execute("SELECT team_name,current_position,current_played,current_points "
                "FROM prepared_uefa_team_simulations WHERE team_name='Panathinaikos'").fetchall()
        subprocess.run([sys.executable, str(ROOT / "scripts/hotpatch_app_ready_simulation.py"),
                        "--uefa-only"], cwd=ROOT, check=True)
        after = json.loads(MANIFEST.read_text())
        after_db = bundle_db(after, Path(td) / "after")
        with sqlite3.connect(after_db) as con:
            verified = sim.verify_cached_simulations(con, config)
            if protected_before != unaffected_digest(con):
                raise ValueError("UEFA refresh modified protected prepared/history/performance/domestic data")
            evidence = con.execute("SELECT algorithm,COUNT(*) FROM prepared_uefa_strength_evidence GROUP BY algorithm").fetchall()
            if evidence != [(strengths.ALGORITHM, 108)]:
                raise ValueError("Incomplete or obsolete UEFA club-strength evidence")
            profiles = con.execute("SELECT COUNT(*),SUM(CASE WHEN xg_samples>0 THEN 1 ELSE 0 END),"
                                   "SUM(xg_samples) FROM prepared_uefa_strength_evidence").fetchone()
            pana_strength = con.execute("SELECT source_elo,xg_attack,xg_defense,xg_samples,source_as_of "
                "FROM prepared_uefa_strength_evidence WHERE team_name='Panathinaikos'").fetchall()
            pana_probabilities = con.execute("SELECT top8_probability,playoff_probability,round16_probability,"
                "quarterfinal_probability,semifinal_probability,final_probability,winner_probability,"
                "expected_league_position FROM prepared_uefa_team_simulations WHERE team_name='Panathinaikos'").fetchall()
            current = con.execute("SELECT team_name,current_position,current_played,current_points "
                "FROM prepared_uefa_team_simulations WHERE team_name='Panathinaikos'").fetchall()
            probabilities = con.execute("SELECT competition_id,SUM(winner_probability),MIN(top8_probability),"
                "MAX(top8_probability) FROM prepared_uefa_team_simulations GROUP BY competition_id").fetchall()
            if any(abs(r[1]-1) > 1e-8 or r[2] < 0 or r[3] > 1 for r in probabilities):
                raise ValueError("Invalid simulated probability mass")
            stage_mass = con.execute("SELECT competition_id,SUM(top8_probability),SUM(playoff_probability),"
                "SUM(round16_probability),SUM(quarterfinal_probability),SUM(semifinal_probability),"
                "SUM(final_probability),SUM(winner_probability) FROM prepared_uefa_team_simulations "
                "GROUP BY competition_id").fetchall()
            expected = (8, 16, 16, 8, 4, 2, 1)
            if len(stage_mass) != 3 or any(any(abs(a-b)>1e-8 for a,b in zip(row[1:], expected))
                                           for row in stage_mass):
                raise ValueError("Invalid number of qualifiers in a simulated stage")
            for row in con.execute("SELECT top8_probability,playoff_probability,round16_probability,"
                "quarterfinal_probability,semifinal_probability,final_probability,winner_probability "
                "FROM prepared_uefa_team_simulations"):
                if not (0 <= row[0] <= row[2] <= row[0]+row[1] <= 1.00000001
                        and 1 >= row[2] >= row[3] >= row[4] >= row[5] >= row[6] >= 0):
                    raise ValueError("Contradictory per-team progression probabilities")
        # Keep the initial manifest for retention; never discard the last usable generation.
        previous_path = Path(td) / "previous_manifest.json"
        previous_path.write_text(json.dumps(before))
        subprocess.run([sys.executable, str(ROOT / "scripts/prune_app_ready_unreferenced_bundles.py"),
                        "--previous-manifest", str(previous_path)], cwd=ROOT, check=True)
        if fingerprint != sim.cached_source_fingerprint(config):
            raise ValueError("UEFA results changed during generation")
        after.setdefault("metadata", {})[FINGERPRINT_KEY] = fingerprint
        after["metadata"]["preparedUefaSimulationValidatedBundleSha256"] = next(
            a["sha256"] for a in after["artifacts"] if a["id"] == "app_ready_betting_bundle")
        after["metadata"]["preparedUefaSimulationAlgorithm"] = strengths.ALGORITHM
        after["metadata"]["preparedUefaSimulationTieBreak"] = sim.TIE_BREAK_MODEL
        after["metadata"]["preparedUefaSimulationRatingSource"] = strengths.SOURCE_URL
        after["metadata"]["preparedUefaSimulationInputContract"] = "published-league-tables-results-v1"
        after["contentVersion"] = hashlib.sha256(
            (after["contentVersion"] + "|" + fingerprint).encode()).hexdigest()
        MANIFEST.write_text(json.dumps(after, ensure_ascii=False, indent=2) + "\n")
        report = {"sourceFingerprint": fingerprint, "generatedAt": after["generatedAt"],
                  "apiRequestsUsed": 0, "publicRatingRefreshed": public_rating_refreshed,
                  "algorithm": strengths.ALGORITHM, "verified": verified,
                  "stageMassVerified": True,
                  "xgCoverage": {"teams": profiles[0], "withObservedXg": profiles[1], "samples": profiles[2]},
                  "panathinaikosStrength": pana_strength, "panathinaikosProbabilities": pana_probabilities,
                  "tieBreakLimitation": "Exact sporting criteria1-8; unresolved future fair-play/coefficient ties sampled without alphabetical bias",
                  "panathinaikosBefore": previous, "panathinaikosAfter": current,
                  "protectedTablesUnchanged": True, "protectedDigest": protected_before[0],
                  "preparedBundle": next(a["sha256"] for a in after["artifacts"]
                                         if a["id"] == "app_ready_betting_bundle")}
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print("UEFA_SIMULATION_REFRESH_VERIFIED " + json.dumps(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
