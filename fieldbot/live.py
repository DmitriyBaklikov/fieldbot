"""Live test-stand reading and explicit owner-approved web-form writes.
Web forms are a fallback until documented business API mutations exist.
"""
import json,os,http.cookiejar,urllib.request,urllib.parse
from .labels import order_number
from pathlib import Path
from html.parser import HTMLParser
from .integrations import Vinolog,IntegrationUnavailable
from .store import now
from .service import RuleError

class Forms(HTMLParser):
    def __init__(self):super().__init__(convert_charrefs=True);self.forms=[];self.form=None;self.field=None
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag=='form':self.form={'action':a.get('action',''),'fields':{}};self.forms.append(self.form)
        if not self.form:return
        if tag=='input' and a.get('name') and a.get('type') not in ('submit','checkbox','radio','file'):
            self.form['fields'][a['name']]=a.get('value','')
        if tag=='textarea' and a.get('name'):self.field=a['name'];self.form['fields'][self.field]=''
    def handle_data(self,data):
        if self.form and self.field:self.form['fields'][self.field]+=data
    def handle_endtag(self,tag):
        if tag=='textarea':self.field=None
        if tag=='form':self.form=None

class Live:
    def __init__(self,app):
        self.a=app;self.s=app.s;self.v=app.v
        root=Path(__file__).resolve().parent.parent
        token=root/'.secrets/vinolog.token';self.cookies=root/'.secrets/vinolog.cookies'
        self.api=Vinolog('https://vineyard-dev.digitalwinery.ru',token.read_text().strip(),'6') if token.exists() else None
        self.s.db.executescript('''
        CREATE TABLE IF NOT EXISTS external_orders(id TEXT PRIMARY KEY,number TEXT,status TEXT,worker TEXT,cell TEXT,payload TEXT);
        CREATE TABLE IF NOT EXISTS external_workers(id TEXT PRIMARY KEY,name TEXT,email TEXT);
        CREATE TABLE IF NOT EXISTS clickers(serial TEXT PRIMARY KEY,worker TEXT UNIQUE);
        CREATE TABLE IF NOT EXISTS order_comments(key TEXT PRIMARY KEY,order_id TEXT,body TEXT,state TEXT DEFAULT 'pending');
        ''')
    def pages(self,path):
        if not self.api:raise IntegrationUnavailable('Доступ Винолога ещё не настроен')
        rows=[]
        for page in range(1,21):
            d=self.api.get(f'/vineyard/api/tenants/6/{path}?per_page=100&page={page}')
            rows.extend(d.get('data',[]))
            if page>=d.get('meta',{}).get('total_pages',1):return rows
        raise IntegrationUnavailable('Превышен предел страниц; данные не сохранены частично')
    def sync_workers(self,force=False):
        if not force and now().timestamp()-float(self.s.getmeta('workers_fetched','0'))<30:return
        workers=self.pages('agrooperations/workers')
        with self.s.transaction() as db:
            db.execute('DELETE FROM external_workers')
            for row in workers:
                a=row['attributes'];name=' '.join(x for x in (a.get('first_name'),a.get('last_name')) if x)
                db.execute('INSERT INTO external_workers VALUES(?,?,?)',(row['id'],name,a.get('email','')))
            self.s.setmeta('workers_fetched',now().timestamp())
    def sync(self):
        orders=self.pages('work_orders');workers=self.pages('agrooperations/workers');licenses=self.pages('clicker_licenses')
        with self.s.transaction() as db:
            db.execute('DELETE FROM external_orders');db.execute('DELETE FROM external_workers')
            for r in orders:
                a=r['attributes'];rels=r.get('relationships',{})
                if not a.get('is_inventory'):continue
                worker=(rels.get('worker',{}).get('data') or {}).get('id')
                cell=(rels.get('cell',{}).get('data') or {}).get('id')
                db.execute('INSERT INTO external_orders VALUES(?,?,?,?,?,?)',(r['id'],a['number'],a['status'],worker,cell,json.dumps(r,ensure_ascii=False)))
            for r in workers:
                a=r['attributes'];name=' '.join(x for x in [a.get('first_name'),a.get('last_name')] if x)
                db.execute('INSERT INTO external_workers VALUES(?,?,?)',(r['id'],name,a.get('email','')))
            for r in licenses:
                a=r['attributes'];serial=a.get('clicker_serial_number')
                if serial and a['starts_at']<=now().date().isoformat()<=a['expires_at']:
                    db.execute('INSERT OR IGNORE INTO clickers(serial) VALUES(?)',(serial,))
            self.s.setmeta('vinolog_synced',now().isoformat())
            self.s.setmeta('workers_fetched',now().timestamp())
        return len(orders)
    def form(self,path,action):
        if not self.cookies.exists():raise IntegrationUnavailable('Сессия Винолога не настроена')
        jar=http.cookiejar.LWPCookieJar(str(self.cookies));jar.load(ignore_discard=True,ignore_expires=True)
        opener=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        with opener.open(self.api.base+path,timeout=25) as r:
            if '/users/sign_in' in r.url or '/select_winery' in r.url:raise IntegrationUnavailable('Веб-сессия истекла: требуется повторный вход')
            parser=Forms();parser.feed(r.read().decode())
        form=next((f for f in parser.forms if f['action']==action),None)
        if not form:raise IntegrationUnavailable('Форма Винолога изменилась: запись остановлена')
        if not form['fields'].get('authenticity_token'):raise IntegrationUnavailable('Нет CSRF формы')
        return opener,form['fields']
    def submit(self,opener,action,fields):
        req=urllib.request.Request(self.api.base+action,data=urllib.parse.urlencode(fields).encode(),headers={'Content-Type':'application/x-www-form-urlencoded'})
        with opener.open(req,timeout=25) as r:
            body=r.read()
            if '/users/sign_in' in r.url or '/select_winery' in r.url:raise IntegrationUnavailable('Веб-сессия истекла')
        return body
    def assign(self,day,assignment,key):
        if not self.api:raise IntegrationUnavailable('API не подключён')
        mapping=self.s.db.execute('SELECT worker FROM clickers WHERE serial=?',(assignment.clicker,)).fetchone()
        if not mapping or not mapping[0]:raise IntegrationUnavailable('Кликер не связан с учётной записью Винолога')
        current=self.api.work_order(assignment.order)['data']
        a=current['attributes']
        if not a.get('is_inventory') or a['status'] in ('done','cancelled','completed','approved','rejected'):
            raise IntegrationUnavailable('Наряд уже недоступен для назначения')
        assigned=(current['relationships'].get('worker',{}).get('data') or {}).get('id')
        previous_date=a.get('execution_date')
        origin_key=f'origin:{day}:{assignment.clicker}:{assignment.order}'
        if not self.s.getmeta(origin_key):
            self.s.setmeta(origin_key,json.dumps({'worker':assigned,'date':previous_date}))
        if assigned==mapping[0] and previous_date==day:return assignment.order
        self.change_general(assignment.order,mapping[0],day)
        result=self.api.work_order(assignment.order)['data']
        actual=(result['relationships'].get('worker',{}).get('data') or {}).get('id')
        if actual!=mapping[0] or result['attributes'].get('execution_date')!=day:raise RuntimeError('Назначение или дата не подтверждены чтением API')
        return assignment.order
    def change_general(self,order,worker,day):
        current=self.api.work_order(order)['data']
        agro=current['relationships']['agrooperation']['data']['id']
        action=f'/vineyard/agrooperations/{agro}/work_orders/general_information/{order}'
        op,fields=self.form(action+'/edit',action)
        if 'general_information[executor_attributes][worker_id]' not in fields:raise IntegrationUnavailable('В форме отсутствует поле исполнителя')
        fields['general_information[executor_attributes][worker_id]']=worker or ''
        fields['general_information[execution_date]']=day or ''
        self.submit(op,action,fields)
    def release_pending(self):
        for r in self.s.db.execute("SELECT * FROM resources WHERE state='pending_release'").fetchall():
            origin=self.s.getmeta(f'origin:{r["date"]}:{r["clicker"]}:{r["work_order"]}')
            operations=self.s.db.execute('SELECT state,payload FROM external_writes WHERE date=?',(r['date'],)).fetchall()
            relevant=[x for x in operations if json.loads(x['payload']).get('clicker')==r['clicker']]
            if any(x['state']=='uncertain' for x in relevant):continue
            try:
                if origin:
                    before=json.loads(origin);actual=self.api.work_order(r['work_order'])['data']
                    worker=(actual['relationships'].get('worker',{}).get('data') or {}).get('id')
                    current_date=actual['attributes'].get('execution_date')
                    mapped=self.s.db.execute('SELECT worker FROM clickers WHERE serial=?',(r['clicker'],)).fetchone()
                    if (worker,current_date)!=(before['worker'],before['date']):
                        if not mapped or worker!=mapped[0] or current_date!=r['date']:raise IntegrationUnavailable('Наряд изменён извне; отмена требует сверки')
                        self.change_general(r['work_order'],before['worker'],before['date'])
                        actual=self.api.work_order(r['work_order'])['data']
                        worker=(actual['relationships'].get('worker',{}).get('data') or {}).get('id')
                        if worker!=before['worker'] or actual['attributes'].get('execution_date')!=before['date']:raise IntegrationUnavailable('Снятие назначения не подтверждено')
                elif any(x['state']=='done' for x in relevant):
                    raise IntegrationUnavailable('Не сохранено исходное назначение: требуется сверка')
            except Exception:
                self.s.send(f'release-error:{r["date"]}:{r["clicker"]}',self.v.owner,'Не удалось снять назначение наряда '+order_number(self.s,r['work_order'])+'. Ресурс не освобождён, требуется проверка Винолога.');continue
            self.s.db.execute("UPDATE resources SET state='free',user_id=NULL WHERE date=? AND clicker=?",(r['date'],r['clicker']))
            self.s.audit(None,'release',{'date':r['date'],'order':r['work_order']})
    def enqueue_late(self):
        import secrets
        for r in self.s.db.execute("SELECT r.* FROM resources r JOIN bookings b ON b.date=r.date AND b.user_id=r.user_id WHERE r.state='pending_assignment' AND b.status='confirmed'").fetchall():
            active=self.s.db.execute("SELECT payload FROM external_writes WHERE date=? AND state IN ('pending','uncertain')",(r['date'],)).fetchall()
            if any(json.loads(x[0]).get('clicker')==r['clicker'] for x in active):continue
            self.s.db.execute('INSERT INTO external_writes(key,date,kind,payload) VALUES(?,?,?,?)',('late:'+secrets.token_hex(12),r['date'],'assign',json.dumps({'user':r['user_id'],'clicker':r['clicker'],'order':r['work_order']})))
    def post_comment(self,order,body,key):
        current=self.api.work_order(order)['data'];old=current['attributes'].get('static_comment') or ''
        marker='[bot:'+key+']'
        if marker in old:return order
        value=(old.rstrip()+'\n\n'+body+' '+marker).strip()
        if len(value)>720:raise IntegrationUnavailable('Поле комментария Винолога ограничено 720 символами. Старый текст сохранён; требуется решение владельца.')
        agro=current['relationships']['agrooperation']['data']['id']
        action=f'/vineyard/agrooperations/{agro}/work_orders/general_information/{order}'
        op,fields=self.form(action+'/edit',action)
        # Preserve every existing form field; append instead of replacing existing notes.
        fields['general_information[comment]']=value
        self.submit(op,action,fields)
        after=self.api.work_order(order)['data']['attributes'].get('static_comment') or ''
        if marker not in after:raise RuntimeError('Комментарий не подтверждён чтением API')
        return order

    def automatic_draft(self,day):
        from .planning import propose,Order
        from .geometry import share_edge
        from concurrent.futures import ThreadPoolExecutor
        self.s.db.execute('CREATE TABLE IF NOT EXISTS cell_geometry(cell TEXT PRIMARY KEY,payload TEXT,at TEXT)')
        users=[r[0] for r in self.s.db.execute("SELECT user_id FROM bookings WHERE date=? AND status='confirmed' ORDER BY created,user_id",(day,))]
        if not users:raise RuleError('Нет подтверждённых участников')
        clickers=self.s.db.execute('SELECT serial,worker FROM clickers WHERE worker IS NOT NULL ORDER BY serial').fetchall()
        if len(users)>len(clickers):raise RuleError('Недостаточно кликеров с настроенной учётной записью')
        available=self.s.db.execute("SELECT * FROM external_orders WHERE status IN ('assigned_to_performer','in_progress','taken_to_work','on_pause','open') ORDER BY (status='in_progress') DESC,CAST(id AS INTEGER)").fetchall()
        previous={}
        last=self.s.db.execute("SELECT max(date) FROM resources WHERE date<? AND state='assigned'",(day,)).fetchone()[0]
        if last:
            previous={r['clicker']:r['user_id'] for r in self.s.db.execute("SELECT clicker,user_id FROM resources WHERE date=? AND state='assigned'",(last,))}
        open_orders={};used=set()
        for c in clickers:
            own=next((o for o in available if o['worker']==c['worker'] and o['id'] not in used),None)
            if own:open_orders[c['serial']]=Order(own['id'],own['cell']);used.add(own['id'])
        if len(open_orders)>=len(users):
            assignments=propose(users,[c['serial'] for c in clickers],previous,open_orders,[],{})
            self.s.setmeta('project:'+day,json.dumps({str(a.user):{'clicker':a.clicker,'order':a.order} for a in assignments}))
            return assignments
        cells={o['cell']:o['id'] for o in available if o['cell']}
        def load(item):
            cell,order=item
            row=self.s.db.execute('SELECT payload FROM cell_geometry WHERE cell=?',(cell,)).fetchone()
            return cell,json.loads(row[0]) if row else None
        # SQLite stays in the main thread; network requests alone run concurrently.
        geometries={};missing=[]
        for cell,order in cells.items():
            row=self.s.db.execute('SELECT payload FROM cell_geometry WHERE cell=?',(cell,)).fetchone()
            if row:geometries[cell]=json.loads(row[0])
            else:missing.append((cell,order))
        def fetch(item):
            cell,order=item
            try:
                value=self.api.get(f'/vineyard/api/tenants/6/work_orders/{order}/inventory_work_order_map')
                class Map(HTMLParser):
                    def __init__(self):super().__init__(convert_charrefs=True);self.geometry=None
                    def handle_starttag(self,tag,attrs):
                        attrs=dict(attrs)
                        if attrs.get('data-cell'):
                            self.geometry=json.loads(attrs['data-cell']).get('geometry')
                parser=Map();parser.feed(value.get('html',''));return cell,parser.geometry
            except Exception:return cell,None
        if len(missing)>60:raise RuleError('Слишком много клеток для одного запроса: требуется предварительная загрузка карты')
        with ThreadPoolExecutor(max_workers=4) as pool:
            for cell,geom in pool.map(fetch,missing):
                if geom:
                    geometries[cell]=geom
                    self.s.db.execute('INSERT OR REPLACE INTO cell_geometry VALUES(?,?,?)',(cell,json.dumps(geom),now().isoformat()))
        neighbors={c:[] for c in geometries}
        ids=list(geometries)
        for i,c in enumerate(ids):
            for other in ids[i+1:]:
                if share_edge(geometries[c],geometries[other]):neighbors[c].append(other);neighbors[other].append(c)
        assignments=propose(users,[c['serial'] for c in clickers],previous,open_orders,[Order(o['id'],o['cell']) for o in available if o['id'] not in used],neighbors)
        self.s.setmeta('project:'+day,json.dumps({str(a.user):{'clicker':a.clicker,'order':a.order} for a in assignments}))
        return assignments
