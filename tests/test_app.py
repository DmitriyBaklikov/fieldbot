import unittest,tempfile
from datetime import datetime,timedelta
from unittest.mock import patch
from pathlib import Path
from fieldbot.app import App
from fieldbot.store import Store,TZ

class TelegramFake:
    def __init__(self):self.messages=[]
    def send(self,user,text,**kw):self.messages.append((user,text,kw))
    def call(self,*args,**kw):return {}

class AppTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.s=Store(str(Path(self.tmp.name)/'db'));self.t=TelegramFake();self.a=App(self.s,1,self.t)
        self.s.db.execute("INSERT INTO users VALUES(1,'Владелец','owner',1)")
        self.s.db.execute("INSERT INTO users VALUES(2,'Иван','employee',1)")
    def tearDown(self):self.s.db.close();self.tmp.cleanup()
    def message(self,user,text):self.a.handle({'message':{'chat':{'type':'private'},'from':{'id':user},'text':text}})
    def test_owner_action_rejected_for_employee(self):
        self.message(2,'/day 2099-01-01 on')
        self.assertIn('владельцу',self.t.messages[-1][1])
        self.assertEqual(self.s.db.execute('SELECT count(*) FROM days').fetchone()[0],0)
    def test_report_deferred_but_operational_sent(self):
        self.s.send('report',2,'Дневной отчёт',True);self.s.send('operation',2,'Изменение графика')
        with patch('fieldbot.app.now',return_value=datetime(2026,12,10,22,0,tzinfo=TZ)):self.a.tick()
        self.assertEqual([x[1] for x in self.t.messages],['Изменение графика'])
        with patch('fieldbot.app.now',return_value=datetime(2026,12,11,9,0,tzinfo=TZ)):self.a.tick();self.a.tick()
        self.assertEqual([x[1] for x in self.t.messages],['Изменение графика','Дневной отчёт'])
    def test_closure_idempotent(self):
        self.s.db.execute("INSERT INTO days VALUES('2026-12-11',1,0,'',1)")
        self.s.db.execute("INSERT INTO bookings VALUES(2,'2026-12-11','booked','')")
        with patch('fieldbot.app.now',return_value=datetime(2026,12,10,22,0,tzinfo=TZ)):self.a.tick();self.a.tick()
        self.assertEqual(self.s.db.execute('SELECT status FROM bookings').fetchone()[0],'unconfirmed')
        self.assertEqual(len(self.t.messages),1)
