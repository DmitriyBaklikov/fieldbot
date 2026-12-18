import json,tempfile,unittest,os,io,zipfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from fieldbot.app import App
from fieldbot.store import Store,now
from fieldbot.ui import UI
from fieldbot.live import Live,Forms
from fieldbot.payments import read_records,Payments
from fieldbot.forecast import Forecast

class TelegramFake:
 def __init__(self):self.messages=[];self.answers=[]
 def send(self,user,text,**kw):self.messages.append((user,text,kw))
 def call(self,method,**kw):self.answers.append((method,kw));return {'username':'test_bot'}

class FakeAPI:
 base='https://example.test'
 def __init__(self):
  self.data={'id':'100','attributes':{'is_inventory':True,'status':'assigned_to_performer','number':'Тест','quantity_fact':1.25,'execution_date':now().date().isoformat(),'static_comment':'Старый комментарий'},'relationships':{'worker':{'data':{'id':'38'}},'agrooperation':{'data':{'id':'20'}}}}
 def work_order(self,order):return {'data':self.data}

class LiveFlowTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.s=Store(str(Path(self.tmp.name)/'db'));self.t=TelegramFake();self.app=App(self.s,1,self.t)
  self.s.db.execute("INSERT INTO users VALUES(1,'Иван Тестов','owner',1)")
  self.live=Live(self.app);self.live.api=FakeAPI();self.app.live=self.live;self.app.flow.adapter=self.live;self.app.ui=UI(self.app)
  self.day=now().date().isoformat();self.app.v.set_day(1,self.day,True)
  self.s.db.execute("INSERT INTO clickers VALUES('5607788','38')")
  self.s.db.execute("INSERT INTO external_workers VALUES('38','Тестовый логин','test@example.test')")
  self.s.db.execute("INSERT INTO external_orders VALUES('100','Тест','assigned_to_performer','38','cell',?)",(json.dumps(self.live.api.data),))
 def tearDown(self):self.s.db.close();self.tmp.cleanup()
 def cb(self,text):self.app.handle({'callback_query':{'id':'test','from':{'id':1},'data':text}})
 def msg(self,text):self.app.handle({'message':{'chat':{'type':'private'},'from':{'id':1},'text':text}})
 def test_entire_owner_flow_with_confirmed_readback(self):
  day=self.day
  self.cb('ui:live:addok:'+day+':1')
  self.cb('ui:live:choose:'+day+':1:5607788:100')
  self.cb('ui:live:review:'+day)
  rev=self.s.db.execute('SELECT revision FROM drafts').fetchone()[0]
  self.cb('ui:live:commit:'+day+':'+rev)
  self.assertEqual(self.s.db.execute('SELECT state FROM external_writes').fetchone()[0],'done')
  self.cb('ui:live:fact:'+day+':1:100');self.msg('1,25')
  self.s.setmeta('payments_data',json.dumps([{'name':'Иван Тестов','date':day,'payment':'0','clicker':'788'}]));self.s.setmeta('payments_at',now().timestamp())
  self.cb('ui:live:reportpreview:'+day)
  self.assertIn('0,00 ₽',self.t.messages[-1][1])
  sent=[]
  def fake_comment(order,body,key):sent.append(body);return order
  with patch.object(self.live,'post_comment',side_effect=fake_comment):
   self.cb('ui:live:reportpublish:'+day);self.cb('ui:live:reportpublish:'+day)
  self.assertEqual(len(sent),1)
  self.assertEqual(self.s.db.execute('SELECT version FROM reports').fetchone()[0],1)
 def test_comment_preserves_old_and_reads_back(self):
  fields={'authenticity_token':'csrf','general_information[comment]':'Старый комментарий','untouched':'value'}
  def submit(op,action,posted):
   self.assertEqual(posted['untouched'],'value')
   self.live.api.data['attributes']['static_comment']=posted['general_information[comment]']
  with patch.object(self.live,'form',return_value=(object(),fields)),patch.object(self.live,'submit',side_effect=submit) as call:
   self.live.post_comment('100','Новый факт','key');self.live.post_comment('100','Новый факт','key')
   self.assertEqual(call.call_count,1)
  self.assertIn('Старый комментарий',self.live.api.data['attributes']['static_comment'])
 def test_past_day_has_explanation_no_edit(self):
  yesterday=(now().date()-timedelta(days=1)).isoformat();self.cb('ui:day:manage:'+yesterday)
  self.assertIn('уже прошёл',self.t.messages[-1][1])
  self.assertNotIn('ui:askday:',str(self.t.messages[-1][2]))
 def test_future_day_has_edit_buttons(self):
  tomorrow=(now().date()+timedelta(days=1)).isoformat();self.cb('ui:day:manage:'+tomorrow)
  self.assertIn('ui:askday:',str(self.t.messages[-1][2]))
 def test_forms_parser_preserves_hidden_and_textarea(self):
  p=Forms();p.feed('<form action="/save"><input name="authenticity_token" value="a&amp;b"><input name="_method" value="patch"><textarea name="comment">До &amp; после</textarea></form>')
  self.assertEqual(p.forms[0]['fields']['comment'],'До & после')
  self.assertEqual(p.forms[0]['fields']['authenticity_token'],'a&b')
 def test_payment_lookup_zero_and_duplicate(self):
  self.s.setmeta('payments_data',json.dumps([{'name':'Иван Тестов','date':self.day,'payment':'0'}]));p=Payments(self.s)
  self.assertEqual(p.lookup('  Иван  Тестов ',self.day),0)
  self.s.setmeta('payments_data',json.dumps([{'name':'Иван Тестов','date':self.day,'payment':'0'}]*2))
  with self.assertRaises(ValueError):p.lookup('Иван Тестов',self.day)

 def test_order_business_number_in_draft_and_final_plan(self):
  self.s.db.execute("UPDATE external_orders SET number='И1711Н5' WHERE id='100'")
  self.live.api.data['attributes']['number']='И1711Н5'
  self.cb('ui:live:addok:'+self.day+':1')
  self.cb('ui:live:choose:'+self.day+':1:5607788:100')
  labels=str(self.t.messages[-1][2]['reply_markup'])
  self.assertIn('И1711Н5',labels);self.assertNotIn('/ #100',labels)
  self.cb('ui:live:review:'+self.day)
  self.assertIn('И1711Н5',self.t.messages[-1][1])
  revision=self.s.db.execute('SELECT revision FROM drafts').fetchone()[0]
  self.cb('ui:live:commit:'+self.day+':'+revision)
  body=self.s.db.execute("SELECT body FROM outbox WHERE event_key LIKE 'plan:%'").fetchone()[0]
  self.assertIn('наряд И1711Н5',body);self.assertNotIn('наряд 100',body)
 def test_unknown_order_does_not_expose_database_id(self):
  from fieldbot.labels import order_number
  self.assertEqual(order_number(self.s,'999999'),'номер не загружен')

