from contextlib import asynccontextmanager
from datetime import timedelta
import hmac
import json
from pathlib import Path
from threading import Thread
import logging
import secrets
from time import time, perf_counter
from logging.handlers import RotatingFileHandler
from threading import Lock

from cryptography.fernet import Fernet
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from starlette.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from typing import Literal

from ..forecast import fetch_forecast, interpret_day
from ..store import now
from . import crew, reports
from .auth import ROLES, Sessions, code_value, consume, issue_code, platform_identity
from .config import Config
from .db import atomic, initialize, open_db, save_setting, setting
from .dw_contract import LocalDW, SAMPLE_PEOPLE
from .messengers import Messengers
from .vinolog import DemoVinolog, UpstreamError, Vinolog

STATIC = Path(__file__).parent / 'static'
log = logging.getLogger(__name__)
_http_journal_lock = Lock()

def write_http_event(db_path, event):
    if db_path == ':memory:':
        return
    path = Path(db_path).parent / 'http-access.jsonl'
    try:
        with _http_journal_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(path, maxBytes=5_000_000, backupCount=3, encoding='utf-8', delay=True)
            try:
                record = logging.LogRecord('http-access', logging.INFO, '', 0,
                                           json.dumps(event, ensure_ascii=False), (), None)
                handler.emit(record)
            finally:
                handler.close()
    except OSError:
        log.warning('HTTP journal write unavailable')


class Launch(BaseModel):
    platform: Literal['telegram','max']
    init_data: str = Field(max_length=16000)

class Registration(BaseModel):
    full_name: str = Field(max_length=150)
    phone: str = Field(max_length=35)
    code: str = Field(default='',max_length=100)

class Code(BaseModel):
    code: str = Field(min_length=10,max_length=100)

class TestTeamReport(BaseModel):
    day: str = Field(pattern=r'^\d{4}-\d{2}-\d{2}$')

class ShiftConfirmation(BaseModel):
    answer: Literal['confirmed','declined']

class DayUpdate(BaseModel):
    state: Literal['open','closed']

class DWPersonLink(BaseModel):
    tenant_id: str = Field(default='',pattern=r'^\d{0,20}$')
    dw_person_id: str = Field(pattern=r'^\d{1,20}$')
    day: str | None = Field(default=None,pattern=r'^\d{4}-\d{2}-\d{2}$')

class ShiftDetails(BaseModel):
    meeting_place: str = Field(default='',max_length=300)
    meeting_time: str = Field(default='',pattern=r'^(?:|(?:[01]\d|2[0-3]):[0-5]\d)$')
    work_comment: str = Field(default='',max_length=3000)

class PhoneLink(BaseModel):
    phone: str = Field(min_length=10,max_length=35)

class Foreman(BaseModel):
    profile_id: int | None

class TeamRole(BaseModel):
    role: Literal['foreman','chief']

class Move(BaseModel):
    source: str
    destination: str

class Approval(BaseModel):
    revision: int = Field(ge=1)

def seed(db, *, local_dw=False):
    with atomic(db):
        if setting(db,'demo-seeded'):
            return
        for pid,(role,(dw_id,name,phone)) in enumerate(SAMPLE_PEOPLE.items(), 1):
            db.execute('INSERT INTO profiles VALUES(?,?,?,?,?)',
                       (pid,name,phone if local_dw else '+70000000000',role,str(dw_id) if local_dw else 'demo-'+role))
            db.execute("INSERT INTO accounts VALUES('demo',?,?,0,1)",(role,pid))
        today = now().date()
        for delta, state in ((-1,'open'),(0,'open'),(1,'open'),(3,'open'),(4,'closed'),(5,'open')):
            day = (today+timedelta(days=delta)).isoformat()
            db.execute('INSERT INTO shifts(day,state,foreman_id) VALUES(?,?,?)',(day,state,2 if state=='open' else None))
            if state=='open':
                db.execute("INSERT INTO reservations VALUES(?,1,'booked',1)",(day,))
                if delta<=0:
                    db.execute("INSERT INTO reservations VALUES(?,2,'booked',2)",(day,))
        save_setting(db,'demo-seeded','1')

