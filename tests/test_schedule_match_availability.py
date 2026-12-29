import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from schedule_match_availability import schedule_rows, merge_rows, refresh, refresh_coverage, availability_status, publish

NOW = dt.datetime.fromisoformat("2026-12-18T14:47:00+00:00")
class FakeApi:
    def __init__(self, maximum, result):
        self.remaining = maximum
        self.calls = []
        self.result = result
    def get(self, path, params):
        if not self.remaining:
            raise AssertionError("Exceeded existing API cap")
        self.remaining -= 1
        self.calls.append((path, params))
        return self.result(path, params)

class ScheduleAvailabilityTest(unittest.TestCase):
    def row(self, fixture, code, home, away, kickoff, a, b):
        return dict(fixtureId=fixture, leagueCode=code, kickoff=kickoff, homeTeam=home,
                    awayTeam=away, homeTeamId=a, awayTeamId=b)
    def test_schedule_only_verified_fixture_ids_get_injuries_with_shared_budget(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)
            cases=[(1575257,"D1","Bayern München","Werder Bremen","2026-12-18T19:30:00+00:00",157,162),
                   (1593392,"G1","Panathinaikos","Iraklis 1908","2026-12-20T15:30:00+00:00",617,17991)]
            contract="statmaker-league-tables-v1"
            (path/"index.json").write_text(json.dumps({"contract":contract,"leagues":[{"leagueCode":r[1],"season":2026} for r in cases]}))
            for fid,code,home,away,when,a,b in cases:
                row=dict(fixture_id=fid,date_utc=when,home_team=home,away_team=away,home_team_id=a,away_team_id=b,status="NS")
                (path/f"{code}.json").write_text(json.dumps(dict(contract=contract,leagueCode=code,season=2026,fixtures=[row])))
            rows=merge_rows(schedule_rows(path,NOW),[],[],NOW)
            self.assertEqual({r["fixtureId"] for r in rows},{1575257,1593392})
            api=FakeApi(1,lambda path,params:[{"fixture":{"id":1593392},"team":{"id":617},"player":{"id":10,"name":"Verified","type":"Missing Fixture","reason":"Injury"}}])
            report=dict(scheduleInjuryFixturesRefreshed=0,scheduleConfirmedLineups=0)
            refresh(rows,api,NOW,lambda _: {},report)
            self.assertEqual(len(api.calls),1)
            self.assertEqual(api.calls[0][0],"/injuries")
            self.assertIn("1575257",api.calls[0][1]["ids"])
            self.assertIn("1593392",api.calls[0][1]["ids"])
            self.assertEqual(next(r for r in rows if r["fixtureId"]==1593392)["injuries"][0]["playerId"],10)
            refresh(rows,api,NOW,lambda _: {},report)
            self.assertEqual(len(api.calls),1)
    def test_failed_or_unqueried_not_empty_and_budget_not_exceeded(self):
        rows=[self.row(i,"D1","A","B","2026-12-19T13:00:00Z",1,2) for i in range(1,45)]
        api=FakeApi(1,lambda *_:None)
        report=dict(scheduleInjuryFixturesRefreshed=0,scheduleConfirmedLineups=0)
        refresh(rows,api,NOW,lambda _: {},report)
        self.assertEqual(len(api.calls),1)
        self.assertTrue(all("injuries" not in r for r in rows))
    def test_greek_empty_batch_retried_by_league_date_and_keeps_exact_fixture(self):
        row=self.row(1593392,"G1","Panathinaikos","Iraklis","2026-12-20T15:30:00Z",617,17991)
        row.update(providerLeagueId=197,providerSeason=2026,injuries=[],injuriesQueriedAt="2026-12-18T14:00:00Z")
        api=FakeApi(1,lambda path,params:[
            {"fixture":{"id":1593392},"team":{"id":617},"player":{"id":10,"name":"Verified","type":"Missing Fixture"}},
            {"fixture":{"id":99},"team":{"id":617},"player":{"id":11,"name":"Wrong fixture"}},
            {"fixture":{"id":1593392},"team":{"id":999},"player":{"id":12,"name":"Wrong team"}}])
        report=dict(scheduleInjuryFixturesRefreshed=0,scheduleConfirmedLineups=0)
        refresh([row],api,NOW,lambda _: {},report)
        self.assertEqual(api.calls[0],("/injuries",{"league":197,"season":2026,"date":"2026-12-20","timezone":"UTC"}))
        self.assertEqual([p["playerId"] for p in row["injuries"]],[10])
        self.assertEqual(report["greekInjuryRetryFixturesWithData"],1)
        self.assertEqual(len(api.calls),1)
    def test_greek_retry_empty_is_throttled_and_no_invented_players(self):
        row=self.row(1593392,"G1","Panathinaikos","Iraklis","2026-12-20T15:30:00Z",617,17991)
        row.update(providerLeagueId=197,providerSeason=2026,injuries=[],injuriesQueriedAt="2026-12-18T14:00:00Z")
        api=FakeApi(2,lambda *_:[])
        report=dict(scheduleInjuryFixturesRefreshed=0,scheduleConfirmedLineups=0)
        refresh([row],api,NOW,lambda _: {},report)
        refresh([row],api,NOW+dt.timedelta(minutes=1),lambda _: {},report)
        self.assertEqual(len(api.calls),1)
        self.assertEqual(row["injuries"],[])
        self.assertEqual(report["greekInjuryRetryFixturesWithData"],0)
    def test_unchanged_fixture_reuses_betting_cache_and_rejects_rescheduled(self):
        row=self.row(42,"D1","A","B","2026-12-19T13:00:00Z",1,2)
        old={**row,"injuriesQueriedAt":"2026-12-18T13:00:00Z","injuries":[]}
        self.assertEqual(merge_rows([row],[old],[],NOW)[0]["injuries"],[])
        moved={**row,"kickoff":"2026-12-19T15:00:00Z"}
        self.assertNotIn("injuries",merge_rows([moved],[old],[old],NOW)[0])
