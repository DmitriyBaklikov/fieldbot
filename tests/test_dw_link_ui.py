import unittest
from dataclasses import replace
from unittest.mock import patch
from fastapi.testclient import TestClient
import test_miniapp as fixtures
from fieldbot.miniapp.server import create_app
from fieldbot.miniapp.db import open_db


class DWLinkTests(unittest.TestCase):
    headers=staticmethod(fixtures.MiniAppTests.headers)

    def setUp(self):
        fixtures.MiniAppTests.setUp(self)
        self.client=TestClient(create_app(replace(self.config,dw_tenant_id='56,57')))
        self.worker=self.client.get('/api/me',headers=self.auth['worker']).json()['profile']['id']
        self.foreman=self.client.get('/api/me',headers=self.auth['foreman']).json()['profile']['id']
        self.people=[{'tenant_id':t,'dw_person_id':'192','full_name':'Кликер '+t,'hectares':'1.23'} for t in ('56','57')]

    def test_links_chief_only_separate_wineries_and_conflict(self):
        path='/api/dw/profile-links/'+str(self.worker)
        for role in ('worker','foreman'):
            self.assertEqual(self.client.get(path,headers=self.auth[role]).status_code,403)
            self.assertEqual(self.client.put(path,json={'tenant_id':'56','dw_person_id':'192'},headers=self.auth[role]).status_code,403)
        with patch('fieldbot.miniapp.digital_winery.DigitalWineryGroup.people',return_value=self.people):
            for t in ('56','57'):
                result=self.client.put(path,json={'tenant_id':t,'dw_person_id':'192','day':self.today},headers=self.auth['chief'])
                self.assertEqual(result.status_code,200,result.text)
            conflict=self.client.put('/api/dw/profile-links/'+str(self.foreman),json={'tenant_id':'56','dw_person_id':'192','day':self.today},headers=self.auth['chief'])
            self.assertEqual(conflict.status_code,409)
            bad=self.client.put(path,json={'tenant_id':'56','dw_person_id':'999','day':self.today},headers=self.auth['chief'])
            self.assertEqual(bad.status_code,409)
        result=self.client.get(path,headers=self.auth['chief']).json()
        self.assertEqual([w['dw_person_id'] for w in result['wineries']],['192','192'])
        self.assertEqual(result['wineries'][0]['full_name'],'Кликер 56')

    def test_personal_only_own_rows_and_dedup(self):
        with open_db(self.path) as db:
            db.execute('UPDATE accounts SET private_chat=1')
            db.execute('INSERT INTO dw_tenant_person_links VALUES(?,?,?)',(self.worker,'56','192'))
            db.execute("INSERT INTO outbox(key,platform,remote_id,body) VALUES('unrelated','demo','other','Не отправлять')")
        payload={'wineries':[{'date':self.today,'tenant_id':t,'tenant_name':t,'people':[
            {'dw_person_id':pid,'hectares':ha} for pid,ha in [('192','1.23'),('999','99')]]} for t in ('56','57')]}
        with patch('fieldbot.miniapp.digital_winery.DigitalWineryGroup.report_daily',return_value=payload):
            for _ in range(2):
                r=self.client.post('/api/my-production-report',json={'day':self.today},headers=self.auth['worker'])
                self.assertEqual(r.status_code,200,r.text)
        with open_db(self.path) as db:
            rows=db.execute("SELECT body FROM outbox WHERE key LIKE 'personal-request:%'").fetchall()
            self.assertEqual(db.execute("SELECT status FROM outbox WHERE key LIKE 'personal-request:%'").fetchone()['status'],'sent')
            self.assertEqual(db.execute("SELECT status FROM outbox WHERE key='unrelated'").fetchone()['status'],'pending')
        self.assertEqual(len(rows),1)
        self.assertIn('1,23',rows[0]['body'])
        self.assertNotIn('99',rows[0]['body'])
        self.assertIn('57: кликер не привязан',rows[0]['body'])
        self.assertNotIn('₽',rows[0]['body'])

    def test_missing_binding_and_future_rejected_before_dw(self):
        with patch('fieldbot.miniapp.digital_winery.DigitalWineryGroup.report_daily') as dw:
            for day in (self.today,'2999-01-01'):
                r=self.client.post('/api/my-production-report',json={'day':day},headers=self.auth['worker'])
                self.assertEqual(r.status_code,409,r.text)
            dw.assert_not_called()