def background(db, config, vinolog):
    stamp = now()
    weather_at = int(setting(db,'weather-checked','0'))
    initial = not db.execute('SELECT 1 FROM shifts WHERE forecast IS NOT NULL').fetchone()
    if not config.demo and stamp.timestamp()>=weather_at+600 and (
        initial or (stamp.hour>=10 and setting(db,'weather-day')!=stamp.date().isoformat())
    ):
        save_setting(db,'weather-checked',int(stamp.timestamp()))
        try:
            crew.sync_weather(db,fetch_forecast,interpret_day,at=stamp)
            if stamp.hour>=10:
                save_setting(db,'weather-day',stamp.date().isoformat())
        except (OSError,ValueError,TypeError,KeyError,HTTPException):
            log.warning('Forecast refresh unavailable')
    for offset in range(7):
        if not offset and stamp.hour<19:
            continue
        day = (stamp.date()-timedelta(days=offset)).isoformat()
        shift = db.execute("SELECT 1 FROM shifts WHERE day=? AND state='open'",(day,)).fetchone()
        if offset and not shift and not reports.latest(db,day):
            continue
        existing = reports.latest(db,day)
        if offset and existing and existing['status']=='approved' and json.loads(existing['snapshot'])['complete']:
            continue
        if stamp.timestamp()<int(setting(db,'report-check:'+day,'0'))+600:
            continue
        save_setting(db,'report-check:'+day,int(stamp.timestamp()))
        try:
            if isinstance(vinolog, LocalDW):
                vinolog.sync_shift(db,day)
            reports.prepare(db,day,vinolog)
        except UpstreamError:
            log.warning('Timesheet unavailable for %s',day)

