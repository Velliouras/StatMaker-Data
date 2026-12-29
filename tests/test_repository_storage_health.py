from datetime import datetime, timezone
import unittest
from scripts.repository_storage_health import inspect_health, reconcile_alerts, MARKER

NOW = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)
POLICY = {"monitor": {"warningKiB": 1024, "criticalKiB": 2048,
    "artifactGraceMinutes": 30, "credentialWarningDays": 30, "credentialExpirations": {}}}


class Api:
    def __init__(self, issues=()):
        self.issues, self.writes = list(issues), []
    def pages(self, path):
        return self.issues
    def json(self, method, path, body):
        self.writes.append((method, path, body))


class StorageHealthTest(unittest.TestCase):
    def test_thresholds_are_inclusive_and_never_treat_low_size_as_critical(self):
        self.assertEqual([], inspect_health(1023, [], POLICY, NOW))
        self.assertEqual("warning", inspect_health(1024, [], POLICY, NOW)[0]["level"])
        self.assertEqual("critical", inspect_health(2048, [], POLICY, NOW)[0]["level"])

    def test_old_artifacts_alert_but_completion_cleanup_gets_grace(self):
        old = {"created_at": "2026-12-29T11:00:00Z", "size_in_bytes": 50}
        new = {"created_at": "2026-12-29T11:59:00Z", "size_in_bytes": 50}
        self.assertEqual([], inspect_health(1, [new], POLICY, NOW))
        self.assertEqual("retained-artifacts", inspect_health(1, [old], POLICY, NOW)[0]["key"])

    def test_expiry_warns_before_failure_and_escalates_in_last_week(self):
        p = {"monitor": {**POLICY["monitor"], "credentialExpirations": {"scheduler": "2027-01-03"}}}
        finding = inspect_health(1, [], p, NOW)[0]
        self.assertEqual("critical", finding["level"])
        self.assertIn("5 days", finding["message"])

    def test_repeated_warning_does_not_spam_owner(self):
        issue = {"number": 1, "state": "open", "user": {"login": "github-actions[bot]"}, "body": MARKER + "\n<!-- key:git-size -->\n<!-- level:warning -->"}
        api = Api([issue])
        reconcile_alerts(api, "a/b", [{"key": "git-size", "level": "warning", "message": "size"}], "owner")
        self.assertEqual([], api.writes)

    def test_critical_escalation_notifies_once_and_recovery_closes_issue(self):
        issue = {"number": 1, "state": "open", "user": {"login": "github-actions[bot]"}, "body": MARKER + "\n<!-- key:git-size -->\n<!-- level:warning -->"}
        api = Api([issue])
        reconcile_alerts(api, "a/b", [{"key": "git-size", "level": "critical", "message": "size"}], "owner")
        self.assertEqual(["PATCH", "POST"], [w[0] for w in api.writes])
        api = Api([issue])
        reconcile_alerts(api, "a/b", [], "owner")
        self.assertEqual("closed", api.writes[0][2]["state"])

    def test_unrelated_issues_are_not_modified(self):
        api = Api([{"number": 9, "state": "open", "body": "User issue"}])
        reconcile_alerts(api, "a/b", [], "owner")
        self.assertEqual([], api.writes)

    def test_user_supplied_marker_cannot_suppress_alert(self):
        forged = {"number": 9, "state": "open", "user": {"login": "someone"},
                  "body": MARKER + "\n<!-- key:git-size -->\n<!-- level:critical -->"}
        api = Api([forged])
        reconcile_alerts(api, "a/b", [{"key": "git-size", "level": "critical", "message": "size"}], "owner")
        self.assertEqual("POST", api.writes[0][0])
        self.assertEqual("/repos/a/b/issues", api.writes[0][1])