class CoverageStateTest(unittest.TestCase):
    def row(self):
        return dict(fixtureId=42,leagueCode="G1",kickoff="2026-12-19T13:00:00Z",homeTeam="A",awayTeam="B",
                    homeTeamId=1,awayTeamId=2,providerLeagueId=197,providerSeason=2026,providerCountry="Greece",
                    injuriesQueriedAt="2026-12-18T14:00:00Z",injuries=[])

    def test_empty_is_not_no_absences_until_coverage_is_verified(self):
        row=self.row();availability_status(row,NOW)
        self.assertEqual("unavailable",row["injuriesStatus"])
        row["injuriesCoverage"]=False;availability_status(row,NOW)
        self.assertEqual("unavailable",row["injuriesStatus"])
        row["injuriesCoverage"]=True;availability_status(row,NOW)
        self.assertEqual("available",row["injuriesStatus"])
        row["injuriesQueriedAt"]="2026-12-16T14:00:00Z";availability_status(row,NOW)
        self.assertEqual("unavailable",row["injuriesStatus"])

    def test_one_country_query_covers_both_greek_divisions_and_is_cached(self):
        a=self.row();b={**a,"fixtureId":43,"leagueCode":"G2","providerLeagueId":494}
        def result(path,params):
            self.assertEqual("/leagues",path)
            self.assertEqual({"country":"Greece","season":2026},params)
            return [{"league":{"id":197},"seasons":[{"year":2026,"coverage":{"injuries":True}}]},
                    {"league":{"id":494},"seasons":[{"year":2026,"coverage":{"injuries":False}}]}]
        api=FakeApi(1,result);coverage={};report={}
        refresh_coverage([a,b],api,NOW,coverage,report)
        self.assertIs(True,a["injuriesCoverage"]);self.assertIs(False,b["injuriesCoverage"])
        refresh_coverage([a,b],api,NOW+dt.timedelta(minutes=1),coverage,report)
        self.assertEqual(1,len(api.calls))
        self.assertEqual({"197:2026","494:2026"},set(coverage))

    def test_wrong_season_and_failed_coverage_never_claim_empty_is_verified(self):
        row=self.row();coverage={};report={}
        api=FakeApi(1,lambda *_:[{"league":{"id":197},"seasons":[{"year":2025,"coverage":{"injuries":True}}]}])
        refresh_coverage([row],api,NOW,coverage,report)
        self.assertNotIn("injuriesCoverage",row)
        availability_status(row,NOW);self.assertEqual("unavailable",row["injuriesStatus"])
        refresh_coverage([row],api,NOW,coverage,report)
        self.assertEqual(1,len(api.calls))

    def test_known_unsupported_league_does_not_spend_on_injury_retries(self):
        row=self.row();coverage={"197:2026":{"supported":False,"checkedAt":"2026-12-18T14:00:00Z"}}
        api=FakeApi(1,lambda *_:self.fail("Unnecessary provider request"))
        refresh([row],api,NOW,lambda _: {},dict(scheduleInjuryFixturesRefreshed=0,scheduleConfirmedLineups=0),coverage)
        self.assertEqual([],api.calls)
        availability_status(row,NOW);self.assertEqual("unavailable",row["injuriesStatus"])

    def test_odds_only_greek_fixture_uses_registry_metadata_for_coverage_query(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);directory=root/"priority_refresh";directory.mkdir()
            (root/"domestic_live_july_registry.json").write_text(json.dumps({"leagues":[{"leagueCode":"G1","apiFootballLeagueId":197,"targetApiSeason":"2026","country":"Greece"}]}))
            row=self.row()
            for k in ("providerLeagueId","providerSeason","providerCountry"):row.pop(k)
            api=FakeApi(1,lambda *_:[{"league":{"id":197},"seasons":[{"year":2026,"coverage":{"injuries":False}}]}])
            output=root/"schedule_match_availability.json"
            publish(directory,output,{"matchMappings":{"42":row}},api,NOW,lambda _: {},{})
            snapshot=json.loads(output.read_text());value=snapshot["fixtures"][0]
            self.assertEqual(197,value["providerLeagueId"])
            self.assertEqual(2026,value["providerSeason"])
            self.assertEqual("unavailable",value["injuriesStatus"])
            self.assertEqual(1,len(api.calls))

if __name__=="__main__":
    unittest.main()

