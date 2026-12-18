"""API checks around the new approval boundary, roles and shift transactions."""
import hashlib
import hmac
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from fastapi.testclient import TestClient

from fieldbot.store import now
from fieldbot.miniapp.config import Config
from fieldbot.miniapp.db import open_db
from fieldbot.miniapp.messengers import Messengers
from fieldbot.miniapp.server import create_app
from fieldbot.miniapp import crew
from fieldbot.miniapp.vinolog import DemoVinolog

class MiniAppTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=str(Path(self.temp.name)/'mini.sqlite3')
        self.addCleanup(self.temp.cleanup)
        env={'MINIAPP_DEMO':'1','MINIAPP_DB':self.path,'MINIAPP_SESSION_SECRET':'test'*16,
             'MINIAPP_TELEGRAM_TOKEN':'test-telegram','MINIAPP_MAX_TOKEN':'test-max',
             'MINIAPP_PULL_TOKEN':'test-vinolog','MINIAPP_BACKGROUND':'0'}
        with patch.dict('os.environ',env,clear=True):
            self.config=Config.from_env()
        self.client=TestClient(create_app(self.config))
        self.today=now().date().isoformat()
        self.auth={role:self.headers(self.client.post('/api/demo/session/'+role).json()['token'])
                   for role in ('worker','foreman','chief')}

    @staticmethod
    def headers(token):
        return {'Authorization':'Bearer '+token}

    def signed(self, platform, remote_id, payload=''):
        values={'user':json.dumps({'id':remote_id}),'auth_date':str(int(now().timestamp())),
                'start_param':payload}
        token=self.config.telegram_token if platform=='telegram' else self.config.max_token
        key=hmac.digest(b'WebAppData',token.encode(),'sha256')
        data='\n'.join(k+'='+v for k,v in sorted(values.items()))
        values['hash']=hmac.new(key,data.encode(),'sha256').hexdigest()
        return urlencode(values)

    def test_tomorrow_booking_cutoff_and_chief_reopen(self):
        stamp=now().replace(hour=19,minute=59,second=59,microsecond=0)
        tomorrow=(stamp.date()+timedelta(days=1)).isoformat()
        later=(stamp.date()+timedelta(days=3)).isoformat()
        booking='/api/shifts/'+tomorrow+'/booking'
        reopen=booking+'/reopen'
        chief,worker,foreman=(self.auth[r] for r in ('chief','worker','foreman'))
        with open_db(self.path) as db:
            db.execute('DELETE FROM reservations WHERE day IN (?,?)',(tomorrow,later))
        with patch.object(crew,'now',return_value=stamp):
            self.assertEqual(self.client.post(reopen,headers=chief).status_code,409)
            self.assertEqual(self.client.post(booking,headers=worker).status_code,200)
        after=stamp.replace(hour=20,minute=0,second=0)
        with patch.object(crew,'now',return_value=after):
            dates=self.client.get('/api/calendar',headers=worker).json()['dates']
            target=next(d for d in dates if d['date']==tomorrow)
            self.assertFalse(target['bookable'])
            self.assertTrue(target['booking_cutoff_closed'])
            self.assertEqual(target['mine'],'booked')
            for auth in (worker,foreman,chief):
                self.assertEqual(self.client.post(booking,headers=auth).status_code,409)
            for auth in (worker,foreman):
                self.assertEqual(self.client.post(reopen,headers=auth).status_code,403)
            self.assertEqual(self.client.post('/api/shifts/'+later+'/booking',headers=foreman).status_code,200)
            self.assertEqual(self.client.post('/api/bookings/move',headers=foreman,json={'source':later,'destination':tomorrow}).status_code,409)
            dates=self.client.get('/api/calendar',headers=foreman).json()['dates']
            self.assertEqual(next(d for d in dates if d['date']==later)['mine'],'booked')
            self.assertEqual(self.client.post(reopen,headers=chief).status_code,200)
            self.assertEqual(self.client.post(reopen,headers=chief).status_code,200)
            self.assertEqual(self.client.post(booking,headers=foreman).status_code,200)
            dates=self.client.get('/api/calendar',headers=worker).json()['dates']
            target=next(d for d in dates if d['date']==tomorrow)
            self.assertTrue(target['bookable'])
            self.assertFalse(target['booking_cutoff_closed'])
            self.assertEqual(target['count'],2)
        with patch.object(crew,'now',return_value=after.replace(hour=23)):
            with open_db(self.path) as db:
                self.assertFalse(crew.booking_cutoff_closed(db,tomorrow))

    def test_team_role_promotions_and_access(self):
        chief=self.auth['chief']
        for role in ('worker','foreman'):
            self.assertEqual(self.client.get('/api/team',headers=self.auth[role]).status_code,403)
            self.assertEqual(self.client.put('/api/team/1/role',headers=self.auth[role],json={'role':'chief'}).status_code,403)
        team=self.client.get('/api/team',headers=chief).json()
        worker=next(p for p in team if p['role']=='worker')
        response=self.client.put('/api/team/'+str(worker['id'])+'/role',headers=chief,json={'role':'foreman'})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.client.get('/api/me',headers=self.auth['worker']).json()['profile']['role'],'foreman')
        response=self.client.put('/api/team/'+str(worker['id'])+'/role',headers=chief,json={'role':'chief'})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.client.get('/api/team',headers=self.auth['worker']).status_code,200)
        self.assertEqual(self.client.put('/api/team/'+str(worker['id'])+'/role',headers=chief,json={'role':'chief'}).status_code,200)
        self.assertEqual(self.client.put('/api/team/'+str(worker['id'])+'/role',headers=chief,json={'role':'foreman'}).status_code,409)
        self.assertEqual(self.client.put('/api/team/99999/role',headers=chief,json={'role':'chief'}).status_code,404)
        self.assertEqual(self.client.put('/api/team/1/role',headers=chief,json={'role':'unknown'}).status_code,422)

    def test_registration_through_signed_launch_and_link(self):
        chief=self.auth['chief']
        code=self.client.post('/api/invites/foreman',headers=chief).json()['code']
        data=self.signed('telegram',500,'inv_'+code)
        response=self.client.post('/api/session',json={'platform':'telegram','init_data':data})
        self.assertEqual(response.status_code,200)
        identity=self.headers(response.json()['token'])
        self.assertEqual(self.client.post('/api/session',json={'platform':'max','init_data':data}).status_code,401)
        with open_db(self.path) as db:
            Messengers(self.config,None).start_chat(db,'telegram','500','inv_'+code)
        registration={'full_name':'Пётр Виноградов','phone':'+7 900 000-00-00','code':code}
        r=self.client.post('/api/register',json=registration,headers=identity)
        self.assertEqual(r.status_code,201,r.text)
        self.assertEqual(self.client.post('/api/register',json=registration,headers=identity).json(),r.json())
        profile=self.client.get('/api/me',headers=identity).json()['profile']
        self.assertEqual(profile['role'],'foreman')
        link=self.client.post('/api/link-code',headers=identity).json()['code']
        other=self.client.post('/api/session',json={'platform':'max','init_data':self.signed('max',500)}).json()
        self.assertEqual(self.client.post('/api/link',headers=self.headers(other['token']),json={'code':link}).status_code,200)
        self.assertEqual(self.client.get('/api/me',headers=self.headers(other['token'])).json()['profile']['id'],profile['id'])
        with open_db(self.path) as db:
            messages=db.execute('SELECT body,secret FROM outbox WHERE secret=1').fetchall()
            self.assertEqual(messages,[])

    def test_legacy_credentials_are_not_delivered(self):
        with open_db(self.path) as db:
            db.execute("INSERT INTO outbox(key,platform,remote_id,body,secret) VALUES('credentials:old','demo','worker','old-secret',1)")
            db.execute("INSERT INTO outbox(key,platform,remote_id,body) VALUES('ordinary:message','demo','worker','Обычное уведомление')")
            Messengers(self.config,None).deliver(db)
            row=db.execute("SELECT status,body FROM outbox WHERE key='credentials:old'").fetchone()
            self.assertEqual(tuple(row),('cancelled',''))
            self.assertEqual(db.execute("SELECT status FROM outbox WHERE key='ordinary:message'").fetchone()[0],'sent')

    def test_worker_self_registration_without_invite(self):
        data=self.signed('max',501)
        session=self.client.post('/api/session',json={'platform':'max','init_data':data}).json()
        identity=self.headers(session['token'])
        self.assertIsNone(self.client.get('/api/me',headers=identity).json()['profile'])
        with open_db(self.path) as db:
            Messengers(self.config,None).start_chat(db,'max','501','')
        registration={'full_name':'Анна Иванова','phone':'+7 900 000-00-01'}
        response=self.client.post('/api/register',json=registration,headers=identity)
        self.assertEqual(response.status_code,201,response.text)
        self.assertEqual(self.client.get('/api/me',headers=identity).json()['profile']['role'],'worker')
        self.assertEqual(self.client.post('/api/invites/foreman',headers=identity).status_code,403)
        self.assertEqual(self.client.post('/api/invites/worker',headers=self.auth['chief']).status_code,422)

    def test_foreman_scope_and_atomic_booking_move(self):
        chief,worker,foreman=(self.auth[r] for r in ('chief','worker','foreman'))
        source=(now().date()+timedelta(days=1)).isoformat()
        target=(now().date()+timedelta(days=2)).isoformat()
        self.assertEqual(self.client.put('/api/shifts/'+target,headers=worker,json={'state':'open'}).status_code,403)
        self.client.put('/api/shifts/'+target,headers=chief,json={'state':'open'}).raise_for_status()
        self.assertEqual(self.client.get('/api/shifts/'+target+'/roster',headers=foreman).status_code,403)
        self.client.put('/api/shifts/'+target+'/foreman',headers=chief,json={'profile_id':2}).raise_for_status()
        self.assertEqual(self.client.get('/api/shifts/'+target+'/roster',headers=foreman).status_code,200)
        with open_db(self.path) as db:
            for i in range(10,20):
                db.execute("INSERT INTO profiles VALUES(?,?,'+70000000000','worker',?)",(i,'Сотрудник '+str(i),str(i)))
                crew.book(db,i,target)
        r=self.client.post('/api/bookings/move',headers=worker,json={'source':source,'destination':target})
        self.assertEqual(r.status_code,409)
        self.assertEqual(self.client.post('/api/shifts/'+target+'/booking',headers=worker).json()['state'],'queued')
        with open_db(self.path) as db:
            crew.release(db,10,target)
        self.client.post('/api/bookings/move',headers=worker,json={'source':source,'destination':target}).raise_for_status()
        service=self.headers('test-vinolog')
        self.assertEqual(self.client.get('/api/v1/shifts/'+target+'/roster',headers=worker).status_code,401)
        rows=self.client.get('/api/v1/shifts/'+target+'/roster',headers=service).json()['people']
        self.assertEqual(len(rows),10)
        self.assertIn('demo-worker',{row['vinolog_id'] for row in rows})
        self.assertNotIn('demo-worker',{row['vinolog_id'] for row in
            self.client.get('/api/v1/shifts/'+source+'/roster',headers=service).json()['people']})

    def test_only_chief_approval_dispatches_filtered_reports_and_updates(self):
        chief=self.auth['chief']
        code=self.client.post('/api/subscriptions/invite',headers=chief).json()['code']
        self.client.post('/api/demo/subscription',headers=chief,json={'code':code}).raise_for_status()
        report='/api/reports/'+self.today
        revision=self.client.get(report,headers=chief).json()['revision']
        self.assertEqual(self.client.get(report+'/delivery',headers=chief).json(),{})
        self.assertEqual(self.client.post(report+'/approve',headers=self.auth['foreman'],json={'revision':revision}).status_code,403)
        with open_db(self.path) as db:
            db.execute("INSERT INTO profiles VALUES(4,'Другой Бригадир','+70000000000','chief','other-chief')")
            db.execute("UPDATE accounts SET profile_id=4 WHERE platform='demo' AND remote_id='foreman'")
        self.assertEqual(self.client.get(report,headers=self.auth['foreman']).status_code,200)
        self.assertEqual(self.client.post(report+'/approve',headers=self.auth['foreman'],json={'revision':revision}).status_code,403)
        with open_db(self.path) as db:
            db.execute("UPDATE accounts SET profile_id=2 WHERE platform='demo' AND remote_id='foreman'")
        self.client.post(report+'/approve',headers=chief,json={'revision':revision}).raise_for_status()
        before=self.client.get(report+'/delivery',headers=chief).json()
        self.client.post(report+'/approve',headers=chief,json={'revision':revision}).raise_for_status()
        self.assertEqual(self.client.get(report+'/delivery',headers=chief).json(),before)
        messages={}
        for role in ('worker','foreman','chief','client'):
            items=self.client.get('/api/demo/inbox/'+role,headers=chief).json()
            messages[role]=next(item['body'] for item in items if item['report_day']==self.today)
        self.assertIn('₽',messages['chief'])
        for role in ('worker','foreman','client'):
            self.assertNotIn('₽',messages[role])
        self.assertNotIn('Мария',messages['worker'])
        self.assertIn('Мария Кузнецова',messages['client'])
        self.assertNotIn('12Б',messages['client'])
        self.client.delete('/api/subscriptions/demo/client',headers=chief).raise_for_status()
        changed=DemoVinolog().timesheet(self.today)
        changed['rows'][0]['hectares']='1.43'
        with patch.object(DemoVinolog,'timesheet',return_value=changed):
            new=self.client.post(report+'/refresh',headers=chief).json()
        self.assertEqual(new['status'],'draft')
        self.assertEqual(new['revision'],revision+1)
        self.assertEqual(self.client.post(report+'/approve',headers=chief,json={'revision':revision}).status_code,409)
        self.client.post(report+'/approve',headers=chief,json={'revision':new['revision']}).raise_for_status()
        self.assertNotIn('Обновление отчёта',' '.join(r['body'] for r in
            self.client.get('/api/demo/inbox/client',headers=chief).json()))