def create_app(config=None):
    config = config or Config.from_env()
    # Persist a stable encryption key for production deliveries across restarts.
    cipher = Fernet(config.credential_key.encode()) if config.credential_key else None
    if config.demo and cipher is None:
        key = hmac.digest(config.session_secret.encode(),b'demo-credential-key','sha256')
        from base64 import urlsafe_b64encode
        cipher = Fernet(urlsafe_b64encode(key))
    local_dw = LocalDW(config.dw_mock_url,config.dw_mock_token) if config.dw_mock_url else None
    vinolog = local_dw or (DemoVinolog() if config.demo else Vinolog(config.vinolog_base,config.vinolog_token,
                            config.registry_path,config.assignments_path,config.timesheet_path))
    from .digital_winery import create_digital_winery
    real_dw = create_digital_winery(config.dw_reports_base,config.dw_reports_token,config.dw_tenant_id,config.db_path,vinolog)
    if config.dw_reports_base:
        vinolog = real_dw
    sessions = Sessions(config.session_secret)
    messenger = Messengers(config,cipher)
    initialize(config.db_path)

    def sync_shift(db, day):
        if local_dw:
            try:
                return local_dw.sync_shift(db,day)
            except UpstreamError:
                log.warning('Local DW shift sync will be retried for %s',day)
        return None

    if config.demo:
        with open_db(config.db_path) as db:
            seed(db,local_dw=bool(local_dw))
            if not reports.latest(db,now().date().isoformat()):
                if local_dw:
                    for row in db.execute('SELECT day FROM shifts').fetchall():
                        sync_shift(db,row['day'])
                try:
                    reports.prepare(db,now().date().isoformat(),vinolog)
                except UpstreamError:
                    log.warning('Initial timesheet unavailable')
    else:
        with open_db(config.db_path) as db:
            db.execute("UPDATE outbox SET status='uncertain' WHERE status='sending'")

    def scheduled_loop():
        while not messenger.stop_event.is_set():
            try:
                with open_db(config.db_path) as db:
                    if local_dw:
                        for row in db.execute("SELECT day FROM shifts WHERE state IN ('open','closed')").fetchall():
                            sync_shift(db,row['day'])
                    background(db,config,vinolog)
            except Exception:
                log.error('Scheduled collection failed')
            messenger.stop_event.wait(25)

    def confirmation_loop():
        from . import confirmations
        while not messenger.stop_event.is_set():
            try:
                with open_db(config.db_path) as db:
                    confirmations.scheduled(db,now())
            except Exception:
                log.error('Shift confirmation scheduling failed')
            messenger.stop_event.wait(15)

    def delivery_loop():
        while not messenger.stop_event.is_set():
            try:
                with open_db(config.db_path) as db:
                    messenger.deliver(db)
            except Exception:
                log.error('Delivery loop failed')
            messenger.stop_event.wait(2)

    @asynccontextmanager
    async def lifespan(app):
        if config.background:
            messenger.start()
            for loop in (scheduled_loop,delivery_loop,confirmation_loop):
                Thread(target=loop,daemon=True).start()
        yield
        messenger.stop_event.set()

    app = FastAPI(title='Миниапп полевой бригады', version='1.0', lifespan=lifespan,
                  docs_url='/api/docs', redoc_url=None, openapi_url='/api/openapi.json')
    app.add_middleware(GZipMiddleware, minimum_size=500)
    app.mount('/assets',StaticFiles(directory=STATIC),name='assets')
    # One compressed document avoids two serial tunnel requests on a cold start.
    mobile_html = (STATIC/'index.html').read_text(encoding='utf-8')
    import re
    mobile_html = re.sub(r'<link rel="stylesheet" href="/assets/style.css[^"]*">',
                         lambda _: '<style>'+(STATIC/'style.css').read_text(encoding='utf-8')+'</style>', mobile_html)
    mobile_html = re.sub(r'<script type="module" src="/assets/app.js[^"]*"></script>', '', mobile_html)
    mobile_js = (STATIC/'app.js').read_text(encoding='utf-8').replace('</script', '<\\/script')
    mobile_html = mobile_html.replace('</body>', '<script>'+mobile_js+'</script></body>')

    @app.middleware('http')
    async def http_journal(request: Request, call_next):
        started = perf_counter()
        request_id = secrets.token_hex(8)
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            response.headers['X-Request-ID'] = request_id
            return response
        finally:
            route = request.scope.get('route')
            # Use route templates, never arbitrary URLs, headers, query strings or bodies.
            path = getattr(route, 'path', '<unmatched>')
            day = request.path_params.get('day') or request.query_params.get('day', '')
            if not isinstance(day, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
                day = None
            write_http_event(config.db_path, {
                'at': now().isoformat(), 'request_id': request_id,
                'method': request.method, 'path': path, 'day': day,
                'status': status, 'duration_ms': round((perf_counter()-started)*1000, 1)
            })

    @app.middleware('http')
    async def headers(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith('/assets/') and request.query_params.get('v') and not config.demo:
            response.headers['Cache-Control']='public, max-age=31536000, immutable'
        if request.url.path.startswith('/api') or request.url.path in ('/','/mobile') or (config.demo and request.url.path.startswith('/assets/')):
            response.headers['Cache-Control']='no-store'
        response.headers['X-Content-Type-Options']='nosniff'
        response.headers['Referrer-Policy']='no-referrer'
        return response

    @app.exception_handler(UpstreamError)
    async def integration_error(request, exc):
        from fastapi.responses import JSONResponse
        return JSONResponse({'detail':str(exc)},status_code=503)

    def database():
        with open_db(config.db_path) as db:
            yield db

    def identity(authorization: str = Header(default='')):
        if not authorization.startswith('Bearer '):
            raise HTTPException(401,'Откройте миниапп из бота')
        return sessions.read(authorization[7:])

    def chief(who=Depends(identity),db=Depends(database)):
        return crew.profile(db,who,{'chief'})

    def can_approve(db, person):
        if not person or person['role']!='chief':
            return False
        if config.demo:
            owner_id = str(SAMPLE_PEOPLE['chief'][0]) if local_dw else 'demo-chief'
            return person['vinolog_id']==owner_id
        linked = db.execute('SELECT platform,remote_id FROM accounts WHERE profile_id=?',(person['id'],))
        return any(tuple(row) in config.bootstrap for row in linked)

    def require_report_time(day):
        stamp = now()
        date = crew.shift_date(day)
        if date > stamp.date() or (not config.demo and not local_dw and date==stamp.date() and stamp.hour<19):
            raise HTTPException(409,'Отчёт за сегодня доступен с 19:00 МСК')

    @app.get('/',include_in_schema=False)
    @app.get('/mobile',include_in_schema=False)
    def home():
        return HTMLResponse(mobile_html,headers={'Cache-Control':'no-store'})

    @app.get('/api/health')
    def health():
        return {'status':'ok','demo':config.demo}

    @app.post('/api/session')
    def login(data: Launch,db=Depends(database)):
        token = config.telegram_token if data.platform=='telegram' else config.max_token
        remote_id,start = platform_identity(data.platform,data.init_data,token)
        crew.connect_account(db,(data.platform,remote_id))
        return {'token':sessions.issue(data.platform,remote_id),'start':start}

    @app.post('/api/demo/session/{role}',include_in_schema=False)
    def demo_login(role: str):
        if not config.demo or role not in ROLES:
            raise HTTPException(404,'Демонстрация недоступна')
        return {'token':sessions.issue('demo',role)}

    @app.post('/api/demo/guest',include_in_schema=False)
    def demo_guest(data: Code | None = None,db=Depends(database)):
        if not config.demo:
            raise HTTPException(404)
        if data:
            code_value(db,data.code,'invite')
        remote_id='guest-'+secrets.token_urlsafe(12)
        crew.connect_account(db,('demo',remote_id),private=True)
        return {'token':sessions.issue('demo',remote_id)}

    @app.get('/api/me')
    def me(who=Depends(identity),db=Depends(database)):
        entry=crew.account(db,*who)
        row = db.execute('SELECT id,full_name,role,vinolog_id FROM profiles WHERE id=?',(entry['profile_id'],)).fetchone() if entry else None
        return {'profile':{key:row[key] for key in ('id','full_name','role')} if row else None,
                'can_approve':can_approve(db,row),'demo':config.demo,'platform':who[0],
                'today':now().date().isoformat(),'subscriber':bool(entry and entry['client']),
                'bootstrap':who in config.bootstrap,'local_dw':bool(local_dw)}

    @app.post('/api/register',status_code=201)
    def register(data: Registration,who=Depends(identity),db=Depends(database)):
        pid=crew.register(db,vinolog,cipher,who,data.full_name,data.phone,data.code,config.bootstrap)
        return {'profile_id':pid}

    @app.get('/api/invitations/{code}')
    def inspect_invitation(code: str,who=Depends(identity),db=Depends(database)):
        return {'role':code_value(db,code,'invite')}

    @app.post('/api/invites/{role}')
    def invite(role: Literal['foreman','chief'],owner=Depends(chief),db=Depends(database)):
        code=issue_code(db,'invite',role)
        return {'code':code,'telegram':config.bot_link('telegram','inv_'+code),'max':config.bot_link('max','inv_'+code)}

    @app.post('/api/link-code')
    def link_code(who=Depends(identity),db=Depends(database)):
        person=crew.profile(db,who)
        code=issue_code(db,'link',person['id'])
        return {'code':code,'telegram':config.bot_link('telegram','link_'+code),'max':config.bot_link('max','link_'+code)}

    @app.post('/api/link')
    def link(data: Code,who=Depends(identity),db=Depends(database)):
        crew.link(db,who,data.code)
        return {'linked':True}

    @app.get('/api/calendar')
    def calendar(who=Depends(identity),db=Depends(database)):
        person=crew.profile(db,who)
        return {'dates':crew.calendar(db,person),'capacity':crew.CAPACITY}

    @app.put('/api/shifts/{day}')
    def set_day(day: str,data: DayUpdate,owner=Depends(chief),db=Depends(database)):
        crew.set_day(db,day,data.state)
        sync_shift(db,day)
        return {'state':data.state}

    @app.post('/api/shifts/{day}/booking/reopen')
    def reopen_booking(day: str,owner=Depends(chief),db=Depends(database)):
        crew.reopen_booking(db,day)
        return {'booking_open':True}

    @app.put('/api/shifts/{day}/details')
    def shift_details(day: str,data: ShiftDetails,who=Depends(identity),db=Depends(database)):
        from .feedback import save_shift_details
        return save_shift_details(db,crew.profile(db,who),day,data)

    @app.post('/api/phone-links')
    def phone_link(data: PhoneLink,who=Depends(identity),db=Depends(database)):
        from .feedback import request_phone_link
        return request_phone_link(db,who,data.phone)

    @app.get('/api/phone-links')
    def phone_links(who=Depends(identity),db=Depends(database)):
        person=crew.profile(db,who)
        return [dict(row) for row in db.execute('SELECT id,platform,remote_id FROM phone_links WHERE profile_id=? AND expiry>?',
                                               (person['id'],int(time())))]

    @app.post('/api/phone-links/{request_id}/approve')
    def approve_phone_link(request_id: int,who=Depends(identity),db=Depends(database)):
        from .feedback import resolve_phone_link
        return resolve_phone_link(db,crew.profile(db,who)['id'],request_id,True)

    @app.delete('/api/phone-links/{request_id}')
    def reject_phone_link(request_id: int,who=Depends(identity),db=Depends(database)):
        from .feedback import resolve_phone_link
        return resolve_phone_link(db,crew.profile(db,who)['id'],request_id,False)

    @app.post('/api/bootstrap')
    def bootstrap(data: Launch,db=Depends(database)):
        token=config.telegram_token if data.platform=='telegram' else config.max_token
        remote_id,start=platform_identity(data.platform,data.init_data,token)
        who=(data.platform,remote_id)
        crew.connect_account(db,who)
        current=me(who=who,db=db)
        person=current['profile']
        return {'token':sessions.issue(*who),'start':start,'me':current,
                'calendar':calendar(who=who,db=db) if person else None,
                'foremen':foremen(owner=person,db=db) if person and person['role']=='chief' else []}

    @app.post('/api/test-team-report')
    def test_team_report(data: TestTeamReport, owner=Depends(chief), db=Depends(database)):
        from .team_test_report import send_test
        crew.shift_date(data.day)
        if data.day > now().date().isoformat():
            raise HTTPException(409,'Выберите сегодняшнюю или прошедшую дату')
        return send_test(db,config,real_dw,data.day,owner['id'])

    @app.get('/api/team')
    def team(owner=Depends(chief),db=Depends(database)):
        return [dict(row) for row in db.execute(
            'SELECT id,full_name,role FROM profiles ORDER BY full_name,id')]

    @app.get('/api/my-confirmations')
    def my_confirmations(who=Depends(identity),db=Depends(database)):
        from . import confirmations
        return confirmations.mine(db,crew.profile(db,who)['id'])

    @app.get('/api/team-confirmations')
    def team_confirmations(day:str,owner=Depends(chief),db=Depends(database)):
        from . import confirmations
        crew.shift_date(day)
        return confirmations.view(db,day)

    @app.post('/api/team-confirmations/{day}/request')
    def request_confirmations(day:str,owner=Depends(chief),db=Depends(database)):
        from . import confirmations
        return confirmations.request(db,day)

    @app.post('/api/my-confirmations/{day}')
    def answer_confirmation(day:str,data:ShiftConfirmation,who=Depends(identity),db=Depends(database)):
        from . import confirmations
        result=confirmations.respond(db,crew.profile(db,who)['id'],day,data.answer)
        if data.answer=='declined':sync_shift(db,day)
        return result

    @app.post('/api/my-production-report')
    def my_production_report(data: TestTeamReport,who=Depends(identity),db=Depends(database)):
        from .personal_report import queue_personal
        owner=crew.profile(db,who)
        crew.shift_date(data.day)
        if data.day>now().date().isoformat():
            raise HTTPException(409,'Выберите сегодняшнюю или прошедшую дату')
        return queue_personal(db,real_dw,data.day,owner,who,messenger)

    @app.get('/api/dw/profile-links/{profile_id}')
    def profile_links(profile_id:int,owner=Depends(chief),db=Depends(database)):
        person=db.execute('SELECT id,full_name FROM profiles WHERE id=?',(profile_id,)).fetchone()
        if not person:raise HTTPException(404,'Профиль не найден')
        from .digital_winery import TENANT_NAMES
        links={r['tenant_id']:r['dw_person_id'] for r in db.execute(
            'SELECT tenant_id,dw_person_id FROM dw_tenant_person_links WHERE profile_id=?',(profile_id,))}
        return {'profile':dict(person),'wineries':[
            {'tenant_id':t,'tenant_name':TENANT_NAMES.get(t,t),'dw_person_id':links.get(t),
             'full_name':setting(db,f'dw-link-name:{profile_id}:{t}') if links.get(t) else None}
            for t in config.dw_tenant_id.split(',')]}

    @app.put('/api/team/{profile_id}/role')
    def team_role(profile_id: int,data: TeamRole,owner=Depends(chief),db=Depends(database)):
        from .db import atomic
        with atomic(db):
            actor=db.execute('SELECT role FROM profiles WHERE id=?',(owner['id'],)).fetchone()
            if not actor or actor['role']!='chief':
                raise HTTPException(403,'Только главный бригадир может менять роли')
            person=db.execute('SELECT id,full_name,role FROM profiles WHERE id=?',(profile_id,)).fetchone()
            if not person:
                raise HTTPException(404,'Участник не найден')
            if person['role']=='chief' and data.role!='chief':
                raise HTTPException(409,'Главный бригадир уже имеет более высокую роль')
            db.execute('UPDATE profiles SET role=? WHERE id=?',(data.role,profile_id))
        return {'id':profile_id,'full_name':person['full_name'],'role':data.role}

    @app.get('/api/foremen')
    def foremen(owner=Depends(chief),db=Depends(database)):
        return [dict(row) for row in db.execute("SELECT id,full_name,role FROM profiles WHERE role IN ('foreman','chief') ORDER BY full_name")]

    @app.put('/api/shifts/{day}/foreman')
    def foreman(day: str,data: Foreman,owner=Depends(chief),db=Depends(database)):
        crew.assign_foreman(db,day,data.profile_id)
        sync_shift(db,day)
        return {'assigned':data.profile_id}

    @app.get('/api/shifts/{day}/roster')
    def roster(day: str,who=Depends(identity),db=Depends(database)):
        person=crew.profile(db,who,{'chief','foreman'})
        crew.shift_date(day)
        shift=db.execute('SELECT foreman_id,state FROM shifts WHERE day=?',(day,)).fetchone()
        if person['role']=='foreman' and (not shift or shift['foreman_id']!=person['id']):
            raise HTTPException(403,'Состав доступен на вашей смене')
        available=True
        sync_result = sync_shift(db,day)
        if local_dw and shift and shift['state']=='open' and not sync_result:
            available=False
        try:
            assignments=vinolog.assignments(day) if not local_dw or sync_result else []
        except UpstreamError:
            assignments=[];available=False
        indexed={}
        for assignment in assignments:
            ident=str(assignment['person_id'])
            indexed.setdefault(ident,[]).append({key:assignment.get(key) for key in ('order_number','cell','clicker_id')})
        return {'available':available,'people':[{'full_name':p['full_name'],
                'assignments':indexed.get(p['vinolog_id'],[])} for p in crew.roster(db,day)]}

    @app.post('/api/shifts/{day}/booking')
    def book(day: str,who=Depends(identity),db=Depends(database)):
        status = crew.book(db,crew.profile(db,who)['id'],day)
        sync_shift(db,day)
        return {'state':status}

    @app.delete('/api/shifts/{day}/booking')
    def cancel(day: str,who=Depends(identity),db=Depends(database)):
        person=crew.profile(db,who)
        crew.shift_date(day,editable=True)
        with atomic(db):
            crew.release(db,person['id'],day)
        sync_shift(db,day)
        return {'cancelled':True}

    @app.post('/api/bookings/move')
    def move(data: Move,who=Depends(identity),db=Depends(database)):
        status = crew.book(db,crew.profile(db,who)['id'],data.destination,move_from=data.source)
        sync_shift(db,data.source)
        sync_shift(db,data.destination)
        return {'state':status}

    @app.post('/api/weather/refresh')
    def weather(owner=Depends(chief),db=Depends(database)):
        try:
            return {'updated':crew.sync_weather(db,fetch_forecast,interpret_day)}
        except (OSError,ValueError,KeyError,TypeError):
            raise HTTPException(503,'Прогноз сейчас недоступен. Сохранённые решения открываются в календаре.') from None

    @app.get('/api/reports')
    def report_dates(owner=Depends(chief),db=Depends(database)):
        return [dict(r) for r in db.execute("SELECT day AS date,max(revision) AS revision,status FROM reports "
                                           "GROUP BY day ORDER BY day DESC LIMIT 30")]

    @app.get('/api/reports/{day}')
    def report(day: str,owner=Depends(chief),db=Depends(database)):
        crew.shift_date(day)
        return reports.view(db,day)

    @app.post('/api/reports/{day}/refresh')
    def report_refresh(day: str,owner=Depends(chief),db=Depends(database)):
        require_report_time(day)
        if local_dw:
            local_dw.sync_shift(db,day)
        return reports.prepare(db,day,vinolog)

    @app.post('/api/reports/{day}/approve')
    def report_approve(day: str,data: Approval,owner=Depends(chief),db=Depends(database)):
        if not can_approve(db,owner):
            raise HTTPException(403,'Отчёт утверждает назначенный владелец')
        require_report_time(day)
        return reports.approve(db,day,data.revision)

    @app.post('/api/reports/{day}/test-personal')
    def test_personal_report(day: str,owner=Depends(chief),db=Depends(database)):
        import hashlib
        if not can_approve(db,owner):
            raise HTTPException(403,'Тест запускает назначенный владелец')
        require_report_time(day)
        report=reports.view(db,day)
        if not report:
            raise HTTPException(409,'Сначала обновите отчёт за выбранную дату')
        target=db.execute("SELECT p.id,p.vinolog_id FROM profiles p JOIN accounts a ON a.profile_id=p.id "
                          "WHERE a.platform='telegram' AND a.remote_id='822155300' AND a.private_chat=1").fetchone()
        if not target:
            raise HTTPException(409,'Тестовый аккаунт 822155300 должен запустить бота и зарегистрироваться')
        if not any(row['person_id']==target['vinolog_id'] and row['hectares'] is not None for row in report['rows']):
            raise HTTPException(409,'У тестового профиля нет выработки в этом отчёте. Проверьте дату и привязки DW')
        text,_=reports.render(day,report['revision'],'worker',report,target['vinolog_id'])
        text='Тест личной выработки\n'+text
        fingerprint=hashlib.sha256(text.encode()).hexdigest()
        key='selftest:'+day+':822155300:'+fingerprint
        with atomic(db):
            crew.enqueue(db,key,('telegram','822155300'),text,report_day=day,report_view='worker:selftest:'+fingerprint)
        row=db.execute('SELECT status FROM outbox WHERE key=?',(key,)).fetchone()
        return {'recipient':'822155300','status':row['status'],'general_report_status':report['status']}

    @app.get('/api/reports/{day}/delivery')
    def delivery(day: str,owner=Depends(chief),db=Depends(database)):
        crew.shift_date(day)
        return {r['status']:r['n'] for r in db.execute(
            'SELECT status,count(*) AS n FROM outbox WHERE report_day=? GROUP BY status',(day,))}

    @app.get('/api/subscriptions')
    def subscribers(owner=Depends(chief),db=Depends(database)):
        return [dict(r) for r in db.execute('SELECT platform,remote_id FROM accounts WHERE client=1 ORDER BY platform,remote_id')]

    @app.post('/api/subscriptions/invite')
    def subscription(owner=Depends(chief),db=Depends(database)):
        code=issue_code(db,'subscription','report')
        return {'code':code,'telegram':config.bot_link('telegram','sub_'+code),'max':config.bot_link('max','sub_'+code)}

    @app.post('/api/demo/subscription',include_in_schema=False)
    def demo_subscription(data: Code,owner=Depends(chief),db=Depends(database)):
        if not config.demo:
            raise HTTPException(404)
        with atomic(db):
            code_value(db,data.code,'subscription')
            consume(db,data.code)
            crew.connect_account(db,('demo','client'),private=True)
            db.execute("UPDATE accounts SET client=1 WHERE platform='demo' AND remote_id='client'")
        return {'subscribed':True}

    @app.delete('/api/subscriptions/{platform}/{remote_id}')
    def revoke(platform: str,remote_id: str,owner=Depends(chief),db=Depends(database)):
        with atomic(db):
            db.execute('UPDATE accounts SET client=0 WHERE platform=? AND remote_id=?',(platform,remote_id))
            db.execute("UPDATE outbox SET status='cancelled' WHERE platform=? AND remote_id=? "
                       "AND status='pending' AND report_view LIKE 'client:%'",(platform,remote_id))
        return {'revoked':True}

    @app.get('/api/demo/inbox/{recipient}',include_in_schema=False)
    def inbox(recipient: Literal['worker','foreman','chief','client'],day: str | None = None,
              owner=Depends(chief),db=Depends(database)):
        if not config.demo:
            raise HTTPException(404)
        if day is not None:
            crew.shift_date(day)
        return [dict(r) for r in db.execute("SELECT body,status,report_day FROM outbox WHERE platform='demo' "
                                            "AND remote_id=? AND secret=0 AND (? IS NULL OR report_day=?) "
                                            "ORDER BY rowid DESC LIMIT 20",(recipient,day,day))]

    @app.get('/api/demo/messages',include_in_schema=False)
    def own_demo_messages(who=Depends(identity),db=Depends(database)):
        if not (config.demo and local_dw and who[0]=='demo'):
            raise HTTPException(404)
        return [{'body':cipher.decrypt(row['body'].encode()).decode() if row['secret'] else row['body']}
                for row in db.execute("SELECT body,secret FROM outbox WHERE platform=? AND remote_id=? "
                                      "AND status='sent' AND body<>'' ORDER BY rowid DESC LIMIT 20",who)]

    def dw_access(authorization: str=Header(default='')):
        expected='Bearer '+config.pull_token
        if not config.pull_token or not hmac.compare_digest(authorization.encode(),expected.encode()):
            raise HTTPException(401,'Недействительный ключ интеграции')

    @app.get('/api/v1/participants',tags=['Digital Winery'])
    @app.get('/api/v1/shifts/{day}/participants',tags=['Digital Winery'])
    def dw_participants(day: str,last_name: str='',first_name: str='',phone: str='',
                        access=Depends(dw_access),db=Depends(database)):
        crew.shift_date(day)
        shift=db.execute('SELECT state FROM shifts WHERE day=?',(day,)).fetchone()
        rows=db.execute("SELECT p.*,l.dw_person_id FROM profiles p JOIN reservations r ON r.profile_id=p.id "
                        "LEFT JOIN dw_person_links l ON l.profile_id=p.id WHERE r.day=? AND r.state='booked' "
                        'ORDER BY p.full_name,p.id',(day,)).fetchall() if shift and shift['state']=='open' else []
        people=[]
        for row in rows:
            parts=row['full_name'].split()
            person={'day':day,'profile_id':row['id'],'dw_person_id':row['dw_person_id'],
                    'full_name':' '.join(parts[:2]),'last_name':parts[0] if parts else '',
                    'first_name':parts[1] if len(parts)>1 else '',
                    'phone':row['phone'],'role':row['role']}
            if any(value and person[key].casefold()!=value.strip().casefold()
                   for key,value in [('last_name',last_name),('first_name',first_name)]):
                continue
            if phone and crew.normalize_phone(phone)!=crew.normalize_phone(person['phone']):
                continue
            person['dw_links']=[dict(link) for link in db.execute('SELECT tenant_id,dw_person_id FROM dw_tenant_person_links WHERE profile_id=?',(row['id'],))]
            people.append(person)
        return {'day':day,'state':shift['state'] if shift else 'pending','people':people}

    @app.get('/api/v1/dw/production',tags=['Digital Winery'])
    def dw_daily_production(day: str,access=Depends(dw_access)):
        crew.shift_date(day)
        return real_dw.report_daily(day)

    @app.get('/api/dw/people',tags=['Digital Winery'])
    def dw_people(day: str,owner=Depends(chief),db=Depends(database)):
        crew.shift_date(day)
        linked={(r['tenant_id'],r['dw_person_id']):dict(r) for r in db.execute(
            'SELECT l.tenant_id,l.dw_person_id,p.id,p.full_name FROM dw_tenant_person_links l JOIN profiles p ON p.id=l.profile_id')}
        people=real_dw.people(day)
        for person in people:
            binding=linked.get((person.get('tenant_id',config.dw_tenant_id),person['dw_person_id']))
            person['linked_profile']=binding
        return {'day':day,'people':people}

    @app.put('/api/dw/profile-links/{profile_id}',tags=['Digital Winery'])
    def dw_profile_link(profile_id: int,data: DWPersonLink,owner=Depends(chief),db=Depends(database)):
        selected=None
        if data.day:
            crew.shift_date(data.day)
            selected=next((p for p in real_dw.people(data.day)
                if p.get('tenant_id',config.dw_tenant_id)==data.tenant_id and p['dw_person_id']==data.dw_person_id),None)
            if not selected:raise HTTPException(409,'Сотрудник отсутствует в табеле выбранной винодельни за эту дату')
        if ',' in config.dw_tenant_id:
            if data.tenant_id not in config.dw_tenant_id.split(','):
                raise HTTPException(400,'Укажите tenant_id одной из подключённых виноделен')
            with atomic(db):
                if not db.execute('SELECT 1 FROM profiles WHERE id=?',(profile_id,)).fetchone():
                    raise HTTPException(404,'Профиль не найден')
                existing=db.execute('SELECT profile_id FROM dw_tenant_person_links WHERE tenant_id=? AND dw_person_id=?',
                                    (data.tenant_id,data.dw_person_id)).fetchone()
                if existing and existing['profile_id']!=profile_id:
                    raise HTTPException(409,'Работник этой винодельни уже связан с другим профилем')
                db.execute('INSERT INTO dw_tenant_person_links VALUES(?,?,?) ON CONFLICT(profile_id,tenant_id) DO UPDATE SET dw_person_id=excluded.dw_person_id',
                           (profile_id,data.tenant_id,data.dw_person_id))
                save_setting(db,f'dw-link-name:{profile_id}:{data.tenant_id}',selected['full_name'] if selected else '')
            return {'profile_id':profile_id,'tenant_id':data.tenant_id,'dw_person_id':data.dw_person_id}
        with atomic(db):
            if not db.execute('SELECT 1 FROM profiles WHERE id=?',(profile_id,)).fetchone():
                raise HTTPException(404,'Профиль не найден')
            existing=db.execute('SELECT profile_id FROM dw_person_links WHERE dw_person_id=?',(data.dw_person_id,)).fetchone()
            if existing and existing['profile_id']!=profile_id:
                raise HTTPException(409,'Этот ID DW уже связан с другим профилем')
            db.execute('INSERT INTO dw_person_links VALUES(?,?) ON CONFLICT(profile_id) DO UPDATE SET dw_person_id=excluded.dw_person_id',
                       (profile_id,data.dw_person_id))
        return {'profile_id':profile_id,'dw_person_id':data.dw_person_id}

    @app.get('/api/v1/shifts/{day}/roster',tags=['Винолог'])
    def vinolog_roster(day: str,authorization: str=Header(default=''),db=Depends(database)):
        expected = 'Bearer '+config.pull_token
        if not config.pull_token or not hmac.compare_digest(authorization.encode(),expected.encode()):
            raise HTTPException(401,'Недействительный ключ интеграции')
        crew.shift_date(day)
        shift=db.execute('SELECT state,foreman_id FROM shifts WHERE day=?',(day,)).fetchone()
        open_shift=bool(shift and shift['state']=='open')
        foreman=None
        if open_shift and shift['foreman_id']:
            p=db.execute('SELECT vinolog_id,full_name FROM profiles WHERE id=?',(shift['foreman_id'],)).fetchone()
            foreman=dict(p)
        return {'date':day,'state':shift['state'] if shift else 'pending','foreman':foreman,
                'people':[{'vinolog_id':r['vinolog_id'],'full_name':r['full_name'],'phone':r['phone']}
                          for r in crew.roster(db,day)] if open_shift else []}
    return app
