import json,unittest
from unittest.mock import patch,Mock
import test_miniapp as fixtures
from fieldbot.miniapp.db import open_db,save_setting
from fieldbot.app import TelegramError

class TeamReportTests(unittest.TestCase):
    setUp=fixtures.MiniAppTests.setUp
    headers=staticmethod(fixtures.MiniAppTests.headers)

    def prepare(self):
        with open_db(self.path) as db:
            save_setting(db,'report-target-chat-id','-123')
            save_setting(db,'telegram-group:-123',json.dumps({'title':'Test group'}))
        data={'totals':{'passed_hectares':'2.46'},'wineries':[
            {'tenant_id':tenant,'tenant_name':name,'date':self.today,
             'totals':{'passed_hectares':'1.23'},'people':[{'full_name':'DW name','hectares':'1.23','amount':'999'}]}
            for tenant,name in [('56','Наш Крым'),('57','Жемчужина')]]}
        return data

    def test_worker_and_foreman_cannot_send(self):
        with patch('fieldbot.miniapp.team_test_report.Telegram') as telegram:
            for role in ('worker','foreman'):
                self.assertEqual(self.client.post('/api/test-team-report',json={'day':self.today},headers=self.auth[role]).status_code,403)
            telegram.assert_not_called()

    def test_chief_sends_both_without_money_and_repeat_does_not_send(self):
        data=self.prepare()
        with patch('fieldbot.miniapp.digital_winery.DigitalWinery.report_daily',return_value=data), patch('fieldbot.miniapp.team_test_report.Telegram') as telegram:
            telegram.return_value.call.return_value={'title':'Test group'}
            telegram.return_value.send.return_value={'message_id':9,'chat':{'id':-123}}
            first=self.client.post('/api/test-team-report',json={'day':self.today},headers=self.auth['chief'])
            self.assertEqual(first.status_code,200,first.text);self.assertEqual(first.json()['status'],'sent')
            second=self.client.post('/api/test-team-report',json={'day':self.today},headers=self.auth['chief'])
            self.assertTrue(second.json()['duplicate']);telegram.return_value.send.assert_called_once()
            body=telegram.return_value.send.call_args.args[1]
            self.assertIn('Наш Крым',body);self.assertIn('Жемчужина',body)
            self.assertNotIn('999',body);self.assertNotIn('₽',body)

    def test_uncertain_send_is_not_repeated(self):
        data=self.prepare()
        with patch('fieldbot.miniapp.digital_winery.DigitalWinery.report_daily',return_value=data), patch('fieldbot.miniapp.team_test_report.Telegram') as telegram:
            telegram.return_value.call.return_value={'title':'Test group'}
            telegram.return_value.send.side_effect=TelegramError('sendMessage',0)
            first=self.client.post('/api/test-team-report',json={'day':self.today},headers=self.auth['chief'])
            self.assertEqual(first.json()['status'],'uncertain')
            self.client.post('/api/test-team-report',json={'day':self.today},headers=self.auth['chief'])
            telegram.return_value.send.assert_called_once()
