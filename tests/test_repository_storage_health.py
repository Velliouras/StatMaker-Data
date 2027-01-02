from datetime import datetime, timezone
import unittest
import json
from copy import deepcopy
from scripts.repository_storage_health import inspect_health, reconcile_alerts, size_samples, MARKER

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

    def growth_policy(self):
        p = deepcopy(POLICY)
        p['monitor'].update(warningKiB=1024*1024, criticalKiB=2*1024*1024,
            growth={'warningMiBPerDay':32, 'warningDays':30, 'criticalDays':7,
                    'baseline':{'at':'2026-12-25T12:00:00Z','sizeKiB':800*1024}})
        return p

    def test_growth_warns_before_size_limit_and_escalates_before_exhaustion(self):
        policy = self.growth_policy()
        samples = size_samples([], policy, NOW, 1000*1024)
        finding = inspect_health(1000*1024, [], policy, NOW, samples)[0]
        self.assertEqual('git-growth', finding['key'])
        self.assertEqual('warning', finding['level'])
        samples = size_samples([], policy, NOW, 1800*1024)
        findings = inspect_health(1800*1024, [], policy, NOW, samples)
        self.assertEqual('critical', next(f for f in findings if f['key']=='git-growth')['level'])

    def test_shrinking_or_short_history_does_not_invent_growth(self):
        policy = self.growth_policy()
        for prior in (900*1024, 800*1024):
            samples=[{'at':'2026-12-28T12:00:00+00:00','sizeKiB':prior}]
            self.assertEqual([], inspect_health(800*1024, [], policy, NOW, samples))
        self.assertEqual([], inspect_health(1000*1024, [], policy, NOW,
            [{'at':'2026-12-29T11:00:00+00:00','sizeKiB':1}]))

    def test_measurement_history_is_bounded_and_ignores_invalid_samples(self):
        policy = self.growth_policy()
        history=[{'at':'2026-12-29T12:00:00Z','sizeKiB':900},
                 {'at':'2030-01-01T10:00:00Z','sizeKiB':100},
                 {'at':'bad','sizeKiB':0}, {'at':'2026-12-28','sizeKiB':True}]
        issue={'body':MARKER+'\n<!-- key:git-size -->\n<!-- storage-samples:'+json.dumps(history)+' -->'}
        samples=size_samples([issue],policy,NOW,1000)
        self.assertEqual([{'at':NOW.isoformat(),'sizeKiB':1000}],samples)
        self.assertLessEqual(len(samples),57)

    def test_same_level_measurements_update_without_another_notification(self):
        issue={'number':1,'state':'open','user':{'login':'github-actions[bot]'},
               'body':MARKER+'\n<!-- key:git-size -->\n<!-- level:warning -->'}
        api=Api([issue]); samples=[{'at':NOW.isoformat(),'sizeKiB':1024}]
        reconcile_alerts(api,'a/b',[{'key':'git-size','level':'warning','message':'size'}],
                         'owner',samples=samples)
        self.assertEqual(['PATCH'],[w[0] for w in api.writes])
        self.assertIn('storage-samples:', api.writes[0][2]['body'])

    def test_growth_history_keeps_measuring_after_size_recovers(self):
        issue={'number':1,'state':'closed','user':{'login':'github-actions[bot]'},
               'body':MARKER+'\n<!-- key:git-size -->\n<!-- level:warning -->'}
        api=Api([issue]); samples=[{'at':NOW.isoformat(),'sizeKiB':1023}]
        reconcile_alerts(api,'a/b',[], 'owner',samples=samples)
        self.assertEqual(['PATCH'], [w[0] for w in api.writes])
        self.assertNotIn('state', api.writes[0][2])
        self.assertIn('storage-samples:', api.writes[0][2]['body'])

    def test_low_growth_still_escalates_when_headroom_is_almost_gone(self):
        policy=self.growth_policy(); size=policy['monitor']['criticalKiB']-5*1024
        samples=[{'at':'2026-12-28T12:00:00+00:00','sizeKiB':size-1024}]
        finding=next(f for f in inspect_health(size,[],policy,NOW,samples) if f['key']=='git-growth')
        self.assertEqual('critical',finding['level'])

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
