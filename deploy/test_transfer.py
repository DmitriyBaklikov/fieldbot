import json,os,sqlite3,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from cryptography.fernet import Fernet
from deploy import migration
from deploy.run_server import load_runtime
from deploy.team_report import build

class TransferTests(unittest.TestCase):
    def source(self,base):
        root=base/'source';data=root/'var/local-bot';data.mkdir(parents=True)
        settings={'MINIAPP_TELEGRAM_TOKEN':'test-bot','MINIAPP_PULL_TOKEN':'test-pull',
                  'MINIAPP_DW_TENANT_ID':'56,57','MINIAPP_DW_REPORTS_BASE':'https://example.test',
                  'MINIAPP_DW_REPORTS_TOKEN':'test-dw','MINIAPP_CHIEFS':'telegram:1'}
        (root/'.env.local').write_text('\n'.join(k+'='+v for k,v in settings.items()))
        keys={'MINIAPP_SESSION_SECRET':'s'*48,'MINIAPP_CREDENTIAL_KEY':Fernet.generate_key().decode(),'MINIAPP_DW_MOCK_TOKEN':'mock'}
        (data/'keys.json').write_text(json.dumps(keys))
        for name in ('miniapp.sqlite3','dw.sqlite3'):
            db=sqlite3.connect(data/name)
            if name=='miniapp.sqlite3':
                for table in ('profiles','accounts','reservations','dw_tenant_person_links'):
                    db.execute('CREATE TABLE '+table+'(value TEXT)')
                db.execute("INSERT INTO profiles VALUES('preserved-chief')")
            else:db.execute('CREATE TABLE legacy(value TEXT)')
            db.commit();db.close()
        return root,keys

    def test_encrypted_roundtrip_and_refusal_to_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            base=Path(temp);root,keys=self.source(base);out=base/'export'
            migration.export(root,out)
            bundle=next(out.glob('*.fbmig'));key=next(out.glob('*.key'))
            self.assertNotIn(b'test-bot',bundle.read_bytes())
            target=base/'restored';migration.restore(bundle,key,target)
            restored=json.loads((target/'secrets/runtime.json').read_text())
            self.assertEqual(restored['MINIAPP_SESSION_SECRET'],keys['MINIAPP_SESSION_SECRET'])
            self.assertNotIn('MINIAPP_URL',restored)
            with self.assertRaises(AssertionError):migration.restore(bundle,key,target)
            with patch.dict(os.environ,{'APP_DOMAIN':'bot.valid-domain.net','MINIAPP_BACKGROUND':'0'}):
                env=load_runtime(target/'secrets/runtime.json',target/'data')
            self.assertEqual(env['MINIAPP_BACKGROUND'],'0')
            self.assertEqual(env['MINIAPP_URL'],'https://bot.valid-domain.net/mobile')
            self.assertEqual(env['MINIAPP_DW_MOCK_SEED'],'0')
            self.assertEqual(env['MINIAPP_DW_MOCK_URL'],'http://127.0.0.1:3110')

    def test_wrong_encryption_key_does_not_restore_data(self):
        with tempfile.TemporaryDirectory() as temp:
            base=Path(temp);root,_=self.source(base);migration.export(root,base/'export')
            wrong=base/'wrong.key';wrong.write_bytes(Fernet.generate_key())
            with self.assertRaises(Exception):
                migration.restore(next((base/'export').glob('*.fbmig')),wrong,base/'target')
            self.assertFalse((base/'target/data/miniapp.sqlite3').exists())

    def test_report_uses_both_wineries_and_original_dw_names(self):
        day='2026-12-12'
        wineries=[{'tenant_id':tenant,'tenant_name':name,'date':day,
                    'people':[{'full_name':'DW Worker','hectares':'1.23'}] if tenant=='57' else [],
                    'totals':{'passed_hectares':'1.234' if tenant=='57' else '0'}}
                   for tenant,name in [('56','Наш Крым'),('57','Жемчужина')]]
        body=build(day,{'wineries':wineries,'totals':{'passed_hectares':'1.234'}})
        self.assertIn('Наш Крым',body);self.assertIn('Жемчужина',body)
        self.assertIn('DW Worker — 1,23 га.',body)
        self.assertNotIn('Таранюк',body);self.assertNotIn('₽',body)

if __name__=='__main__':unittest.main()
