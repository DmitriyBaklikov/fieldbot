"""Local owner-operated imports for integration testing; not an HTTP endpoint.
Input files are deliberately explicit fixtures until production APIs are verified.
"""
import argparse,json,os
from decimal import Decimal
from .store import Store
from .service import Service
from .reporting import Reports,Result
from .planning import propose,Order
from .weather import Hour,evaluate
from .workflows import Workflows

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['forecast','draft','report','refresh'])
    p.add_argument('date');p.add_argument('file')
    args=p.parse_args()
    owner=int(os.environ['OWNER_TELEGRAM_ID']);s=Store(os.environ.get('DATABASE_PATH','fieldbot.sqlite3'));v=Service(s,owner)
    data=json.load(open(args.file))
    if args.action=='forecast':
        d=evaluate([Hour(**x) for x in data]);v.weather(args.date,d);print(d)
    elif args.action=='draft':
        users=[r[0] for r in s.db.execute("SELECT user_id FROM bookings WHERE date=? AND status='confirmed' ORDER BY created,user_id",(args.date,))]
        draft=propose(users,data['clickers'],{k:int(val) for k,val in data['previous'].items()},
                      {k:Order(**val) for k,val in data['open_orders'].items()},[Order(**x) for x in data['new_orders']],data['neighbors'])
        rev=Workflows(v).save_draft(owner,args.date,draft)
        print(json.dumps({'revision':rev,'assignments':[a.__dict__ for a in draft]},ensure_ascii=False))
    else:
        results=[Result(int(x['user']),x['name'],Decimal(str(x['hectares'])),None if x.get('payment') is None else Decimal(str(x['payment'])),x.get('disputed',False)) for x in data]
        print('Изменения сохранены' if Reports(s).publish(args.date,results,manual=args.action=='refresh') else 'Без изменений')
if __name__=='__main__':main()
