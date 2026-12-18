"""Deterministic draft allocation. Writes require separate owner approval and adapter."""
from dataclasses import dataclass
from collections import deque

@dataclass(frozen=True)
class Order:
    id: str
    cell: str

@dataclass(frozen=True)
class Assignment:
    user: int
    clicker: str
    order: str

class PlanningConflict(ValueError): pass

def propose(users:list[int],clickers:list[str],previous:dict[str,int],
            open_orders:dict[str,Order],new_orders:list[Order],neighbors:dict[str,list[str]]) -> list[Assignment]:
    if len(set(users))!=len(users) or len(set(clickers))!=len(clickers):
        raise PlanningConflict('Повтор сотрудника или кликера')
    if len(users)>min(10,len(clickers)): raise PlanningConflict('Недостаточно кликеров')
    if len({o.id for o in open_orders.values()})!=len(open_orders):
        raise PlanningConflict('Один наряд привязан к нескольким кликерам')
    if not set(open_orders).issubset(clickers):raise PlanningConflict('Неизвестный кликер')
    # Retain last actual users first; then give unclaimed clickers with open work.
    available=set(clickers);chosen={}
    for user in users:
        preferred=sorted(c for c in available if previous.get(c)==user)
        if len(preferred)>1:raise PlanningConflict('Несколько прежних кликеров: требуется решение владельца')
        if preferred:chosen[user]=preferred[0];available.remove(preferred[0])
    for user in users:
        if user not in chosen:
            c=min(available,key=lambda c:(c not in open_orders,c))
            chosen[user]=c;available.remove(c)
    orders={c:o for c,o in open_orders.items() if c in chosen.values()}
    used={o.id for o in open_orders.values()}
    candidates={o.id:o for o in new_orders if o.id not in used}
    # BFS through neighbor graph, respecting topology rather than center distance.
    distances={};queue=deque()
    for o in orders.values():distances[o.cell]=0;queue.append(o.cell)
    if not queue and candidates:
        # No anchor exists: stable seed is a draft choice for the owner to review.
        seed=min(candidates.values(),key=lambda o:o.id).cell
        distances[seed]=0;queue.append(seed)
    while queue:
        cell=queue.popleft()
        for n in neighbors.get(cell,[]):
            if n not in distances:distances[n]=distances[cell]+1;queue.append(n)
    for c in chosen.values():
        if c in orders:continue
        reachable=[o for o in candidates.values() if o.cell in distances]
        if not reachable:raise PlanningConflict('Недостаточно связанных соседних нарядов; требуется владелец')
        o=min(reachable,key=lambda o:(distances[o.cell],o.id));orders[c]=o;del candidates[o.id]
    return [Assignment(u,chosen[u],orders[chosen[u]].id) for u in users]

def validate(assignments):
    if len(assignments)>10:raise PlanningConflict('Не более десяти назначений')
    for field in ('user','clicker','order'):
        values=[getattr(a,field) for a in assignments]
        if len(set(values))!=len(values):raise PlanningConflict('Повтор: '+field)
