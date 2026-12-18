import tempfile,unittest
from pathlib import Path
from datetime import timedelta
from fieldbot.app import App
from fieldbot.store import Store,now

class FakeTelegram:
    def __init__(self):self.messages=[];self.answers=[]
    def send(self,user,text,**kw):self.messages.append((user,text,kw))
    def call(self,method,**kw):
        self.answers.append((method,kw))
        return {'username':'test_bot'} if method=='getMe' else {}

class UITests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.s=Store(str(Path(self.tmp.name)/'db'));self.t=FakeTelegram();self.a=App(self.s,1,self.t)
        for uid,role in [(1,'owner'),(2,'employee'),(3,'admin')]:self.s.db.execute('INSERT INTO users VALUES(?,?,?,1)',(uid,'Тест '+str(uid),role))
        self.day=(now().date()+timedelta(days=2)).isoformat();self.a.v.set_day(1,self.day,True)
    def tearDown(self):self.s.db.close();self.tmp.cleanup()
    def msg(self,uid,text):self.a.handle({'message':{'chat':{'type':'private'},'from':{'id':uid},'text':text}})
    def cb(self,uid,data):self.a.handle({'callback_query':{'id':'test','from':{'id':uid},'data':data}})
    def test_role_specific_home(self):
        self.msg(2,'/start');keyboard=str(self.t.messages[-1][2]);self.assertIn('Записаться',keyboard);self.assertNotIn('Рабочие дни',keyboard)
        self.msg(1,'/start');self.assertIn('Рабочие дни',str(self.t.messages[-1][2]))
    def test_full_booking_cancellation_buttons(self):
        self.cb(2,'ui:book:'+self.day)
        self.assertEqual(self.s.db.execute('SELECT status FROM bookings').fetchone()[0],'booked')
        self.cb(2,'ui:askcancel:'+self.day)
        self.assertEqual(self.s.db.execute('SELECT status FROM bookings').fetchone()[0],'booked')
        self.assertIn('Да, отменить',str(self.t.messages[-1][2]))
        self.cb(2,'ui:cancel:'+self.day)
        self.assertEqual(self.s.db.execute('SELECT status FROM bookings').fetchone()[0],'cancelled')
    def test_forged_owner_callback_rejected(self):
        self.cb(2,'ui:setday:'+self.day+':0')
        self.assertEqual(self.s.db.execute('SELECT working FROM days WHERE date=?',(self.day,)).fetchone()[0],1)
        self.assertTrue(self.t.answers[-1][1]['show_alert'])
    def test_day_change_confirmation(self):
        self.cb(1,'ui:askday:'+self.day+':0')
        self.assertEqual(self.s.db.execute('SELECT working FROM days WHERE date=?',(self.day,)).fetchone()[0],1)
        self.cb(1,'ui:setday:'+self.day+':0')
        self.assertEqual(self.s.db.execute('SELECT working FROM days WHERE date=?',(self.day,)).fetchone()[0],0)
    def test_registration_without_command(self):
        code=self.a.v.invite(1)
        self.msg(50,'/start '+code);self.msg(50,'Иван Тестов')
        row=self.s.db.execute('SELECT name,active FROM users WHERE id=50').fetchone()
        self.assertEqual(tuple(row),('Иван Тестов',0))
        self.cb(1,'ui:approve:50');self.msg(50,'/start')
        self.assertIn('keyboard',self.t.messages[-1][2]['reply_markup'])
    def test_personal_report_no_money(self):
        from fieldbot.reporting import Result
        from decimal import Decimal
        self.a.reports.publish(self.day,[Result(2,'Тест',Decimal('1.25'),Decimal('100'))])
        self.msg(2,'📊 Моя выработка')
        self.assertIn('1,25',self.t.messages[-1][1]);self.assertNotIn('₽',self.t.messages[-1][1])
    def test_calendar_contains_week_navigation_and_days(self):
        self.msg(2,'📅 Записаться на работу')
        buttons=[b for row in self.t.messages[-1][2]['reply_markup']['inline_keyboard'] for b in row]
        self.assertEqual(sum(b['callback_data'].startswith('ui:day:') for b in buttons),7)
        self.assertTrue(any(b['callback_data']=='ui:cal:book:1' for b in buttons))
        self.assertTrue(all(len(b['callback_data'].encode())<=64 for b in buttons))

    def test_owner_test_button_inline_and_first_keyboard_row(self):
        self.msg(1,'/start')
        messages=self.t.messages
        inline=[m for m in messages if 'inline_keyboard' in m[2]['reply_markup']]
        self.assertTrue(any(b['callback_data']=='ui:live:wizard' for m in inline for row in m[2]['reply_markup']['inline_keyboard'] for b in row))
        keyboard=messages[-1][2]['reply_markup']['keyboard']
        self.assertEqual(keyboard[0][0]['text'],'🧪 Проверить весь цикл')
