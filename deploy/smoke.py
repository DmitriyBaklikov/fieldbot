"""Read-only smoke checks. No registration, bookings, report approval or messages."""
import argparse,json,os
from pathlib import Path
from urllib.request import Request,urlopen
from urllib.error import HTTPError

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--base-url');parser.add_argument('--day',required=True)
    parser.add_argument('--authenticated',action='store_true');parser.add_argument('--dw',action='store_true')
    args=parser.parse_args();base=(args.base_url or 'https://'+os.environ['APP_DOMAIN']).rstrip('/')
    secret=json.loads(Path('/run/secrets/runtime').read_text()) if args.authenticated or args.dw else {}
    def request(path,token=''):
        headers={'Accept':'application/json','User-Agent':'FieldbotSmoke/1.0'}
        if token:headers['Authorization']='Bearer '+token
        try:
            with urlopen(Request(base+path,headers=headers),timeout=40) as response:return response.status,json.load(response)
        except HTTPError as error:return error.code,None
        except Exception as error:raise SystemExit('Connection failed: '+type(error).__name__) from None
    status,data=request('/api/health');assert status==200 and data['status']=='ok';print('health: 200')
    path='/api/v1/participants?day='+args.day
    status,_=request(path);assert status==401;print('participants without key: 401')
    if args.authenticated:
        status,data=request(path,secret['MINIAPP_PULL_TOKEN']);assert status==200
        assert data['day']==args.day
        assert all('middle_name' not in p for p in data['people'])
        print(json.dumps({'participants_status':status,'day':data['day'],'count':len(data['people'])}))
    if args.dw:
        status,data=request('/api/v1/dw/production?day='+args.day,secret['MINIAPP_PULL_TOKEN'])
        assert status==200 and {w['tenant_id'] for w in data['wineries']}=={'56','57'}
        print('DW production: 200, both tenants present')
if __name__=='__main__':main()
