import sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import refresh_cup_uat as c

class CupTests(unittest.TestCase):
 def raw(self,status='PEN',lid=196):
  return {'league':{'id':lid,'season':2026,'round':'Play-offs'},'fixture':{'id':10,'date':'2026-12-01T18:00:00+00:00','status':{'short':status}},
   'teams':{'home':{'id':1,'name':'A','winner':True},'away':{'id':2,'name':'B','winner':False}},
   'goals':{'home':2,'away':2},'score':{'halftime':{'home':0,'away':1},'fulltime':{'home':1,'away':1},'extratime':{'home':None,'away':None},'penalty':{'home':5,'away':4}}}
 def test_shootout_never_changes_ninety_minute_stats(self):
  f=c.fixture(self.raw(),196,2026);self.assertEqual((f['home90'],f['away90']),(1,1));self.assertEqual(f['homePEN'],5)
 def test_wrong_competition_rejected(self):
  with self.assertRaises(ValueError):c.fixture(self.raw(lid=197),196,2026)
 def test_extra_time_totals_are_not_ninety_minute_stats(self):
  f=c.fixture(self.raw('AET'),196,2026)
  self.assertEqual(c.normalize_stats([{'team':{'id':1},'statistics':[{'type':'Total Shots','value':12}]}],f),{})
 def test_missing_values_stay_missing(self):
  self.assertIsNone(c.number(None));self.assertEqual(c.number(0),0)
 def test_playoff_draw_goes_directly_to_penalties(self):
  calls=[]
  def means(h,a,neutral=False):calls.append((h,a));return (0.,0.)
  winner=c.one_winner(c.random.Random(1),means,1,2)
  self.assertIn(winner,(1,2));self.assertEqual(len(calls),1)
 def test_final_winner_respects_completed_fixture(self):
  f=c.fixture(self.raw(),196,2026)
  self.assertEqual(c.one_winner(c.random.Random(1),lambda *a:(0,0),1,2,f,True,True),1)
 def test_semifinal_aggregate_uses_actual_final_goals(self):
  first=dict(id=1,phase='semi',homeId=2,awayId=1,status='FT',home90=1,away90=0)
  second=dict(id=2,phase='semi',homeId=1,awayId=2,status='AET',home90=1,away90=0,homeFinal=2,awayFinal=0)
  self.assertEqual(c.two_winner(c.random.Random(1),lambda *a:(0,0),1,2,[first,second]),1)
 def test_provider_league_phase_label_is_not_qualifying(self):
  self.assertEqual(c.phase('Greek Cup - 5'),'league')
  self.assertEqual(c.phase('Qualifying Round'),'qualifying')
 def test_incomplete_cup_has_no_invented_probabilities(self):
  self.assertEqual(c.cup_simulation([],[],lambda *a:(1,1))['status'],'unavailable')
 def test_bracket_stage_probability_mass(self):
  fixtures=[]
  for i in range(16):
   for d in (1,3):
    fixtures.append(dict(id=len(fixtures)+1,phase='league',homeId=i+1,awayId=(i+d)%16+1,status='FT',home90=1,away90=0))
  standings=[{'team':{'id':i},'rank':i}for i in range(1,17)]
  result=c.cup_simulation(fixtures,standings,lambda *a:(1.3,1),1000)
  self.assertEqual(result['status'],'ready')
  for field,total in [('playoff',8),('quarter',8),('semi',4),('final',2),('winner',1)]:
   self.assertAlmostEqual(sum(t[field]for t in result['teams']),total)
  self.assertEqual(next(t for t in result['teams']if t['id']==16)['winner'],0)
if __name__=='__main__':unittest.main()
