import unittest
from unittest.mock import patch
from fieldbot.miniapp.digital_winery import DigitalWinery, DigitalWineryGroup


class ReportTimesheetTests(unittest.TestCase):
    def test_report_uses_only_timesheet_rows_and_decimal_sum(self):
        def response(client, resource, **params):
            self.assertEqual(resource, 'timesheet')
            self.assertEqual(params, {'date_from': '2026-12-12', 'date_to': '2026-12-12'})
            values = [] if client.tenant == '56' else ['1.46', '12.01']
            return {'period': params, 'people': [
                {'id': i, 'full_name': 'DW '+str(i), 'entries': [
                    {'date': '2026-12-12', 'hectares': value}]} for i, value in enumerate(values)]}
        with patch.object(DigitalWinery, 'get', response):
            report = DigitalWineryGroup('https://example.com', 'test', '56,57', 'unused').report_daily('2026-12-12')
        self.assertEqual(report['totals']['passed_hectares'], '13.47')
        self.assertEqual(report['wineries'][0]['totals']['passed_hectares'], '0')
        self.assertEqual(report['wineries'][1]['totals']['passed_hectares'], '13.47')

