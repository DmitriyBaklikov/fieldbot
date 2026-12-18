"""The local DW stand follows the proposed registration, shift and report contract."""

from datetime import timedelta
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient

from fieldbot.miniapp.dw_contract import PREFIX
from fieldbot.miniapp.dw_mock import create_app
from fieldbot.store import now


class LocalDWTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        app = create_app(path=str(Path(temp.name)/'dw.sqlite3'), token='local-contract')
        self.client = TestClient(app, headers={'Authorization': 'local-contract'}, client=('127.0.0.1', 40000))
        self.day = now().date().isoformat()
        self.path = PREFIX+'/shifts/shift-'+self.day

    def test_registration_retries_return_original_credentials(self):
        path = PREFIX+'/users/register'
        with self.client as client:
            body = {'full_name': 'Пётр Виноградов', 'phone_number': '+70000009001', 'tg_id': '110550'}
            headers = {'Idempotency-Key': 'first-registration'}
            response = client.post(path, headers=headers, json=body)
            self.assertEqual(response.status_code, 200, response.text)
            result = response.json()
            self.assertEqual(result['status'], 'created')
            self.assertTrue(result['password'])
            self.assertEqual(client.post(path, headers=headers, json=body).json(), result)
            changed = client.post(path, headers=headers, json={**body, 'full_name': 'Другое Имя'})
            self.assertEqual(changed.json()['error']['code'], 'idempotency_payload_mismatch')
            conflict = client.post(path, headers={'Idempotency-Key': 'other-registration'},
                                   json={**body, 'tg_id': '110551'})
            self.assertEqual(conflict.json()['error']['code'], 'identity_conflict')

    def test_revision_and_reopen_preserve_history(self):
        shift = {'date': self.day, 'revision': 1, 'status': 'open', 'foreman_user_id': 4120,
                 'participants': [{'user_id': 5012}, {'user_id': 999999}]}
        with self.client as client:
            accepted = client.put(self.path, json=shift)
            self.assertEqual(accepted.status_code, 200, accepted.text)
            self.assertEqual([p['status'] for p in accepted.json()['participants']], ['found', 'invalid'])
            self.assertEqual(client.put(self.path, json=shift).json(), accepted.json())
            assignments = client.get(self.path+'/assignments').json()['assignments']
            self.assertEqual(len(assignments), 2)
            self.assertTrue(assignments[0]['order_number'].endswith('Н5'))
            self.assertEqual(assignments[0]['clicker_id'], '5607788')

            closed = {**shift, 'revision': 2, 'status': 'closed', 'foreman_user_id': None, 'participants': []}
            self.assertEqual(client.put(self.path, json=closed).json()['participants'],
                             [{'user_id': 5012, 'status': 'removed', 'has_work_orders': True}])
            self.assertEqual(client.put(self.path, json=shift).json()['error']['code'], 'stale_revision')
            locked = client.put('/lab/days/'+self.day, json={'shift_locked': True})
            locked.raise_for_status()
            reopened = {**shift, 'revision': 4, 'participants': [{'user_id': 5012}]}
            self.assertEqual(client.put(self.path, json=reopened).json()['error']['code'], 'shift_date_closed')
            client.put('/lab/days/'+self.day, json={'shift_locked': False}).raise_for_status()
            self.assertEqual(client.put(self.path, json=reopened).json()['status'], 'open')
            self.assertEqual(client.get(self.path+'/assignments').json()['assignments'], assignments)

    def test_report_stage_follows_lab_scenario(self):
        with self.client as client:
            day = (now().date()-timedelta(days=1)).isoformat()
            url = PREFIX+'/work_reports/day?date='+day
            control = '/lab/days/'+day
            client.put(control, json={'stage': 'pending', 'user_ids': [5012]}).raise_for_status()
            worker = client.get(url).json()['workers'][0]
            self.assertIsNone(worker['totals']['hectares'])
            client.put(control, json={'stage': 'partial', 'user_ids': [5012]}).raise_for_status()
            report = client.get(url).json()
            self.assertFalse(report['complete'])
            self.assertIsNone(report['workers'][0]['totals']['amount'])
            client.put(control, json={'stage': 'complete', 'user_ids': [5012]}).raise_for_status()
            report = client.get(url).json()
            self.assertTrue(report['complete'])
            self.assertEqual(report['workers'][0]['totals']['amount'], '6975.00')
            single = client.get(PREFIX+'/work_reports/worker', params={'date': day,'user_id': 5012}).json()
            self.assertEqual(single['worker'], report['workers'][0])
            client.put(control, json={'stage': 'unavailable', 'user_ids': [5012]}).raise_for_status()
            self.assertEqual(client.get(url).status_code, 503)
