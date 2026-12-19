"""Read-only Digital Winery statistics; never infer identity from abbreviated names."""
import json
from datetime import date
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

from .db import open_db
from .vinolog import UpstreamError


def hectares(value):
    try:
        n=Decimal(str(value))
        if not n.is_finite() or n<0 or n>1000000000:
            raise ValueError
        return str(n.normalize())
    except (InvalidOperation,ValueError,TypeError):
        raise UpstreamError('DW вернул некорректную площадь') from None


class DigitalWinery:
    def __init__(self, base, token, tenant, db_path, fallback=None):
        self.base,self.token,self.tenant,self.db_path=base.rstrip('/'),token,tenant,db_path
        self.fallback=fallback

    def __getattr__(self,name):
        if self.fallback is None:
            raise AttributeError(name)
        return getattr(self.fallback,name)

    def get(self, resource, **params):
        parts=urlsplit(self.base)
        if parts.scheme!='https' or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment or not self.token or not self.tenant.isdigit():
            raise UpstreamError('Для реальных данных DW нужны HTTPS-адрес API, Bearer-токен и tenant_id винодельни')
        url=f'{self.base}/vineyard/api/tenants/{self.tenant}/inventory_statistics/{resource}?'+urlencode(params)
        try:
            request=Request(url,headers={'Authorization':'Bearer '+self.token,'Accept':'application/json'})
            with urlopen(request,timeout=20) as response:
                raw=response.read(5_000_001)
                if len(raw)>5_000_000:
                    raise ValueError
                data=json.loads(raw)
            attributes=data['data']['attributes']
            if not isinstance(attributes,dict):
                raise ValueError
            return attributes
        except HTTPError as error:
            if error.code in (401,403):
                raise UpstreamError('DW отклонил API-токен или доступ к винодельне') from None
            raise UpstreamError('Ошибка ответа DW: HTTP '+str(error.code)) from None
        except (URLError,TimeoutError,ValueError,KeyError,TypeError):
            raise UpstreamError('DW не вернул корректный ответ. Повторите позже') from None

    def daily(self, day):
        date.fromisoformat(day)
        data=self.get('day',date=day,date_from=day,date_to=day)
        if data.get('date')!=day or not isinstance(data.get('totals'),dict) or not isinstance(data.get('workers'),list):
            raise UpstreamError('DW вернул данные для другой даты или неполный дневной отчёт')
        totals={key:hectares(data['totals'].get(key)) for key in ('passed_hectares','accepted_hectares','pending_hectares')}
        return {'date':day,'source':'digital_winery','tenant_id':self.tenant,'totals':totals,
                'workers':data['workers'],'calendar':data.get('calendar',{})}

    def people(self, day):
        date.fromisoformat(day)
        data=self.get('timesheet',date_from=day,date_to=day)
        if data.get('period')!={'date_from':day,'date_to':day} or not isinstance(data.get('people'),list):
            raise UpstreamError('DW вернул табель за другой период или без работников')
        result=[]
        seen=set()
        for person in data['people']:
            if not isinstance(person,dict):
                raise UpstreamError('Некорректный работник в табеле DW')
            ident=str(person.get('id',''))
            name=person.get('full_name')
            entries=person.get('entries')
            if not ident.isdigit() or ident in seen or not isinstance(name,str) or not name.strip() or not isinstance(entries,list):
                raise UpstreamError('В табеле DW отсутствует однозначный ID, имя или выработка')
            seen.add(ident)
            rows=[row for row in entries if isinstance(row,dict) and row.get('date')==day]
            if len(rows)>1:
                raise UpstreamError('DW вернул повтор дневной строки табеля')
            if not rows:
                continue
            if rows[0].get('absent') is True and rows[0].get('hectares') is None:
                continue
            result.append({'dw_person_id':ident,'full_name':name.strip(),'hectares':hectares(rows[0].get('hectares'))})
        return result

    def timesheet(self,day):
        people=self.people(day)
        with open_db(self.db_path) as db:
            bindings={r['dw_person_id']:r['vinolog_id'] for r in db.execute(
                'SELECT l.dw_person_id,p.vinolog_id FROM dw_person_links l JOIN profiles p ON p.id=l.profile_id')}
        return {'complete':False,'rows':[
            {'person_id':bindings.get(p['dw_person_id'],'dw:'+p['dw_person_id']),
             'full_name':p['full_name'],'hectares':p['hectares'],'amount':None}
            for p in people]}

    def report_daily(self, day):
        people = self.people(day)
        total = sum((Decimal(p['hectares']) for p in people), Decimal())
        return {'date': day, 'source': 'digital_winery_timesheet',
                'tenant_id': self.tenant,
                'tenant_name': TENANT_NAMES.get(self.tenant, self.tenant),
                'people': people, 'totals': {'passed_hectares': str(total)}}


