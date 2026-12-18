import io,json,tempfile,unittest
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import patch
from fieldbot.app import App,Telegram,TelegramError
from fieldbot.store import Store

class QuietTelegram:
 def send(self,*a,**kw):return {'message_id':1}
 def call(self,*a,**kw):return {}

class ResilienceTests(unittest.TestCase):
 def error(self,description,code=400):
  return HTTPError('https://api.telegram.org/redacted',code,'Bad Request',{},io.BytesIO(json.dumps({'ok':False,'error_code':code,'description':description}).encode()))
 def test_noop_edit_is_success(self):
  with patch('fieldbot.app.urlopen',side_effect=self.error('Bad Request: message is not modified')):
   self.assertEqual(Telegram('not-a-real-token').call('editMessageText',chat_id=1,message_id=2,text='same'),{'unchanged':True})
 def test_other_edit_error_not_hidden_or_secret_exposed(self):
  with patch('fieldbot.app.urlopen',side_effect=self.error('Bad Request: message to edit not found')):
   with self.assertRaises(TelegramError) as caught:Telegram('secret-value').call('editMessageText')
   self.assertNotIn('secret-value',str(caught.exception))
 def test_broken_update_does_not_block_next_update(self):
  with tempfile.TemporaryDirectory() as d:
   s=Store(str(Path(d)/'db'));app=App(s,1,QuietTelegram());handled=[]
   def handle(update):
    handled.append(update['update_id'])
    if update['update_id']==10:raise TelegramError('editMessageText',400)
   with patch.object(app,'handle',side_effect=handle):
    with self.assertLogs(level='ERROR'):app.process_update({'update_id':10,'callback_query':{'from':{'id':1}}})
    app.process_update({'update_id':11})
   self.assertEqual(handled,[10,11]);self.assertEqual(s.getmeta('telegram_offset'),'12')
   self.assertEqual(s.db.execute("SELECT count(*) FROM outbox WHERE event_key='update-error:10'").fetchone()[0],1)
   s.db.close()
