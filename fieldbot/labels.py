"""User-facing identifiers are business numbers from Vinolog, never database IDs."""
from sqlite3 import OperationalError

def order_number(store,order_id):
    try:
        row=store.db.execute('SELECT number FROM external_orders WHERE id=?',(str(order_id),)).fetchone()
    except OperationalError:
        row=None
    return row[0].strip() if row and row[0] and row[0].strip() else 'номер не загружен'
