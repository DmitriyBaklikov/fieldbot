"""Read-only API adapter. Mutations deliberately require verified endpoint mappings."""
import json
from urllib.request import Request,urlopen
from urllib.parse import quote,urlsplit

class IntegrationUnavailable(RuntimeError): pass

class Vinolog:
    def __init__(self,base_url,token,tenant):
        url=urlsplit(base_url)
        if url.scheme!='https' or not url.netloc or url.username or url.query:raise ValueError('Нужен HTTPS адрес Винолога')
        if not token or not tenant:raise IntegrationUnavailable('Требуются JWT и организация')
        self.base=base_url.rstrip('/');self.token=token;self.tenant=quote(str(tenant),safe='')
    def get(self,path):
        if not path.startswith('/vineyard/api/tenants/'+self.tenant+'/'):raise ValueError('Запрос вне организации')
        req=Request(self.base+path,headers={'Authorization':'Bearer '+self.token,'Accept':'application/json'})
        with urlopen(req,timeout=25) as r:return json.load(r)
    def work_order(self,order_id):
        return self.get(f'/vineyard/api/tenants/{self.tenant}/work_orders/{quote(str(order_id),safe="")}')
    def assign(self,*args):raise IntegrationUnavailable('Метод записи исполнителя ещё не подтверждён')
    def release(self,*args):raise IntegrationUnavailable('Метод снятия назначения ещё не подтверждён')
    def post_comment(self,*args):raise IntegrationUnavailable('Метод комментария к наряду ещё не подтверждён')
