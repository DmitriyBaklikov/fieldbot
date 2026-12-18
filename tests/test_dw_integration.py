import unittest
from datetime import timedelta
from unittest.mock import patch
import test_miniapp as fixtures
from fieldbot.miniapp.digital_winery import DigitalWinery
from fieldbot.miniapp.vinolog import UpstreamError
from fieldbot.miniapp.db import open_db
from fieldbot.store import now


class DWIntegrationTests(unittest.TestCase):
    setUp=fixtures.MiniAppTests.setUp
    headers=staticmethod(fixtures.MiniAppTests.headers)
    signed=fixtures.MiniAppTests.signed

    def test_participant_auth_filters_and_queue_exclusion(self):
        day=(now().date()+timedelta(days=1)).isoformat()
        url='/api/v1/participants'
        self.assertEqual(self.client.get(url,params={'day':day}).status_code,401)
        self.assertEqual(self.client.get(url,params={'day':day},headers=self.auth['worker']).status_code,401)
        service=self.headers('test-vinolog')
        with open_db(self.path) as db:
            db.execute("UPDATE profiles SET full_name='Иванов Иван Иванович',phone='+79001234567' WHERE id=1")
            db.execute('DELETE FROM reservations WHERE day=?',(day,))
            db.execute("INSERT INTO reservations VALUES(?,1,'booked',1)",(day,))
            db.execute("INSERT INTO reservations VALUES(?,2,'queued',2)",(day,))
        params={'day':day,'last_name':'иванов','first_name':'Иван','phone':'8 (900) 123-45-67'}
        response=self.client.get(url,params=params,headers=service)
        self.assertEqual(response.status_code,200,response.text)
        people=response.json()['people']
        self.assertEqual(len(people),1)
        self.assertEqual(people[0]['phone'],'+79001234567')
        self.assertNotIn('middle_name',people[0])
        self.assertEqual(people[0]['full_name'],'Иванов Иван')
        schema=self.client.get('/api/openapi.json').json()
        for path in ('/api/v1/participants','/api/v1/shifts/{day}/participants'):
            self.assertNotIn('middle_name',[p['name'] for p in schema['paths'][path]['get']['parameters']])
        self.assertEqual(people[0]['day'],day)
        self.assertIsNone(people[0]['dw_person_id'])
        self.assertEqual(self.client.get(url,params=dict(params,first_name='Пётр'),headers=service).json()['people'],[])
        self.assertEqual(self.client.get(url,params={'day':'wrong'},headers=service).status_code,400)
        self.assertEqual(len(self.client.get(f'/api/v1/shifts/{day}/participants',headers=service).json()['people']),1)

    def test_explicit_dw_person_mapping_permissions_and_conflicts(self):
        path='/api/dw/profile-links/1'
        self.assertEqual(self.client.put(path,headers=self.auth['worker'],json={'dw_person_id':'4684'}).status_code,403)
        self.assertEqual(self.client.put(path,headers=self.auth['chief'],json={'dw_person_id':'4684'}).status_code,200)
        self.assertEqual(self.client.put('/api/dw/profile-links/2',headers=self.auth['chief'],json={'dw_person_id':'4684'}).status_code,409)
        client=DigitalWinery('https://vineyard-dev.digitalwinery.ru','test-token','1',self.path)
        with patch.object(client,'get',return_value={'period':{'date_from':self.today,'date_to':self.today},'people':[
            {'id':4684,'full_name':'Иванов И.','entries':[{'date':self.today,'hectares':'1.25'}]},
            {'id':999,'full_name':'Другой И.','entries':[{'date':self.today,'hectares':'0.5'}]}]}):
            data=client.timesheet(self.today)
        self.assertEqual(data['rows'][0]['person_id'],'demo-worker')
        self.assertEqual(data['rows'][1]['person_id'],'dw:999')
        self.assertIsNone(data['rows'][0]['amount'])
        self.assertFalse(data['complete'])

    def test_daily_mapping_and_missing_configuration(self):
        day=self.today
        client=DigitalWinery('https://vineyard-dev.digitalwinery.ru','test-token','1',self.path)
        payload={'date':day,'totals':{'passed_hectares':2.5,'accepted_hectares':2,'pending_hectares':0.5},'workers':[]}
        with patch.object(client,'get',return_value=payload):
            self.assertEqual(client.daily(day)['totals']['passed_hectares'],'2.5')
        with patch.object(client,'get',return_value=dict(payload,date='2000-01-01')):
            with self.assertRaises(UpstreamError):client.daily(day)
        bad=dict(payload,totals=dict(payload['totals'],passed_hectares=-1))
        with patch.object(client,'get',return_value=bad):
            with self.assertRaises(UpstreamError):client.daily(day)
        response=self.client.get('/api/v1/dw/production',params={'day':day},headers=self.headers('test-vinolog'))
        self.assertEqual(response.status_code,503)
        self.assertIn('Bearer',response.json()['detail'])

    def test_fast_bootstrap_loads_screen_without_dw_assignments(self):
        from fieldbot.miniapp.vinolog import DemoVinolog
        with open_db(self.path) as db:
            db.execute("INSERT INTO accounts VALUES('telegram','70001',1,0,1)")
            db.execute("INSERT INTO accounts VALUES('telegram','70002',3,0,1)")
        with patch.object(DemoVinolog,'assignments',side_effect=AssertionError('Assignments must be lazy')):
            worker=self.client.post('/api/bootstrap',json={'platform':'telegram','init_data':self.signed('telegram',70001)})
            chief=self.client.post('/api/bootstrap',json={'platform':'telegram','init_data':self.signed('telegram',70002)})
        self.assertEqual(worker.status_code,200,worker.text)
        self.assertEqual(worker.json()['me']['profile']['role'],'worker')
        self.assertEqual(len(worker.json()['calendar']['dates']),14)
        self.assertEqual(worker.json()['foremen'],[])
        self.assertEqual(chief.status_code,200,chief.text)
        self.assertEqual(len(chief.json()['foremen']),2)
        guest=self.client.post('/api/bootstrap',json={'platform':'telegram','init_data':self.signed('telegram',70003)})
        self.assertIsNone(guest.json()['me']['profile'])
        self.assertIsNone(guest.json()['calendar'])
        self.assertEqual(self.client.post('/api/bootstrap',json={'platform':'telegram','init_data':'bad'}).status_code,401)

    def test_repeat_onboarding_restores_only_reserved_account_and_dw_links(self):
        from fieldbot.miniapp import crew
        from fieldbot.miniapp.vinolog import DemoVinolog
        guest_id='822155300'
        with open_db(self.path) as db:
            db.execute("INSERT INTO accounts VALUES('telegram',?,NULL,0,1)",(guest_id,))
            db.execute("UPDATE accounts SET profile_id=NULL WHERE platform='demo' AND remote_id='worker'")
            db.execute("INSERT INTO registration_resets VALUES('telegram',?,1)",(guest_id,))
            db.execute("INSERT INTO dw_tenant_person_links VALUES(1,'56','192')")
            db.execute("INSERT INTO dw_tenant_person_links VALUES(1,'57','192')")
            chief_before=tuple(db.execute("SELECT id,full_name,phone,role,vinolog_id FROM profiles WHERE role='chief'").fetchone())
        session=self.client.post('/api/session',json={'platform':'telegram','init_data':self.signed('telegram',822155300)}).json()
        headers=self.headers(session['token'])
        self.assertIsNone(self.client.get('/api/me',headers=headers).json()['profile'])
        with patch.object(DemoVinolog,'register',side_effect=AssertionError('Must not create a duplicate DW worker')):
            result=self.client.post('/api/register',headers=headers,json={'full_name':'Повторный Рабочий','phone':'+79002223344'})
        self.assertEqual(result.status_code,201,result.text)
        self.assertEqual(result.json()['profile_id'],1)
        self.assertEqual(self.client.get('/api/me',headers=headers).json()['profile']['role'],'worker')
        with open_db(self.path) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM profiles').fetchone()[0],3)
            self.assertEqual(db.execute('SELECT count(*) FROM dw_tenant_person_links WHERE profile_id=1').fetchone()[0],2)
            self.assertEqual(db.execute('SELECT count(*) FROM registration_resets').fetchone()[0],0)
            self.assertEqual(tuple(db.execute("SELECT id,full_name,phone,role,vinolog_id FROM profiles WHERE role='chief'").fetchone()),chief_before)

    def test_personal_selftest_is_targeted_and_idempotent(self):
        from fieldbot.miniapp import reports
        from fieldbot.miniapp.db import encode
        with open_db(self.path) as db:
            db.execute("INSERT INTO accounts VALUES('telegram','822155300',1,0,1)")
            snapshot={'complete':False,'rows':[
                {'person_id':'demo-worker','full_name':'Работник один','hectares':'1.04','amount':None,'cells':[]},
                {'person_id':'demo-foreman','full_name':'Чужая выработка','hectares':'99','amount':None,'cells':[]}]}
            db.execute("INSERT OR REPLACE INTO reports VALUES(?,1,?,'test','draft',NULL)",(self.today,encode(snapshot)))
        path='/api/reports/'+self.today+'/test-personal'
        self.assertEqual(self.client.post(path,headers=self.auth['worker']).status_code,403)
        first=self.client.post(path,headers=self.auth['chief'])
        self.assertEqual(first.status_code,200,first.text)
        self.assertEqual(self.client.post(path,headers=self.auth['chief']).status_code,200)
        with open_db(self.path) as db:
            rows=db.execute("SELECT remote_id,body FROM outbox WHERE key LIKE 'selftest:%'").fetchall()
            self.assertEqual(len(rows),1)
            self.assertEqual(rows[0]['remote_id'],'822155300')
            self.assertNotIn('Чужая выработка',rows[0]['body'])
            self.assertIn('1,04',rows[0]['body'])
            self.assertEqual(reports.view(db,self.today)['status'],'draft')

    def test_two_wineries_keep_same_worker_id_separate(self):
        from fieldbot.miniapp.digital_winery import DigitalWineryGroup
        from fieldbot.miniapp import reports
        from unittest.mock import patch
        group=DigitalWineryGroup('https://app.digitalwinery.ru','token','56,57',self.path)
        with open_db(self.path) as db:
            db.execute("INSERT INTO dw_tenant_person_links VALUES(1,'56','123')")
        daily=lambda tenant,ha:{'date':self.today,'tenant_id':tenant,'totals':{'passed_hectares':ha,'accepted_hectares':'0','pending_hectares':ha},'workers':[]}
        people=lambda name,ha:[{'dw_person_id':'123','full_name':name,'hectares':ha}]
        with patch.object(group.clients[0],'daily',return_value=daily('56','1.237')),patch.object(group.clients[0],'people',return_value=people('Работник один','1.24')),patch.object(group.clients[1],'daily',return_value=daily('57','2.123')),patch.object(group.clients[1],'people',return_value=people('Работник другой','2.12')):
            raw=group.timesheet(self.today)
            result=reports.summarize(raw)
        self.assertEqual(len(result['rows']),2)
        ids={row['tenant_id']:row['person_id'] for row in result['rows']}
        self.assertEqual(ids['56'],'demo-worker')
        self.assertEqual(ids['57'],'dw:57:123')
        self.assertEqual(result['tenant_totals'][0]['passed_hectares'],'1.237')
        self.assertEqual(result['tenant_totals'][1]['passed_hectares'],'2.123')
        text,_=reports.render(self.today,1,'chief',result)
        self.assertIn('Наш Крым',text)
        self.assertIn('Жемчужина',text)
        self.assertIn('1,237',text)
        worker_text,_=reports.render(self.today,1,'worker',result,'demo-worker')
        self.assertIn('1,24',worker_text)
        self.assertNotIn('2,12',worker_text)

    def test_absent_worker_with_null_hectares_is_not_work_production(self):
        client=DigitalWinery('https://app.digitalwinery.ru','test-token','56',self.path)
        payload={'period':{'date_from':self.today,'date_to':self.today},'people':[
            {'id':1,'full_name':'Работавший И.','entries':[{'date':self.today,'hectares':1.25,'absent':False}]},
            {'id':2,'full_name':'Отсутствовал П.','entries':[{'date':self.today,'hectares':None,'absent':True}]}]}
        with patch.object(client,'get',return_value=payload):
            people=client.people(self.today)
        self.assertEqual(len(people),1)
        self.assertEqual(people[0]['dw_person_id'],'1')
        self.assertEqual(people[0]['hectares'],'1.25')

    def test_duplicate_people_and_wrong_period_are_rejected(self):
        client=DigitalWinery('https://vineyard-dev.digitalwinery.ru','test-token','1',self.path)
        person={'id':1,'full_name':'Иванов И.','entries':[{'date':self.today,'hectares':1}]}
        with patch.object(client,'get',return_value={'period':{'date_from':self.today,'date_to':self.today},'people':[person,person]}):
            with self.assertRaises(UpstreamError):client.people(self.today)