class ForecastTests(unittest.TestCase):
 def test_open_meteo_previous_hour_rain_normalization(self):
  from fieldbot.service import Service
  with tempfile.TemporaryDirectory() as d:
   s=Store(str(Path(d)/'db'));v=Service(s,1);f=Forecast(v)
   start=now().date();times=[]
   for offset in range(16):
    day=start+timedelta(days=offset)
    for h in range(24):times.append(f'{day.isoformat()}T{h:02d}:00')
   n=len(times);h={'time':times,'temperature_2m':[15]*n,'wind_speed_10m':[2]*n,'wind_gusts_10m':[3]*n,'rain':[0]*n,'showers':[0]*n,'precipitation':[0]*n,'weather_code':[0]*n}
   # 12:00 amount belongs to 11:00–12:00: morning, not afternoon.
   h['rain'][12]=.1;h['precipitation'][12]=.1
   s.setmeta('forecast_response',json.dumps({'hourly':h}));s.setmeta('forecast_fetched',now().timestamp())
   f.update();row=s.db.execute('SELECT * FROM forecasts WHERE date=?',(start.isoformat(),)).fetchone()
   if row:
    self.assertTrue(row['working']);self.assertTrue(row['late'])
   s.db.close()

class GeometryTests(unittest.TestCase):
 def poly(self,x,y):return {'type':'Polygon','coordinates':[[[x,y],[x+1,y],[x+1,y+1],[x,y+1],[x,y]]]}
 def test_shared_edge_not_centroid_or_corner(self):
  from fieldbot.geometry import share_edge
  self.assertTrue(share_edge(self.poly(0,0),self.poly(1,0)))
  self.assertFalse(share_edge(self.poly(0,0),self.poly(1.001,0)))
  self.assertFalse(share_edge(self.poly(0,0),self.poly(1,1)))

class DailyTests(unittest.TestCase):
 def test_no_cumulative_total_assigned_to_wrong_day(self):
  from fieldbot.daily import Daily
  with tempfile.TemporaryDirectory() as d:
   s=Store(str(Path(d)/'db'));app=App(s,1,TelegramFake());live=Live(app);live.api=FakeAPI();app.live=live
   s.db.execute("INSERT INTO clickers VALUES('5607788','38')")
   live.api.data['attributes']['inventory_log']={'attributes':{'is_invalid':False,'raw_data':{'1':{'start_at':'2025-01-01T10:00:00Z','end_at':'2025-01-01T11:00:00Z'}}}}
   daily=Daily(app)
   self.assertIsNone(daily.api_hectares({'work_order':'100','clicker':'5607788'},now().date().isoformat()))
   s.db.close()
 def test_exact_single_day_total_with_worker_match(self):
  from fieldbot.daily import Daily
  from decimal import Decimal
  with tempfile.TemporaryDirectory() as d:
   s=Store(str(Path(d)/'db'));app=App(s,1,TelegramFake());live=Live(app);live.api=FakeAPI();app.live=live
   s.db.execute("INSERT INTO clickers VALUES('5607788','38')")
   stamp=now().date().isoformat()+'T10:00:00+03:00'
   live.api.data['attributes']['inventory_log']={'attributes':{'is_invalid':False,'raw_data':{'1':{'start_at':stamp,'end_at':stamp}}}}
   self.assertEqual(Daily(app).api_hectares({'work_order':'100','clicker':'5607788'},now().date().isoformat()),Decimal('1.25'))
   s.db.close()
