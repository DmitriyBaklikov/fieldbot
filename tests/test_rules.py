import tempfile,unittest
from datetime import datetime,timedelta
from decimal import Decimal
from pathlib import Path
from fieldbot.weather import Hour,evaluate
from fieldbot.store import Store,TZ,now
from fieldbot.service import Service,RuleError
from fieldbot.planning import Order,propose,PlanningConflict
from fieldbot.reporting import Reports,Result,comment

class WeatherTests(unittest.TestCase):
    def hours(self,**changes):return [Hour(h,changes.get('temperature',15),changes.get('wind',2),changes.get('gust',3),changes.get('rain',0),changes.get('snow_water',0),changes.get('thunder',False)) for h in range(6,18)]
    def test_exact_boundaries(self):
        for args in ({'temperature':-10},{'temperature':35},{'wind':10},{'gust':10},{'snow_water':2}):
            with self.subTest(args=args):self.assertFalse(evaluate(self.hours(**args)).working)
    def test_mean_temperature_not_minimum(self):
        h=self.hours();h[3]=Hour(9,-15,2,3,0,0)
        self.assertTrue(evaluate(h).working)
    def test_peak_gust_not_mean(self):
        h=self.hours();h[3]=Hour(9,15,2,10,0,0)
        self.assertFalse(evaluate(h).working)
    def test_rain_decimal_boundary_and_late(self):
        h=self.hours();h[0]=Hour(6,15,2,3,.1,0)
        self.assertTrue(evaluate(h).late)
        h[6]=Hour(12,15,2,3,.1,0)
        self.assertFalse(evaluate(h).working)
    def test_snow_mean_thunder_warning(self):
        h=self.hours(thunder=True);h[3]=Hour(9,15,2,3,0,3)
        d=evaluate(h);self.assertTrue(d.working);self.assertTrue(d.warnings)
    def test_missing_and_nan(self):
        with self.assertRaises(ValueError):evaluate(self.hours()[:-1])
        with self.assertRaises(ValueError):evaluate(self.hours(temperature=float('nan')))

class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.s=Store(str(Path(self.tmp.name)/'test.db'));self.v=Service(self.s,1)
        for uid in range(1,14):self.s.db.execute('INSERT INTO users VALUES(?,?,?,1)',(uid,str(uid),'owner' if uid==1 else 'employee'))
        self.day=(now().date()+timedelta(days=1)).isoformat();self.v.set_day(1,self.day,True)
        self.early=datetime.combine(now().date(),datetime.min.time(),TZ).replace(hour=12)
    def tearDown(self):self.s.db.close();self.tmp.cleanup()
    def test_capacity_queue_and_notification(self):
        for uid in range(1,11):self.assertEqual(self.v.book(uid,self.day,self.early),'booked')
        self.assertEqual(self.v.book(11,self.day,self.early),'waiting')
        self.v.cancel(1,self.day)
        self.assertEqual(self.v.book(11,self.day,self.early),'booked')
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM bookings WHERE status='booked'").fetchone()[0],10)
    def test_late_requires_resource_and_reserves(self):
        at=self.early.replace(hour=23)
        with self.assertRaises(RuleError):self.v.book(2,self.day,at)
        self.s.db.execute('INSERT INTO resources(date,clicker,work_order) VALUES(?,?,?)',(self.day,'788','order1'))
        self.assertEqual(self.v.book(2,self.day,at),'confirmed')
        with self.assertRaises(RuleError):self.v.book(3,self.day,at)
        with self.assertRaises(RuleError):self.v.book(3,self.day,at+timedelta(hours=1))
    def test_confirm_deadline_and_manual_priority(self):
        self.v.book(2,self.day,self.early)
        with self.assertRaises(RuleError):self.v.confirm(2,self.day,self.early.replace(hour=22))
        self.v.weather(self.day,evaluate([Hour(h,-20,1,1,0,0) for h in range(6,18)]))
        self.assertEqual(self.s.db.execute('SELECT working FROM days').fetchone()[0],1)
    def test_owner_permissions_and_reopen(self):
        with self.assertRaises(RuleError):self.v.set_day(2,self.day,False)
        self.v.book(2,self.day,self.early);self.v.set_day(1,self.day,False);self.v.set_day(1,self.day,True)
        self.assertEqual(self.s.db.execute('SELECT status FROM bookings').fetchone()[0],'day_cancelled')
        self.assertEqual(self.v.book(2,self.day,self.early),'booked')
    def test_invite_single_use(self):
        code=self.v.invite(1);self.v.register(100,code,'Тест Тестов')
        with self.assertRaises(RuleError):self.v.register(101,code,'Другой Тестов')
        with self.assertRaises(RuleError):self.v.book(100,self.day,self.early)
    def test_report_idempotency_payment_only_update(self):
        r=Reports(self.s);x=Result(2,'Иван',Decimal('1.255'),Decimal('0'))
        self.assertTrue(r.publish(self.day,[x]));self.assertFalse(r.publish(self.day,[x]))
        changed=Result(2,'Иван',x.hectares,Decimal('100'))
        with self.assertRaises(ValueError):r.publish(self.day,[changed])
        r.publish(self.day,[changed],manual=True)
        messages=self.s.db.execute("SELECT body FROM outbox WHERE recipient=2 AND report=1").fetchall()
        self.assertEqual(len(messages),1);self.assertNotIn('₽',messages[0][0])
        self.assertNotIn('₽',comment(self.day,[changed]))

class PlanningTests(unittest.TestCase):
    def test_last_user_keeps_clicker_and_neighbors(self):
        result=propose([2,1],['a','b'],{'a':2},{'a':Order('old','x')},[Order('new','y')],{'x':['y'],'y':['x']})
        self.assertEqual((result[0].user,result[0].clicker,result[0].order),(2,'a','old'))
        self.assertEqual(result[1].order,'new')
    def test_shortage_blocks_draft(self):
        with self.assertRaises(PlanningConflict):propose([1],['a'],{}, {},[],{})

if __name__=='__main__':unittest.main()
