import unittest,tempfile
from pathlib import Path
from datetime import timedelta
from fieldbot.store import Store,now
from fieldbot.service import Service,RuleError
from fieldbot.workflows import Workflows
from fieldbot.planning import Assignment

class FakeAdapter:
    def __init__(self,fail=False):self.calls=[];self.fail=fail
    def assign(self,day,assignment,key):
        self.calls.append(key)
        if self.fail:raise TimeoutError()
        return 'external-id'

class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.s=Store(str(Path(self.tmp.name)/'db'))
        self.v=Service(self.s,1);self.day=(now().date()+timedelta(days=1)).isoformat()
        for uid in (1,2):self.s.db.execute("INSERT INTO users VALUES(?,?,'employee',1)",(uid,str(uid)))
        self.v.set_day(1,self.day,True)
        self.s.db.execute("INSERT INTO bookings VALUES(?,?,'confirmed','')",(2,self.day))
        self.a=FakeAdapter();self.f=Workflows(self.v,self.a)
    def tearDown(self):self.s.db.close();self.tmp.cleanup()
    def test_owner_approval_then_external_success(self):
        rev=self.f.save_draft(1,self.day,[Assignment(2,'788','order')])
        with self.assertRaises(RuleError):self.f.approve(2,self.day,rev)
        self.f.approve(1,self.day,rev);self.f.process();self.f.process()
        self.assertEqual(len(self.a.calls),1)
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM outbox WHERE event_key LIKE 'plan:%'").fetchone()[0],1)
    def test_stale_roster_rejected(self):
        rev=self.f.save_draft(1,self.day,[Assignment(2,'788','order')])
        self.v.cancel(2,self.day)
        with self.assertRaises(RuleError):self.f.approve(1,self.day,rev)
    def test_uncertain_write_not_blindly_retried(self):
        self.a.fail=True
        rev=self.f.save_draft(1,self.day,[Assignment(2,'788','order')]);self.f.approve(1,self.day,rev)
        self.f.process();self.f.process()
        self.assertEqual(len(self.a.calls),1)
        self.assertEqual(self.s.db.execute('SELECT state FROM external_writes').fetchone()[0],'uncertain')
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM outbox WHERE event_key LIKE 'plan:%'").fetchone()[0],0)
    def test_cancellation_after_approval_blocks_announcement(self):
        rev=self.f.save_draft(1,self.day,[Assignment(2,'788','order')]);self.f.approve(1,self.day,rev)
        self.v.set_day(1,self.day,False);self.f.process()
        self.assertEqual(len(self.a.calls),0)
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM outbox WHERE event_key LIKE 'plan:%'").fetchone()[0],0)
