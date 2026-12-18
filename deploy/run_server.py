"""One bot poller, one API, and a loopback-only legacy registry compatibility service."""
from contextlib import ExitStack
import json,os,signal,subprocess,sys,time
from pathlib import Path
from urllib.request import build_opener,ProxyHandler
from urllib.parse import urlsplit

def load_runtime(secret=Path('/run/secrets/runtime'), data=Path('/data')):
    settings=json.loads(secret.read_text(encoding='utf-8-sig'))
    for key,value in settings.items():
        if not isinstance(value,str):raise ValueError('Runtime values must be strings')
        if not key.startswith(('MINIAPP_','VINOLOG_')):raise ValueError('Unexpected runtime key')
    domain=os.environ.get('APP_DOMAIN','')
    parsed=urlsplit('https://'+domain)
    if not domain or parsed.hostname!=domain or parsed.path or parsed.port or domain.endswith('.example.com'):
        raise ValueError('Set a real APP_DOMAIN without scheme, path or port')
    required=('MINIAPP_SESSION_SECRET','MINIAPP_CREDENTIAL_KEY','MINIAPP_DW_MOCK_TOKEN','MINIAPP_PULL_TOKEN','MINIAPP_TELEGRAM_TOKEN')
    if any(not settings.get(k) for k in required):raise ValueError('Missing runtime secrets')
    if len(settings['MINIAPP_SESSION_SECRET'])<32:raise ValueError('Invalid session secret')
    if set(settings.get('MINIAPP_DW_TENANT_ID','').split(','))!={'56','57'}:
        raise ValueError('Both DW tenants 56 and 57 are required')
    for name in ('miniapp.sqlite3','dw.sqlite3'):
        if not (data/name).is_file():raise ValueError('Import both migration databases before starting')
    env={k:v for k,v in os.environ.items() if not k.startswith(('MINIAPP_','VINOLOG_'))}
    env.update(settings)
    env.update(MINIAPP_URL=f'https://{domain}/mobile', MINIAPP_DEMO='0',
               MINIAPP_DB=str(data/'miniapp.sqlite3'), MINIAPP_DW_MOCK_DB=str(data/'dw.sqlite3'),
               MINIAPP_DW_MOCK_URL='http://127.0.0.1:3110', MINIAPP_DW_MOCK_SEED='0',
               MINIAPP_BACKGROUND=os.environ.get('MINIAPP_BACKGROUND','0'))
    if env['MINIAPP_BACKGROUND'] not in ('0','1'):raise ValueError('Invalid background setting')
    return env

def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:proc.wait(timeout=12)
        except subprocess.TimeoutExpired:proc.kill();proc.wait()

def start(stack,factory,host,port,health,env):
    proc=subprocess.Popen([sys.executable,'-m','uvicorn',factory,'--factory','--host',host,
                           '--port',str(port),'--workers','1','--no-access-log','--no-proxy-headers'],env=env)
    stack.callback(stop,proc)
    opener=build_opener(ProxyHandler({}))
    deadline=time.monotonic()+30
    while time.monotonic()<deadline:
        if proc.poll() is not None:raise RuntimeError('Application process exited during startup')
        try:
            with opener.open(f'http://127.0.0.1:{port}{health}',timeout=1) as response:
                if json.load(response).get('status')=='ok':return proc
        except (OSError,ValueError):time.sleep(.25)
    raise RuntimeError('Application startup health check failed')

def main():
    signal.signal(signal.SIGTERM,lambda *_:sys.exit(0))
    try:
        env=load_runtime()
        with ExitStack() as stack:
            legacy=start(stack,'fieldbot.miniapp.dw_mock:create_app','127.0.0.1',3110,'/health',env)
            app=start(stack,'fieldbot.miniapp.server:create_app','0.0.0.0',3100,'/api/health',env)
            print('Server pilot started; legacy registry is internal; background='+env['MINIAPP_BACKGROUND'],flush=True)
            while legacy.poll() is None and app.poll() is None:time.sleep(.5)
            raise RuntimeError('A required process stopped')
    except (OSError,ValueError,RuntimeError) as error:
        print(type(error).__name__+': '+str(error),file=sys.stderr)
        return 1
if __name__=='__main__':sys.exit(main())
