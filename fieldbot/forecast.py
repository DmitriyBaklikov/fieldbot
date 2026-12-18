"""Open-Meteo non-commercial forecast. All API hours are local Moscow time."""
import json
from datetime import datetime,timedelta
from urllib.request import Request,urlopen
from .store import now
from .weather import Hour,evaluate

def fetch_forecast():
    url='https://api.open-meteo.com/v1/forecast?latitude=44.891460&longitude=33.669497&hourly=temperature_2m,wind_speed_10m,wind_gusts_10m,rain,showers,precipitation,weather_code&wind_speed_unit=ms&timezone=Europe%2FMoscow&forecast_days=16'
    with urlopen(Request(url,headers={'User-Agent':'WinologFieldBot/0.1'}),timeout=30) as r:data=json.load(r)
    return data

def interpret_day(hourly,lookup,day):
    hours=[]
    for h in range(6,18):
        i=lookup[f'{day}T{h:02d}:00'];j=lookup[f'{day}T{h+1:02d}:00']
        # Open-Meteo precipitation is the preceding hour; normalize rain to hour start.
        rain=hourly['rain'][j]+hourly['showers'][j]
        # Snow water equivalent is the remainder of total precipitation, NOT snow depth in cm.
        snow=hourly['precipitation'][i]-hourly['rain'][i]-hourly['showers'][i]
        hours.append(Hour(h,hourly['temperature_2m'][i],hourly['wind_speed_10m'][i],hourly['wind_gusts_10m'][i],rain,max(0,snow),hourly['weather_code'][i] in (95,96,99)))
    decision=evaluate(hours)
    work=[x for x in hours if 9<=x.hour<=17]
    payload={'temperature':sum(x.temperature for x in work)/9,'wind':sum(x.wind for x in work)/9,'gust':max(x.gust for x in work),'snow':sum(x.snow_water for x in work)/9,'rain_morning':sum(x.rain for x in hours if x.hour<12),'rain_day':sum(x.rain for x in hours if x.hour>=12),'reasons':decision.reasons,'warnings':decision.warnings}
    return decision,payload

class Forecast:
    def __init__(self,service):
        self.v=service;self.s=service.s
        self.s.db.execute('CREATE TABLE IF NOT EXISTS forecasts(date TEXT PRIMARY KEY,at TEXT,working INTEGER,late INTEGER,payload TEXT)')
    def update(self,target_dates=None,force=False):
        cached=self.s.getmeta('forecast_response')
        if not force and cached and now().timestamp()-float(self.s.getmeta('forecast_fetched','0'))<1800:
            data=json.loads(cached)
        else:
            data=fetch_forecast()
            self.s.setmeta('forecast_response',json.dumps(data));self.s.setmeta('forecast_fetched',now().timestamp())
        hourly=data['hourly'];lookup={t:i for i,t in enumerate(hourly['time'])}
        today=now().date();end=today-timedelta(days=today.weekday())+timedelta(days=13)
        result=[];prepared=[]
        for offset in range((end-today).days+1):
            d=today+timedelta(days=offset);day=d.isoformat()
            if target_dates is not None and day not in target_dates:continue
            old=self.s.db.execute('SELECT * FROM days WHERE date=?',(day,)).fetchone()
            if d.weekday()==6 and not (old and old['working']):continue
            decision,payload=interpret_day(hourly,lookup,day)
            prepared.append((day,decision,payload));result.append(day)
        for day,decision,payload in prepared:
            self.s.db.execute('INSERT INTO forecasts VALUES(?,?,?,?,?) ON CONFLICT(date) DO UPDATE SET at=excluded.at,working=excluded.working,late=excluded.late,payload=excluded.payload',(day,now().isoformat(),int(decision.working),int(decision.late),json.dumps(payload,ensure_ascii=False)))
            self.v.weather(day,decision)
        return result
    def describe(self,day):
        r=self.s.db.execute('SELECT * FROM forecasts WHERE date=?',(day,)).fetchone()
        if not r:return 'Прогноз ещё не получен.'
        p=json.loads(r['payload'])
        text=f"Погода · {day}\nСредняя температура 09–17: {p['temperature']:.1f} °C\nСредний ветер: {p['wind']:.1f} м/с\nМаксимальный порыв: {p['gust']:.1f} м/с\nДождь 06–12: {p['rain_morning']:.2f} мм\nДождь 12–18: {p['rain_day']:.2f} мм\nСредний снег: {p['snow']:.2f} мм/ч водного эквивалента\n\n"
        text+=('; '.join(p['reasons']) if not r['working'] else ('Работа возможна, время позднего выезда сообщат отдельно' if r['late'] else 'Работа по графику'))
        if p['warnings']:text+='\n'+'; '.join(p['warnings'])
        state=self.s.db.execute('SELECT working,manual FROM days WHERE date=?',(day,)).fetchone()
        if state and state['manual']:
            text+='\n\nВ календаре действует ручное решение владельца: '+('рабочий день' if state['working'] else 'нерабочий день')+'. Чтобы применять погоду, нажмите «Вернуть автоматическое управление» в карточке дня.'
        return text+'\n\nИсточник: Open-Meteo, CC BY 4.0. Обновлено '+r['at'][11:16]+' МСК. Решение рассчитано ботом.'
