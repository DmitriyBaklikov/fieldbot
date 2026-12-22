import unittest
from datetime import timedelta
from unittest.mock import patch
import test_miniapp as fixtures
from fieldbot.miniapp import confirmations,crew
from fieldbot.miniapp.db import open_db
from fieldbot.store import now


class ConfirmationTests(unittest.TestCase):
    setUp=fixtures.MiniAppTests.setUp
    headers=staticmethod(fixtures.MiniAppTests.headers)

    def prepare(self):
        day=(now().date()+timedelta(days=1)).isoformat()
        ident=self.client.get('/api/me',headers=self.auth['worker']).json()['profile']['id']
        with open_db(self.path) as db:
            db.execute("UPDATE shifts SET state='open' WHERE day=?",(day,))
            db.execute("INSERT OR REPLACE INTO reservations VALUES(?,?,'booked',100)",(day,ident))
        return day,ident

    def test_roles_answers_cancel_and_deduplicate(self):
        day,ident=self.prepare();path='/api/team-confirmations/'+day+'/request'
        for role in ('worker','foreman'):
            self.assertEqual(self.client.post(path,headers=self.auth[role]).status_code,403)
            self.assertEqual(self.client.get('/api/team-confirmations?day='+day,headers=self.auth[role]).status_code,403)
        self.assertEqual(self.client.post(path,headers=self.auth['chief']).status_code,200)
        with open_db(self.path) as db:
            count=db.execute("SELECT count(*) FROM outbox WHERE key LIKE 'confirm-shift:%'").fetchone()[0]
        self.client.post(path,headers=self.auth['chief'])
        with open_db(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM outbox WHERE key LIKE 'confirm-shift:%'").fetchone()[0],count)
        response=self.client.post('/api/my-confirmations/'+day,json={'answer':'declined'},headers=self.auth['worker'])
        self.assertEqual(response.status_code,200,response.text)
        with open_db(self.path) as db:
            self.assertIsNone(db.execute('SELECT 1 FROM reservations WHERE day=? AND profile_id=?',(day,ident)).fetchone())
        rows=self.client.get('/api/team-confirmations?day='+day,headers=self.auth['chief']).json()['people']
        self.assertEqual(next(p for p in rows if p['profile_id']==ident)['status'],'declined')
        self.assertEqual(self.client.post('/api/my-confirmations/'+day,json={'answer':'confirmed'},headers=self.auth['worker']).status_code,409)

    def test_schedule_at_18_and_confirm_keeps_booking(self):
        day,ident=self.prepare()
        with open_db(self.path) as db:
            confirmations.scheduled(db,now().replace(hour=17,minute=59))
            self.assertFalse(confirmations.records(db,day))
            confirmations.scheduled(db,now().replace(hour=18,minute=0))
            self.assertEqual(confirmations.records(db,day)[str(ident)]['status'],'pending')
            confirmations.respond(db,ident,day,'confirmed')
            confirmations.scheduled(db,now().replace(hour=19))
            self.assertEqual(confirmations.records(db,day)[str(ident)]['status'],'confirmed')
            self.assertIsNotNone(db.execute('SELECT 1 FROM reservations WHERE day=? AND profile_id=?',(day,ident)).fetchone())

    def test_queued_users_not_requested_and_other_profile_cannot_answer(self):
        day,ident=self.prepare()
        with open_db(self.path) as db:
            db.execute("UPDATE reservations SET state='queued' WHERE day=? AND profile_id=?",(day,ident))
            confirmations.request(db,day)
            self.assertNotIn(str(ident),confirmations.records(db,day))
        r=self.client.post('/api/my-confirmations/'+day,json={'answer':'confirmed'},headers=self.auth['worker'])
        self.assertEqual(r.status_code,409)