TENANT_NAMES = {'56':'Наш Крым','57':'Жемчужина'}


class DigitalWineryGroup:
    def __init__(self, base, token, tenants, db_path, fallback=None):
        ids=[t.strip() for t in tenants.split(',') if t.strip()]
        if not ids or len(ids)!=len(set(ids)) or any(not t.isdigit() for t in ids):
            raise UpstreamError('Укажите уникальные tenant_id через запятую')
        self.clients=[DigitalWinery(base,token,t,db_path) for t in ids]
        self.db_path,self.fallback=db_path,fallback

    def __getattr__(self,name):
        if self.fallback is None:
            raise AttributeError(name)
        return getattr(self.fallback,name)

    def people(self,day):
        return [dict(person,tenant_id=client.tenant,tenant_name=TENANT_NAMES.get(client.tenant,client.tenant))
                for client in self.clients for person in client.people(day)]

    def daily(self,day):
        wineries=[]
        for client in self.clients:
            data=client.daily(day)
            data['tenant_name']=TENANT_NAMES.get(client.tenant,client.tenant)
            data['people']=client.people(day)
            data['personal_precision']='DW timesheet; individual hectares rounded by DW'
            wineries.append(data)
        totals={key:str(sum((Decimal(w['totals'][key]) for w in wineries),Decimal()))
                for key in ('passed_hectares','accepted_hectares','pending_hectares')}
        return {'date':day,'source':'digital_winery','wineries':wineries,'totals':totals}

    def report_daily(self, day):
        wineries = [client.report_daily(day) for client in self.clients]
        total = sum((Decimal(w['totals']['passed_hectares']) for w in wineries), Decimal())
        return {'date': day, 'source': 'digital_winery_timesheet',
                'wineries': wineries, 'totals': {'passed_hectares': str(total)}}

    def timesheet(self,day):
        data=self.report_daily(day)
        with open_db(self.db_path) as db:
            bindings={(r['tenant_id'],r['dw_person_id']):dict(r) for r in db.execute(
                'SELECT l.tenant_id,l.dw_person_id,p.vinolog_id,p.full_name '
                'FROM dw_tenant_person_links l JOIN profiles p ON p.id=l.profile_id')}
        rows=[]
        for winery in data['wineries']:
            for person in winery['people']:
                binding=bindings.get((winery['tenant_id'],person['dw_person_id']))
                rows.append({'person_id':binding['vinolog_id'] if binding else 'dw:'+winery['tenant_id']+':'+person['dw_person_id'],
                             'full_name':binding['full_name'] if binding else person['full_name'],
                             'hectares':person['hectares'],'amount':None,
                             'tenant_id':winery['tenant_id'],'tenant_name':winery['tenant_name'],
                             'dw_person_id':person['dw_person_id']})
        return {'complete':False,'rows':rows,'source':'digital_winery',
                'tenant_totals':[{'tenant_id':w['tenant_id'],'tenant_name':w['tenant_name'],**w['totals']} for w in data['wineries']],
                'personal_precision':'rounded_by_dw'}


def create_digital_winery(base,token,tenant,db_path,fallback=None):
    cls=DigitalWineryGroup if ',' in tenant else DigitalWinery
    return cls(base,token,tenant,db_path,fallback)
