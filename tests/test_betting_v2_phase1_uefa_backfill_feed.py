"""Source-safe extraction of canonical future UEFA match identities."""
from __future__ import annotations
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from zipfile import ZipFile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts/betting_v2"))
from phase1_uefa_backfill_feed import create_feeds


class CanonicalUefaFeedTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.out=self.root/"feeder"
        d=self.root/"data/statmaker/app_ready"
        d.mkdir(parents=True,exist_ok=True)
        z=d/"fixture.zip"
        with ZipFile(z,"w") as f:
            f.writestr("files/app_ready_odds/source.json",json.dumps({
                "leagues":[
                    {"leagueCode":"CL","matches":[
                        {"canonicalHomeTeam":"Arsenal","canonicalAwayTeam":"Lille",
                         "kickoff":"2026-10-14T20:00:00Z","markets":[{"odd":1.9}]},
                        {"canonicalHomeTeam":"Old","canonicalAwayTeam":"Game",
                         "kickoff":"2026-09-10T20:00:00Z"}]},
                    {"leagueCode":"EL","matches":[{"homeTeam":"Braga","awayTeam":"Ajax",
                      "kickoff":"2026-10-15T20:00:00Z"}]},
                    {"leagueCode":"CONF","matches":[{"homeTeam":"Celtic","awayTeam":"Basel",
                      "kickoff":"2026-10-16T20:00:00Z"}]}
                 ]}))
        manifest={"artifacts":[{"id":"app_ready_betting_bundle",
            "path":"data/statmaker/app_ready/fixture.zip",
            "sha256":hashlib.sha256(z.read_bytes()).hexdigest()}]}
        (d/"update_manifest.json").write_text(json.dumps(manifest),encoding="utf-8")
    def test_all_three_leagues_are_preserved_without_odds(self):
        result=create_feeds(self.root,self.out,
            datetime(2026,10,13,tzinfo=timezone.utc))
        self.assertEqual([result["byLeague"][x]["finalFixtures"] for x in
                         ("CL","EL","UECL")],[1,1,1])
        path=self.out/"champions_league_odds.json"
        row=json.loads(path.read_text(encoding="utf-8"))["matches"][0]
        self.assertEqual(row["canonicalHomeTeam"],"Arsenal")
        self.assertNotIn("markets",row)
        self.assertNotIn("odds",row)
    def test_source_hash_mismatch_fails_closed(self):
        p=self.root/"data/statmaker/app_ready/update_manifest.json"
        m=json.loads(p.read_text(encoding="utf-8"))
        m["artifacts"][0]["sha256"]="bad"
        p.write_text(json.dumps(m),encoding="utf-8")
        with self.assertRaisesRegex(ValueError,"checksum"):
            create_feeds(self.root,self.out,
                datetime(2026,10,13,tzinfo=timezone.utc))
    def test_no_remaining_fixture_does_not_trigger_paid_lookup(self):
        with self.assertRaisesRegex(ValueError,"both empty"):
            create_feeds(self.root,self.out,
                datetime(2027,10,13,tzinfo=timezone.utc))



class InactiveUefaFeedTests(CanonicalUefaFeedTests):
    def test_verified_inactive_scope_preserves_published_history(self):
        target=self.root/'data/statmaker/uefa_team_support_history.json';target.write_text('keep')
        result=create_feeds(self.root,self.out,datetime(2027,10,13,tzinfo=timezone.utc),allow_inactive=True)
        self.assertEqual('inactive',result['status']);self.assertEqual(0,result['apiCalls'])
        self.assertEqual('keep',target.read_text())

    def _replace_bundle(self,payload):
        d=self.root/'data/statmaker/app_ready';z=d/'fixture.zip'
        with ZipFile(z,'w')as archive:archive.writestr('files/app_ready_odds/source.json',json.dumps(payload))
        p=d/'update_manifest.json';m=json.loads(p.read_text());m['artifacts'][0]['sha256']=hashlib.sha256(z.read_bytes()).hexdigest();p.write_text(json.dumps(m))

    def test_missing_canonical_league_and_bad_dates_are_not_inactive(self):
        self._replace_bundle({'leagues':[{'leagueCode':'CL','matches':[]},{'leagueCode':'EL','matches':[]}]})
        with self.assertRaisesRegex(ValueError,'Cannot confirm inactive'):
            create_feeds(self.root,self.out,datetime(2027,10,13,tzinfo=timezone.utc),allow_inactive=True)
        self._replace_bundle({'leagues':[{'leagueCode':code,'matches':
            ([{'homeTeam':'A','awayTeam':'B','kickoff':'corrupt'}]if code=='CL' else [])}for code in ['CL','EL','UECL']]})
        with self.assertRaisesRegex(ValueError,'Cannot confirm inactive'):
            create_feeds(self.root,self.out,datetime(2027,10,13,tzinfo=timezone.utc),allow_inactive=True)

    def test_corrupt_fixture_rows_cannot_claim_a_verified_inactive_scope(self):
        self._replace_bundle({'leagues':[{'leagueCode':code,'matches':['corrupt']if code=='CL' else []}for code in ['CL','EL','UECL']]})
        with self.assertRaisesRegex(ValueError,'Invalid canonical UEFA fixture'):
            create_feeds(self.root,self.out,datetime(2027,10,13,tzinfo=timezone.utc),allow_inactive=True)

    def test_workflow_skips_provider_and_publication_when_inactive(self):
        import yaml
        steps=yaml.safe_load((Path(__file__).resolve().parents[1]/'.github/workflows/uefa-support-backfill.yml').read_text())['jobs']['backfill']['steps']
        self.assertIn('--allow-inactive --github-output',next(s for s in steps if s.get('id')=='participant_feed')['run'])
        for name in ['Backfill only missing UEFA participant history and logos','Validate published support contracts',
                     'Rebuild main update manifest','Commit UEFA support artifacts']:
            self.assertEqual("steps.participant_feed.outputs.active == 'true'",next(s for s in steps if s.get('name')==name)['if'])

    def test_cli_writes_an_explicit_inactive_output(self):
        from unittest.mock import patch
        import phase1_uefa_backfill_feed as source
        output=self.root/'github-output';report=self.root/'report.json'
        args=['exporter','--root',str(self.root),'--feed-dir',str(self.out),'--report',str(report),'--allow-inactive','--github-output',str(output)]
        with patch.object(sys,'argv',args),patch.object(source,'datetime') as clock:
            clock.now.return_value=datetime(2027,10,13,tzinfo=timezone.utc);clock.fromisoformat.side_effect=datetime.fromisoformat
            source.main()
        self.assertEqual('active=false\n',output.read_text())
        self.assertEqual('inactive',json.loads(report.read_text())['status'])

if __name__=="__main__":
    unittest.main()
