"""Read the user-provided public XLSX export. No writes or formula evaluation."""
import io,zipfile,xml.etree.ElementTree as ET,json
from decimal import Decimal
from datetime import datetime,timedelta
from urllib.request import urlopen
from .store import now
NS={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
URL='https://docs.google.com/spreadsheets/d/1y84K-hdDab_pn49SPUJmBkQ3VaSMznqGgplDIp8XHzU/export?format=xlsx'

def normalize(name):return ' '.join(name.casefold().replace('ё','е').split())
def read_records(blob):
    z=zipfile.ZipFile(io.BytesIO(blob))
    if sum(f.file_size for f in z.infolist())>30_000_000:raise ValueError('Таблица слишком велика')
    strings=[]
    if 'xl/sharedStrings.xml' in z.namelist():
        strings=[''.join(x.itertext()) for x in ET.fromstring(z.read('xl/sharedStrings.xml')).findall('s:si',NS)]
    candidates=[]
    for path in z.namelist():
        if not path.startswith('xl/worksheets/sheet') or not path.endswith('.xml'):continue
        rows=[]
        for row in ET.fromstring(z.read(path)).findall('s:sheetData/s:row',NS):
            values={}
            for c in row.findall('s:c',NS):
                col=''.join(x for x in c.get('r','') if x.isalpha());v=c.find('s:v',NS)
                text=v.text if v is not None and v.text is not None else ''
                if c.get('t')=='s':text=strings[int(text)] if text else ''
                elif c.get('t')=='inlineStr':text=''.join(c.find('s:is',NS).itertext())
                values[col]=text
            rows.append(values)
        header=None
        for i,row in enumerate(rows):
            cols={normalize(v):k for k,v in row.items()}
            if 'id кликера' in cols and 'дата' in cols and 'имя фамилия' in cols:
                header=(i,cols);break
        if not header:continue
        i,cols=header
        for row in rows[i+1:]:
            name=row.get(cols['имя фамилия'],'').strip();day=row.get(cols['дата'],'')
            if not name or not day:continue
            try:
                if day.replace('.','',1).isdigit():day=(datetime(1899,12,30)+timedelta(days=float(day))).date().isoformat()
                else:
                    try:day=datetime.fromisoformat(day).date().isoformat()
                    except ValueError:day=datetime.strptime(day,'%d.%m.%Y').date().isoformat()
            except (ValueError,OverflowError):continue
            pay_col=next((v for k,v in cols.items() if k.startswith('зп')),None)
            pay=row.get(pay_col,'') if pay_col else ''
            candidates.append({'name':name,'date':day,'clicker':row.get(cols['id кликера'],''),'payment':pay or None})
    if not candidates:raise ValueError('Не найден лист ежедневного ввода')
    return candidates

class Payments:
    def __init__(self,store):self.s=store
    def refresh(self):
        if now().timestamp()-float(self.s.getmeta('payments_at','0'))<600 and self.s.getmeta('payments_data'):return
        with urlopen(URL,timeout=30) as r:blob=r.read(8_000_001)
        if len(blob)>8_000_000:raise ValueError('Превышен размер таблицы')
        records=read_records(blob);self.s.setmeta('payments_data',json.dumps(records,ensure_ascii=False));self.s.setmeta('payments_at',now().timestamp())
    def lookup(self,name,day):
        rows=[r for r in json.loads(self.s.getmeta('payments_data','[]')) if normalize(r['name'])==normalize(name) and r['date']==day]
        if len(rows)>1:raise ValueError('Повтор ФИО и даты в таблице: требуется проверка')
        if not rows or rows[0]['payment'] is None:return None
        value=Decimal(rows[0]['payment'].replace(',','.').replace(' ',''))
        if not value.is_finite():raise ValueError('Некорректная оплата')
        return value
