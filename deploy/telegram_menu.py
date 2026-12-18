"""Switch menu only when operator runs this explicitly after successful cutover."""
import argparse,json,os
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request,urlopen
import sqlite3

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--apply',action='store_true');args=parser.parse_args()
    domain=os.environ['APP_DOMAIN'];parsed=urlsplit('https://'+domain)
    assert parsed.hostname==domain and not parsed.path
    secret=json.loads(Path('/run/secrets/runtime').read_text())
    with sqlite3.connect('file:/data/miniapp.sqlite3?mode=ro',uri=True) as db:
        chats=[int(row[0]) for row in db.execute("SELECT remote_id FROM accounts WHERE platform='telegram' AND private_chat=1")]
    url=f'https://{domain}/mobile'
    print(json.dumps({'url':url,'personal_menu_count':len(chats),'apply':args.apply}))
    if not args.apply:return
    for chat in [None,*chats]:
        data={'menu_button':{'type':'web_app','text':'Открыть миниапп','web_app':{'url':url}}}
        if chat is not None:data['chat_id']=chat
        req=Request('https://api.telegram.org/bot'+secret['MINIAPP_TELEGRAM_TOKEN']+'/setChatMenuButton',
                    json.dumps(data).encode(),{'Content-Type':'application/json'})
        try:
            with urlopen(req,timeout=20) as response:assert json.load(response).get('ok')
        except Exception as error:
            raise SystemExit('Menu update failed: '+type(error).__name__) from None
    print('All registered private chat menus and default menu updated; no messages sent.')
if __name__=='__main__':main()
