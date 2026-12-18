import unittest
from datetime import timedelta
import test_miniapp as fixtures
from fieldbot.miniapp.db import open_db
from fieldbot.miniapp import crew
from fieldbot.store import now


class FeedbackTests(unittest.TestCase):
    setUp = fixtures.MiniAppTests.setUp
    headers = staticmethod(fixtures.MiniAppTests.headers)
    signed = fixtures.MiniAppTests.signed

    def guest(self, remote_id=7001):
        token=self.client.post('/api/session',json={'platform':'max','init_data':self.signed('max',remote_id)}).json()['token']
        with open_db(self.path) as db:
            crew.connect_account(db,('max',str(remote_id)),private=True)
        return self.headers(token)

    def test_phone_link_requires_owner_confirmation_and_preserves_profile(self):
        with open_db(self.path) as db:
            db.execute("UPDATE profiles SET phone='+79001234567' WHERE id=1")
        guest=self.guest()
        response=self.client.post('/api/phone-links',headers=guest,json={'phone':'8 (900) 123-45-67'})
        self.assertEqual(response.status_code,200,response.text)
        self.assertIsNone(self.client.get('/api/me',headers=guest).json()['profile'])
        owner=self.auth['worker']
        pending=self.client.get('/api/phone-links',headers=owner).json()
        self.assertEqual(len(pending),1)
        request=pending[0]['id']
        self.assertEqual(self.client.post(f'/api/phone-links/{request}/approve',headers=self.auth['chief']).status_code,404)
        self.assertEqual(self.client.post(f'/api/phone-links/{request}/approve',headers=owner).status_code,200)
        self.assertEqual(self.client.get('/api/me',headers=guest).json()['profile']['id'],1)
        self.assertEqual(self.client.get('/api/me',headers=guest).json()['profile']['role'],'worker')
        self.assertEqual(self.client.post(f'/api/phone-links/{request}/approve',headers=owner).status_code,404)
        with open_db(self.path) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM profiles').fetchone()[0],3)

    def test_phone_link_expiry_rejection_and_duplicate_platform(self):
        with open_db(self.path) as db:
            db.execute("UPDATE profiles SET phone='+79001234567' WHERE id=1")
        guest=self.guest()
        self.client.post('/api/phone-links',headers=guest,json={'phone':'+79001234567'}).raise_for_status()
        owner=self.auth['worker']
        request=self.client.get('/api/phone-links',headers=owner).json()[0]['id']
        with open_db(self.path) as db:
            db.execute('UPDATE phone_links SET expiry=0 WHERE id=?',(request,))
        self.assertEqual(self.client.post(f'/api/phone-links/{request}/approve',headers=owner).status_code,404)
        self.client.post('/api/phone-links',headers=guest,json={'phone':'+79001234567'}).raise_for_status()
        request=self.client.get('/api/phone-links',headers=owner).json()[0]['id']
        self.assertEqual(self.client.delete(f'/api/phone-links/{request}',headers=owner).status_code,200)
        self.assertIsNone(self.client.get('/api/me',headers=guest).json()['profile'])
        self.client.post('/api/phone-links',headers=guest,json={'phone':'+79001234567'}).raise_for_status()
        request=self.client.get('/api/phone-links',headers=owner).json()[0]['id']
        self.client.post(f'/api/phone-links/{request}/approve',headers=owner).raise_for_status()
        self.assertEqual(self.client.post('/api/phone-links',headers=self.guest(7002),json={'phone':'+79001234567'}).status_code,409)

    def test_shift_information_permissions_and_visibility(self):
        tomorrow=(now().date()+timedelta(days=1)).isoformat()
        url=f'/api/shifts/{tomorrow}/details'
        self.client.put(f'/api/shifts/{tomorrow}/foreman',headers=self.auth['chief'],json={'profile_id':None}).raise_for_status()
        details={'meeting_place':'У въезда, участок 12','meeting_time':'07:30','work_comment':'Обрезка лозы. Взять перчатки.\nВстречаемся у ворот.'}
        self.assertEqual(self.client.put(url,headers=self.auth['worker'],json=details).status_code,403)
        self.assertEqual(self.client.put(url,headers=self.auth['foreman'],json=details).status_code,403)
        self.client.put(f'/api/shifts/{tomorrow}/foreman',headers=self.auth['chief'],json={'profile_id':2}).raise_for_status()
        self.assertEqual(self.client.put(url,headers=self.auth['foreman'],json=details).status_code,200)
        dates=self.client.get('/api/calendar',headers=self.auth['worker']).json()['dates']
        day=next(d for d in dates if d['date']==tomorrow)
        self.assertEqual(day['details'],details)
        self.assertFalse(day['can_edit_details'])
        self.assertEqual(self.client.put(url,headers=self.auth['chief'],json=dict(details,meeting_time='25:00')).status_code,422)
        self.assertEqual(self.client.put(url,headers=self.auth['chief'],json=dict(details,meeting_place='x'*301)).status_code,422)
        self.client.put(f'/api/shifts/{tomorrow}/foreman',headers=self.auth['chief'],json={'profile_id':3}).raise_for_status()
        self.assertEqual(self.client.put(url,headers=self.auth['foreman'],json=details).status_code,403)

    def test_duplicate_phone_registration_uses_link_flow(self):
        with open_db(self.path) as db:
            db.execute("UPDATE profiles SET phone='+79001234567' WHERE id=1")
        response=self.client.post('/api/register',headers=self.guest(),json={'full_name':'Тестовый Рабочий','phone':'89001234567'})
        self.assertEqual(response.status_code,409)
        self.assertIn('номеру телефона',response.json()['detail'])
