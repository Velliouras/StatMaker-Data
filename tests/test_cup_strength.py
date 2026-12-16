import math,sys,unittest
from pathlib import Path
from datetime import datetime,timezone
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import cup_strength as c

class StrengthTests(unittest.TestCase):
 def row(self,id,h,a,x,y,league=197,season=2026,date=None,status='FT'):
  return dict(league=dict(id=league,season=season),fixture=dict(id=id,date=date or f'2026-01-{id:02d}T12:00:00Z',status=dict(short=status)),teams=dict(home=dict(id=h),away=dict(id=a)),score=dict(fulltime=dict(home=x,away=y)))
 def test_equal_records_in_different_divisions_are_not_equal_strength(self):
  rows=[]
  for i in range(1,11):
   rows += [self.row(i,1,2,1,1),self.row(10+i,3,4,1,1,494)]
  m,r,n=c.build_model(rows,{197:1500,494:1400})
  self.assertGreater(r[1],r[3]);self.assertGreater(m(1,3,True)[0],m(1,3,True)[1])
 def test_real_upsets_can_override_the_initial_division_prior(self):
  rows=[self.row(i,3,1,3,0,199) for i in range(1,20)]
  rows += [self.row(21,1,2,None,None,status='NS'),self.row(22,3,4,None,None,494,status='NS')]
  m,r,n=c.build_model(rows,{197:1500,494:1400})
  self.assertGreater(r[3],r[1]);self.assertGreater(m(3,1,True)[0],m(3,1,True)[1])
 def test_duplicate_rows_do_not_inflate_form_or_sample(self):
  rows=[self.row(1,1,2,2,1)]
  a=c.build_model(rows,{197:1500});b=c.build_model(rows*2,{197:1500})
  self.assertEqual(a[1:],b[1:]);self.assertEqual(a[0](1,2),b[0](1,2))
 def test_future_completed_rows_do_not_leak_into_a_prediction(self):
  rows=[self.row(1,1,2,1,1),self.row(2,1,2,8,0)]
  m,r,n=c.build_model(rows,{197:1500},datetime(2026,1,1,23,tzinfo=timezone.utc))
  self.assertEqual(n[1],1);self.assertEqual(m.model_info['trainingFixtures'],1)
 def test_no_team_name_or_rank_is_used_to_assign_strength(self):
  a=[self.row(i,1,2,2,1) for i in range(1,5)]
  b=[self.row(i,101,102,2,1) for i in range(1,5)]
  ma,ra,na=c.build_model(a,{197:1500});mb,rb,nb=c.build_model(b,{197:1500})
  self.assertEqual(ma(1,2),mb(101,102))
 def test_unknown_teams_have_bounded_finite_means_and_no_fake_samples(self):
  m,r,n=c.build_model([],{197:1500,494:1400})
  self.assertTrue(all(.15<=v<=4.5 and math.isfinite(v) for v in m(9,10)))
  self.assertEqual(n[9],0)
 def test_shootout_and_extra_time_totals_do_not_replace_full_time_goals(self):
  row=self.row(1,1,2,0,0,status='PEN');row['goals']={'home':6,'away':5};row['score']['penalty']={'home':6,'away':5}
  m,r,n=c.build_model([row],{197:1500});self.assertEqual(n[1],1)
  self.assertLess(m(1,2)[0],2)
 def test_known_unplayed_top_flight_team_keeps_its_verified_division_prior(self):
  rows=[self.row(1,1,2,None,None,status='NS'),self.row(2,3,4,None,None,494,status='NS')]
  m,r,n=c.build_model(rows,{197:1500,494:1400})
  self.assertEqual(r[1],1500);self.assertEqual(r[3],1400)
  self.assertEqual(n[1],0);self.assertGreater(m(1,3,True)[0],m(1,3,True)[1])
if __name__=='__main__':unittest.main()
