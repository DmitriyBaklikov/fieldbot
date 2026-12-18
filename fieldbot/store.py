import sqlite3
import json
from contextlib import contextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo('Europe/Moscow')
def now(): return datetime.now(TZ)

SCHEMA = '''
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,name TEXT NOT NULL,role TEXT NOT NULL DEFAULT 'employee',active INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,used_by INTEGER,revoked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS days(date TEXT PRIMARY KEY,working INTEGER NOT NULL,manual INTEGER NOT NULL DEFAULT 0,reason TEXT NOT NULL DEFAULT '',responsible INTEGER);
CREATE TABLE IF NOT EXISTS bookings(user_id INTEGER,date TEXT,status TEXT NOT NULL,created TEXT NOT NULL,PRIMARY KEY(user_id,date));
CREATE TABLE IF NOT EXISTS resources(date TEXT,clicker TEXT,work_order TEXT,state TEXT NOT NULL DEFAULT 'free',user_id INTEGER,PRIMARY KEY(date,clicker),UNIQUE(date,work_order));
CREATE TABLE IF NOT EXISTS transfers(id INTEGER PRIMARY KEY,date TEXT,clicker TEXT,old_user INTEGER,new_user INTEGER,at TEXT,UNIQUE(date,clicker,at));
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY,at TEXT,actor INTEGER,action TEXT,payload TEXT);
CREATE TABLE IF NOT EXISTS outbox(id INTEGER PRIMARY KEY,event_key TEXT UNIQUE,recipient INTEGER,body TEXT,report INTEGER DEFAULT 0,sent INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS jobs(key TEXT PRIMARY KEY,completed TEXT);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT);
CREATE TABLE IF NOT EXISTS registration_requests(user_id INTEGER PRIMARY KEY,state TEXT NOT NULL,created TEXT);
'''

class Store:
    def __init__(self,path):
        self.db = sqlite3.connect(path,isolation_level=None,timeout=30)
        self.db.row_factory=sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript(SCHEMA)
        if 'reply_markup' not in {r[1] for r in self.db.execute('PRAGMA table_info(outbox)')}:
            self.db.execute('ALTER TABLE outbox ADD COLUMN reply_markup TEXT')
        self.db.execute("""INSERT OR IGNORE INTO registration_requests(user_id,state,created)
            SELECT id,'pending',? FROM users u WHERE active=0
            AND NOT EXISTS (SELECT 1 FROM audit a WHERE a.action='disable' AND json_extract(a.payload,'$.user')=u.id)""",(now().isoformat(),))
    @contextmanager
    def transaction(self):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield self.db
            self.db.execute('COMMIT')
        except Exception:
            self.db.execute('ROLLBACK')
            raise
    def audit(self,actor,action,payload):
        self.db.execute('INSERT INTO audit(at,actor,action,payload) VALUES(?,?,?,?)',
                        (now().isoformat(),actor,action,json.dumps(payload,ensure_ascii=False)))
    def send(self,key,user,body,report=False,reply_markup=None):
        self.db.execute('INSERT OR IGNORE INTO outbox(event_key,recipient,body,report,reply_markup) VALUES(?,?,?,?,?)',
                        (key,user,body,int(report),json.dumps(reply_markup,ensure_ascii=False) if reply_markup is not None else None))
    def getmeta(self,key,default=''):
        row=self.db.execute('SELECT value FROM meta WHERE key=?',(key,)).fetchone()
        return row[0] if row else default
    def setmeta(self,key,value):
        self.db.execute('INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(key,str(value)))
