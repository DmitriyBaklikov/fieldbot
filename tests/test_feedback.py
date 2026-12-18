import json,tempfile,unittest
from datetime import timedelta
from pathlib import Path
from fieldbot.app import App
from fieldbot.store import Store,now
from fieldbot.service import RuleError
from fieldbot.weather import Decision
from fieldbot.live import Live
from unittest.mock import patch

class Transport:
    def __init__(self):self.messages=[];self.calls=[];self.sequence=0
    def send(self,user,text,**kw):
        self.sequence+=1;self.messages.append((user,text,kw));return {'message_id':self.sequence}
    def call(self,method,**kw):self.calls.append((method,kw));return {}

class FeedbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.s=Store(str(Path(self.tmp.name)/'db'));self.t=Transport();self.a=App(self.s,1,self.t)
        self.s.db.execute("INSERT INTO users VALUES(1,'Владелец','owner',1)")
        self.s.db.execute("INSERT INTO users VALUES(2,'Сотрудник','employee',1)")
        self.day=(now().date()+timedelta(days=1)).isoformat()
    def tearDown(self):self.s.db.close();self.tmp.cleanup()
    def callback(self,uid,data):self.a.handle({'callback_query':{'id':'cb','from':{'id':uid},'data':data}})
    def test_calendar_has_exactly_three_icons_even_when_booked(self):
        yesterday=(now().date()-timedelta(days=1)).isoformat()
        self.a.v.set_day(1,self.day,True,False)
        self.s.db.execute("INSERT INTO bookings VALUES(2,?,'confirmed','')",(self.day,))
        for week in (0,1):
            self.a.ui.calendar(2,'my',week)
            rows=self.t.messages[-1][2]['reply_markup']['inline_keyboard']
            for row in rows:
                for b in row:
                    if not b['callback_data'].startswith('ui:day:'):continue
                    day=b['callback_data'].split(':')[-1]
                    icon=b['text'].split()[0]
                    expected='🔒' if day<now().date().isoformat() else ('🟢' if day==self.day else '🔴')
                    self.assertEqual(icon,expected)
    def test_weather_changes_automatic_day_and_edits_existing_calendar(self):
        self.a.v.set_day(1,self.day,False,False)
        self.a.ui.calendar(1,'manage',0)
        original=self.t.messages[-1][2]['reply_markup']
        self.a.v.weather(self.day,Decision(True,False,(),()))
        self.a.ui.refresh_calendars()
        edits=[kw for method,kw in self.t.calls if method=='editMessageText']
        self.assertTrue(edits)
        if any(self.day in b['callback_data'] for row in edits[-1]['reply_markup']['inline_keyboard'] for b in row):
            label=next(b['text'] for row in edits[-1]['reply_markup']['inline_keyboard'] for b in row if self.day in b['callback_data'])
            self.assertTrue(label.startswith('🟢'))
        self.assertEqual(self.s.db.execute('SELECT working FROM days WHERE date=?',(self.day,)).fetchone()[0],1)
    def test_manual_override_keeps_priority(self):
        self.a.v.set_day(1,self.day,False,True,'Выходной владельца')
        self.a.v.weather(self.day,Decision(True,False,(),()))
        self.assertEqual(self.s.db.execute('SELECT working FROM days WHERE date=?',(self.day,)).fetchone()[0],0)
    def test_request_delivered_with_accept_and_reject_buttons(self):
        code=self.a.v.invite(1);self.a.v.register(50,code,'Новый Человек')
        self.a.tick()
        request=next(m for m in self.t.messages if 'Новая заявка' in m[1])
        callbacks=[b['callback_data'] for row in request[2]['reply_markup']['inline_keyboard'] for b in row]
        self.assertIn('ui:requestapprove:50',callbacks);self.assertIn('ui:requestreject:50',callbacks)
        self.assertNotIn('/approve',request[1])
        self.callback(1,'ui:requestapprove:50')
        self.assertEqual(self.s.db.execute('SELECT active FROM users WHERE id=50').fetchone()[0],1)
        self.a.tick()
        accepted=next(m for m in self.t.messages if m[0]==50)
        self.assertEqual(accepted[2]['reply_markup']['inline_keyboard'][0][0]['callback_data'],'ui:home')
    def test_rejected_request_cannot_be_accepted_from_old_message(self):
        self.a.v.register(50,self.a.v.invite(1),'Новый Человек')
        self.a.v.reject_request(1,50)
        with self.assertRaises(RuleError):self.a.v.approve(1,50)
        self.assertEqual(self.s.db.execute('SELECT active FROM users WHERE id=50').fetchone()[0],0)
    def test_fresh_workers_replace_old_cache(self):
        live=Live(self.a)
        self.s.db.execute("INSERT INTO external_workers VALUES('old','Старый','old@example.test')")
        data=[{'id':'240','attributes':{'first_name':'Кликер','last_name':'788','email':'5607788@dw.ai'}}]
        with patch.object(live,'pages',return_value=data) as call:
            live.sync_workers(force=True)
            self.assertEqual(call.call_args.args[0],'agrooperations/workers')
        self.assertEqual(self.s.db.execute('SELECT email FROM external_workers').fetchone()[0],'5607788@dw.ai')
        self.assertFalse(self.s.db.execute("SELECT 1 FROM external_workers WHERE id='old'").fetchone())
