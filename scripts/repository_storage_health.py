"""Warn before storage or known automation credentials can stop publishing.

Measurements go to the run summary, never to generated Git commits. Alerts are
deduplicated GitHub issues assigned to the repository owner.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from github_storage_api import GithubStorageApi

MARKER = "<!-- statmaker-storage-health:v1 -->"
SAMPLES = re.compile(r"<!-- storage-samples:(\[.*?\]) -->")


def owned_alerts(api, repo):
    return [i for i in api.pages(f"/repos/{repo}/issues?state=all")
            if not i.get("pull_request") and i.get("user", {}).get("login") == "github-actions[bot]"
            and MARKER in (i.get("body") or "")]


def size_samples(issues, policy, now, size_kib):
    """Bounded observations in the existing bot alert; no data/history commits."""
    previous = []
    for issue in issues:
        if "<!-- key:git-size -->" not in (issue.get("body") or ""):
            continue
        match = SAMPLES.search(issue.get("body") or "")
        if match:
            try:
                previous = json.loads(match[1])
            except ValueError:
                pass
        break
    if not isinstance(previous, list):
        previous = []
    baseline = policy["monitor"].get("growth", {}).get("baseline")
    if not previous and baseline:
        previous = [baseline]
    samples = {}
    for item in previous:
        try:
            at = datetime.fromisoformat(item["at"].replace("Z", "+00:00"))
            size = item["sizeKiB"]
            if at.utcoffset() is None or type(size) is not int or size < 0:
                continue
            if now - timedelta(days=14) <= at <= now:
                samples[int(at.timestamp()) // 21600] = {"at": at.isoformat(), "sizeKiB": size}
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    # One observation per six-hour bucket. Refresh its value without comments
    # or repeated notification; alert escalation remains independently deduped.
    samples[int(now.timestamp()) // 21600] = {"at": now.isoformat(), "sizeKiB": size_kib}
    return [samples[k] for k in sorted(samples)][-57:]


def growth_finding(size_kib, samples, policy, now):
    config = policy["monitor"].get("growth")
    if not config:
        return None
    if not 0 < config["criticalDays"] < config["warningDays"] or config["warningMiBPerDay"] <= 0:
        raise ValueError("Invalid storage growth thresholds")
    rates = []
    for days in (1, 7):
        candidates = [s for s in samples if datetime.fromisoformat(s["at"]) <= now - timedelta(days=days)]
        if not candidates:
            continue
        sample = candidates[-1]
        span = (now - datetime.fromisoformat(sample["at"])).total_seconds() / 86400
        rates.append(max(0, (size_kib - sample["sizeKiB"]) / span))
    if not rates or not max(rates):
        return None
    rate = max(rates)
    remaining = max(0, policy["monitor"]["criticalKiB"] - size_kib)
    days = remaining / rate
    if rate < config["warningMiBPerDay"] * 1024 and days > config["warningDays"]:
        return None
    level = "critical" if days <= config["criticalDays"] else "warning"
    return {"key": "git-growth", "level": level,
            "message": f"Observed Git growth is {rate / 1024:.1f} MiB/day; at that observed rate, the configured {policy['monitor']['criticalKiB'] / 1024:.0f} MiB safety ceiling is approximately {days:.1f} days away. This is a projection, not a GitHub quota. Review generated JSON churn and compressed snapshot history; preserve useful match data. Do not raise the ceiling or close this alert to hide growth."}


def inspect_health(size_kib, artifacts, policy, now, samples=()):
    monitor = policy["monitor"]
    if not 0 < monitor["warningKiB"] < monitor["criticalKiB"]:
        raise ValueError("Invalid storage thresholds")
    findings = []
    level = "critical" if size_kib >= monitor["criticalKiB"] else "warning" if size_kib >= monitor["warningKiB"] else None
    if level:
        findings.append({"key": "git-size", "level": level,
                         "message": f"Git repository size is {size_kib / 1024:.1f} MiB. Warning starts at {monitor['warningKiB'] / 1024:.0f} MiB; critical at {monitor['criticalKiB'] / 1024:.0f} MiB. Review new binary commits and retention before publishing is blocked."})
    growth = growth_finding(size_kib, samples, policy, now)
    if growth:
        findings.append(growth)
    cutoff = now - timedelta(minutes=monitor["artifactGraceMinutes"])
    retained = [a for a in artifacts if not a.get("expired") and
                datetime.fromisoformat(a["created_at"].replace("Z", "+00:00")) <= cutoff]
    if retained:
        findings.append({"key": "retained-artifacts", "level": "warning",
                         "message": f"{len(retained)} Actions artifacts remain past cleanup grace ({sum(a['size_in_bytes'] for a in retained)} bytes). Persistent artifact uploads are forbidden by policy."})
    for name, date in monitor.get("credentialExpirations", {}).items():
        days = (datetime.fromisoformat(date).date() - now.date()).days
        if days <= monitor["credentialWarningDays"]:
            findings.append({"key": "credential-" + name, "level": "critical" if days <= 7 else "warning",
                             "message": f"Automation credential {name} expires on {date} ({days} days remaining). Rotate it, update its consumer, test dispatch, then retire the previous credential. No secret values belong in this issue."})
    return findings


def reconcile_alerts(api, repo, findings, owner, issues=None, samples=None):
    issues = owned_alerts(api, repo) if issues is None else issues
    wanted = {f["key"]: f for f in findings}
    for finding in findings:
        tag = f"<!-- key:{finding['key']} -->"
        existing = next((i for i in issues if tag in (i.get("body") or "")), None)
        body = f"{MARKER}\n{tag}\n<!-- level:{finding['level']} -->\n\n{finding['message']}\n\nGenerated by StatMaker Storage Health. Live downloads and valid historical match data must be preserved during cleanup."
        if finding['key'] == 'git-size' and samples is not None:
            body += '\n<!-- storage-samples:' + json.dumps(samples, separators=(',', ':')) + ' -->'
        title = f"[Storage health: {finding['level']}] {finding['key']}"
        if existing is None:
            api.json("POST", f"/repos/{repo}/issues", {"title": title, "body": body, "assignees": [owner]})
        elif existing["state"] != "open" or f"<!-- level:{finding['level']} -->" not in existing["body"]:
            api.json("PATCH", f"/repos/{repo}/issues/{existing['number']}", {"state": "open", "title": title, "body": body})
            api.json("POST", f"/repos/{repo}/issues/{existing['number']}/comments", {"body": f"@{owner} {finding['message']}"})
        elif (finding['key'] == 'git-growth' or finding['key'] == 'git-size' and samples is not None) and existing['body'] != body:
            # Keep current measurements visible without emailing the owner on
            # every hourly check at the same alert level.
            api.json("PATCH", f"/repos/{repo}/issues/{existing['number']}", {"body": body})
    for issue in issues:
        body = issue.get('body') or ''
        if any(f"<!-- key:{key} -->" in body for key in wanted):
            continue
        patch = {}
        if samples is not None and '<!-- key:git-size -->' in body:
            block = '<!-- storage-samples:' + json.dumps(samples, separators=(',', ':')) + ' -->'
            updated = SAMPLES.sub(lambda _: block, body) if SAMPLES.search(body) else body + '\n' + block
            if updated != body:
                patch['body'] = updated
        if issue['state'] == 'open':
            patch.update(state='closed', state_reason='completed')
        if patch:
            api.json('PATCH', f"/repos/{repo}/issues/{issue['number']}", patch)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--policy", type=Path, default=Path("config/app_ready_storage_policy.json"))
    parser.add_argument("--no-notify", action="store_true")
    args = parser.parse_args()
    policy = json.loads(args.policy.read_text())
    repo = os.environ.get("GITHUB_REPOSITORY", policy["repository"])
    if repo != policy["repository"]:
        raise ValueError("Storage monitor repository differs from approved policy")
    api = GithubStorageApi()
    metadata = api.json("GET", f"/repos/{repo}")
    artifacts = api.pages(f"/repos/{repo}/actions/artifacts", "artifacts")
    now = datetime.now(timezone.utc)
    issues = owned_alerts(api, repo)
    samples = size_samples(issues, policy, now, metadata['size'])
    findings = inspect_health(metadata["size"], artifacts, policy, now, samples)
    if not args.no_notify:
        reconcile_alerts(api, repo, findings, policy["monitor"]["owner"], issues, samples)
    summary = f"## Storage health\n\nGit size: {metadata['size'] / 1024:.1f} MiB. Actions artifacts: {len(artifacts)}. Storage mode: {policy['mode']}.\n\n" + ("\n".join(f"- **{f['level']}**: {f['message']}" for f in findings) or "No configured threshold exceeded.") + "\n"
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as output:
            output.write(summary)
    print(summary)


if __name__ == "__main__":
    main()
