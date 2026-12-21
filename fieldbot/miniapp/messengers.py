import json
import logging
from threading import Event, Thread
from time import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request,urlopen

from fastapi import HTTPException
from ..app import Telegram, TelegramError
from .auth import code_value, consume
from .crew import account, connect_account
from .db import atomic, open_db, save_setting, setting

log = logging.getLogger(__name__)

class Max:
    def __init__(self, token):
        self.token = token

    def call(self, method, query=None, data=None):
        path = 'https://platform-api2.max.ru/'+method
        if query:
            path += '?'+urlencode(query)
        headers = {'Authorization':self.token,'Accept':'application/json'}
        if data is not None:
            headers['Content-Type'] = 'application/json'
        req = Request(path,json.dumps(data).encode() if data is not None else None,headers)
        try:
            with urlopen(req,timeout=25) as response:
                return json.load(response)
        except HTTPError as exc:
            raise TelegramError('MAX '+method,exc.code) from None
        except (URLError,ValueError):
            raise TelegramError('MAX '+method,0) from None

class Messengers:
    def __init__(self, config, cipher):
        self.config, self.cipher = config,cipher
        self.clients = {}
        if not config.demo:
            if config.telegram_token:
                self.clients['telegram'] = Telegram(config.telegram_token)
            if config.max_token:
                self.clients['max'] = Max(config.max_token)
        self.stop_event = Event()
        self.threads = []

    def send(self, platform, remote_id, text, payload=None, *, remove_keyboard=False):
        client = self.clients[platform]
        if platform=='telegram':
            params = {'reply_markup':{'remove_keyboard':True}} if remove_keyboard else {}
            if payload is not None and self.config.app_url and not remove_keyboard:
                url = self.config.app_url + ('?'+urlencode({'start':payload}) if payload else '')
                params['reply_markup'] = {'inline_keyboard':[[{'text':'Открыть миниапп','web_app':{'url':url}}]]}
            return client.send(int(remote_id),text,**params)
        message = {'text':text}
        if payload is not None and self.config.max_name:
            button = {'type':'open_app','text':'Открыть миниапп','web_app':self.config.max_name}
            if payload:
                button['payload'] = payload
            message['attachments'] = [{'type':'inline_keyboard','payload':{'buttons':[[button]]}}]
        return client.call('messages',{'user_id':remote_id},message)

    def start_chat(self, db, platform, remote_id, payload):
        identity = (platform,str(remote_id))
        with atomic(db):
            connect_account(db,identity,private=True)
            if payload == 'unsubscribe':
                db.execute('UPDATE accounts SET client=0 WHERE platform=? AND remote_id=?',identity)
                db.execute("UPDATE outbox SET status='cancelled' WHERE platform=? AND remote_id=? "
                           "AND status='pending' AND report_view LIKE 'client:%'",identity)
                return 'Подписка на отчёт отключена.',None
            if payload.startswith('sub_'):
                try:
                    code_value(db,payload[4:],'subscription')
                except HTTPException as error:
                    return error.detail, None
                consume(db,payload[4:])
                db.execute('UPDATE accounts SET client=1 WHERE platform=? AND remote_id=?', identity)
                return 'Подписка подключена. После утверждения вам придёт отчёт с ФИО и гектарами. Для отписки отправьте /unsubscribe.',None
            entry = account(db,*identity)
            if entry['client'] and not entry['profile_id'] and not payload.startswith(('inv_','link_')):
                return 'Подписка активна. Для отписки отправьте /unsubscribe.',None
        return 'Откройте миниапп кнопкой меню, чтобы посмотреть смены и свою запись.',payload

    @staticmethod
    def remember_group(db, update):
        expected = setting(db, 'report-chat-discovery-title')
        if not expected:
            return
        event = update.get('my_chat_member') or update.get('message') or {}
        chat = event.get('chat') or {}
        if chat.get('type') not in ('group','supergroup') or chat.get('title') != expected:
            return
        actor = str((event.get('from') or {}).get('id',''))
        owner = db.execute("SELECT 1 FROM accounts a JOIN profiles p ON p.id=a.profile_id "
                           "WHERE a.platform='telegram' AND a.remote_id=? AND p.role='chief'", (actor,)).fetchone()
        if not owner:
            return
        # Discovery only: never retain group messages or activate report delivery here.
        save_setting(db, 'telegram-group:'+str(chat['id']), json.dumps({
            'chat_id':chat['id'], 'title':chat['title'], 'type':chat['type']}, ensure_ascii=False))

    def poll(self, platform):
        client = self.clients[platform]
        while not self.stop_event.is_set():
            try:
                with open_db(self.config.db_path) as db:
                    offset = setting(db,'cursor:'+platform)
                    if platform=='telegram':
                        updates = client.call('getUpdates',offset=int(offset or 0),timeout=10,
                                              allowed_updates=['message','my_chat_member'])
                    else:
                        args = {'timeout':10,'types':'bot_started,message_created'}
                        if offset is not None:
                            args['marker'] = offset
                        result = client.call('updates',args)
                        updates = result['updates']
                    for update in updates:
                        try:
                            if platform=='telegram':
                                self.remember_group(db,update)
                            parsed = self.incoming(platform,update)
                            if parsed:
                                user,payload = parsed
                                message,launch = self.start_chat(db,platform,user,payload)
                                if platform=='telegram':
                                    self.send(platform,user,message,remove_keyboard=True)
                                    if launch:
                                        self.send(platform,user,'Продолжить в миниаппе',launch)
                                else:
                                    self.send(platform,user,message,launch)
                        except (TelegramError,KeyError,ValueError,TypeError) as error:
                            log.warning('%s incoming update failed: %s',platform,type(error).__name__)
                        if platform=='telegram':
                            save_setting(db,'cursor:'+platform,update['update_id']+1)
                    if platform=='max' and result.get('marker') is not None:
                        save_setting(db,'cursor:'+platform,result['marker'])
            except (OSError,ValueError,KeyError,TelegramError) as error:
                log.warning('%s polling unavailable: %s',platform,type(error).__name__)
                self.stop_event.wait(5)

    @staticmethod
    def incoming(platform, update):
        if platform=='max' and update.get('update_type')=='bot_started':
            return str(update['user']['user_id']),update.get('payload') or ''
        message = update.get('message',{})
        if platform=='telegram':
            if message.get('chat',{}).get('type')!='private':
                return None
            user,text = message['from']['id'],message.get('text','')
        else:
            if message.get('recipient',{}).get('chat_type')!='dialog' or message.get('sender',{}).get('is_bot'):
                return None
            user,text = message['sender']['user_id'],message.get('body',{}).get('text','')
        words = text.split(maxsplit=1)
        if not words:
            return None
        if text in {'🧪 Проверить весь цикл','📅 Записаться на работу','🗓 Записаться на работу',
                    '🗓 Мой график','📅 Мой график','📊 Моя выработка','👥 План бригады','📈 Статистика'}:
            return str(user),''
        command = words[0].split('@')[0]
        if command=='/start':
            return str(user),words[1] if len(words)>1 else ''
        if command=='/unsubscribe':
            return str(user),'unsubscribe'

    def start(self):
        for platform in self.clients:
            thread = Thread(target=self.poll,args=(platform,),daemon=True)
            thread.start()
            self.threads.append(thread)

    def deliver(self, db, only_key=None):
        # Old drafts must not direct people to the removed report-review section.
        db.execute("UPDATE outbox SET status='cancelled' WHERE key LIKE 'report-draft:%' "
                   "AND status IN ('pending','sending','uncertain')")
        # Credentials are handed out in person, including registrations queued by older versions.
        db.execute("UPDATE outbox SET status='cancelled',body='' WHERE key LIKE 'credentials:%' "
                   "AND status IN ('pending','sending','uncertain')")
        for platform in (('demo',) if self.config.demo else self.clients):
            rows = db.execute("SELECT * FROM outbox WHERE status='pending' AND retry_at<=? AND platform=? "
                              'AND (? IS NULL OR key=?) ORDER BY rowid LIMIT 8',(int(time()),platform,only_key,only_key)).fetchall()
            for row in rows:
                with atomic(db):
                    if not db.execute("UPDATE outbox SET status='sending',attempts=attempts+1 WHERE key=? AND status='pending'",
                                      (row['key'],)).rowcount:
                        continue
                try:
                    body = self.cipher.decrypt(row['body'].encode()).decode() if row['secret'] else row['body']
                    if not self.config.demo:
                        self.send(platform,row['remote_id'],body)
                except TelegramError as error:
                    if error.code==429:
                        db.execute("UPDATE outbox SET status='pending',retry_at=? WHERE key=?",(int(time())+120,row['key']))
                    elif error.code in (400,401,403,404):
                        db.execute("UPDATE outbox SET status='rejected' WHERE key=?",(row['key'],))
                    else:
                        db.execute("UPDATE outbox SET status='uncertain' WHERE key=?",(row['key'],))
                except Exception:
                    db.execute("UPDATE outbox SET status='uncertain' WHERE key=?",(row['key'],))
                else:
                    keep_demo_body = self.config.demo and bool(self.config.dw_mock_url)
                    db.execute("UPDATE outbox SET status='sent',body=CASE WHEN secret=1 AND ?=0 THEN '' ELSE body END WHERE key=?",
                               (keep_demo_body,row['key']))
