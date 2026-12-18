"""Encrypted migration export, integrity-checked restore and safe SQLite backups."""
import argparse,base64,hashlib,json,os,secrets,sqlite3,tempfile
from contextlib import closing
from datetime import datetime,timezone
from pathlib import Path
from cryptography.fernet import Fernet

def backup_db(source,dest):
    uri=Path(source).resolve().as_uri()+'?mode=ro'
    with closing(sqlite3.connect(uri,uri=True)) as original, closing(sqlite3.connect(dest)) as target:
        original.backup(target)
        assert target.execute('PRAGMA integrity_check').fetchone()[0]=='ok','SQLite integrity check failed'

def export(root,out):
    root=Path(root);out=Path(out);out.mkdir(parents=True,exist_ok=True)
    values=dict(line.split('=',1) for line in (root/'.env.local').read_text(encoding='utf-8-sig').splitlines()
                if '=' in line and not line.lstrip().startswith('#'))
    values.pop('MINIAPP_URL',None)
    values.update(json.loads((root/'var/local-bot/keys.json').read_text(encoding='utf-8-sig')))
    assert set(values['MINIAPP_DW_TENANT_ID'].split(','))=={'56','57'}
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    payload={'format':1,'exported_at_utc':stamp,'files':{}}
    with tempfile.TemporaryDirectory() as temp:
        for name in ('miniapp.sqlite3','dw.sqlite3'):
            target=Path(temp)/name
            backup_db(root/'var/local-bot'/name,target)
            payload['files']['data/'+name]=base64.b64encode(target.read_bytes()).decode()
        with closing(sqlite3.connect(Path(temp)/'miniapp.sqlite3')) as db:
            counts={t:db.execute('SELECT count(*) FROM '+t).fetchone()[0] for t in ('profiles','accounts','reservations','dw_tenant_person_links')}
    payload['files']['secrets/runtime.json']=base64.b64encode(json.dumps(values,ensure_ascii=False).encode()).decode()
    key=Fernet.generate_key()
    prefix=out/('fieldbot-private-'+stamp)
    encrypted=prefix.with_suffix('.fbmig');keyfile=prefix.with_suffix('.key')
    for path,body in ((encrypted,Fernet(key).encrypt(json.dumps(payload).encode())),(keyfile,key+b'\n')):
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'wb') as file:file.write(body)
    manifest={'exported_at_utc':stamp,'snapshot_counts':counts,
              'encrypted_file':encrypted.name,'sha256':hashlib.sha256(encrypted.read_bytes()).hexdigest(),
              'note':'Initial export is a snapshot; stop the old bot and re-export for final cutover.'}
    (out/('migration-manifest-'+stamp+'.json')).write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'encrypted_file':str(encrypted),'key_file':str(keyfile),'counts':counts},ensure_ascii=False))

def restore(bundle,keyfile,destination):
    base=Path(destination).resolve()
    payload=json.loads(Fernet(Path(keyfile).read_bytes().strip()).decrypt(Path(bundle).read_bytes()))
    assert payload['format']==1
    expected={'data/miniapp.sqlite3','data/dw.sqlite3','secrets/runtime.json'}
    assert set(payload['files'])==expected,'Unexpected migration file set'
    for relative in expected:
        assert not (base/relative).exists(), 'Refusing to overwrite existing files; restore into an empty directory'
    decoded={name:base64.b64decode(value,validate=True) for name,value in payload['files'].items()}
    settings=json.loads(decoded['secrets/runtime.json'])
    assert len(settings['MINIAPP_SESSION_SECRET'])>=32
    with tempfile.TemporaryDirectory() as temp:
        for relative in ('data/miniapp.sqlite3','data/dw.sqlite3'):
            file=Path(temp)/Path(relative).name;file.write_bytes(decoded[relative])
            with closing(sqlite3.connect(file)) as db:
                assert db.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
    for relative,body in decoded.items():
        path=base/relative;path.parent.mkdir(parents=True,exist_ok=True)
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'wb') as file:file.write(body)
    if os.name=='posix' and os.geteuid()==0:
        for folder in ('data','secrets'):
            os.chown(base/folder,10001,10001);os.chmod(base/folder,0o700)
        for relative in expected:os.chown(base/relative,10001,10001)
    print('Restored both databases and original keys. No bot process or delivery started.')

def backup(data,out):
    data=Path(data);out=Path(out);out.mkdir(parents=True,exist_ok=False)
    for name in ('miniapp.sqlite3','dw.sqlite3'):backup_db(data/name,out/name)
    print('SQLite backups complete. For one consistent cutover snapshot, stop writers first.')

def main():
    parser=argparse.ArgumentParser();sub=parser.add_subparsers(dest='command',required=True)
    exp=sub.add_parser('export');exp.add_argument('--root',required=True);exp.add_argument('--out',required=True)
    imp=sub.add_parser('restore');imp.add_argument('bundle');imp.add_argument('--key-file',required=True);imp.add_argument('--destination',default='.')
    bak=sub.add_parser('backup');bak.add_argument('--data',default='/data');bak.add_argument('--out',required=True)
    args=parser.parse_args()
    if args.command=='export':export(args.root,args.out)
    elif args.command=='restore':restore(args.bundle,args.key_file,args.destination)
    else:backup(args.data,args.out)
if __name__=='__main__':main()
