from dataclasses import dataclass
import os
import secrets

@dataclass(frozen=True)
class Config:
    db_path: str
    demo: bool
    session_secret: str
    telegram_token: str
    max_token: str
    telegram_name: str
    max_name: str
    app_url: str
    vinolog_base: str
    vinolog_token: str
    pull_token: str
    registry_path: str
    assignments_path: str
    timesheet_path: str
    credential_key: str
    bootstrap: frozenset
    background: bool
    dw_mock_url: str = ''
    dw_mock_token: str = ''
    dw_reports_base: str = ''
    dw_reports_token: str = ''
    dw_tenant_id: str = ''

    @classmethod
    def from_env(cls):
        get = os.environ.get
        demo = get('MINIAPP_DEMO')=='1'
        secret = get('MINIAPP_SESSION_SECRET') or (secrets.token_urlsafe(48) if demo else '')
        if len(secret)<32:
            raise RuntimeError('Set MINIAPP_SESSION_SECRET to a secret of at least 32 characters')
        chiefs = frozenset(tuple(v.strip().split(':',1)) for v in get('MINIAPP_CHIEFS','').split(',') if v.strip())
        if any(len(v)!=2 or v[0] not in ('telegram','max') or not v[1].isdigit() for v in chiefs):
            raise RuntimeError('MINIAPP_CHIEFS format: telegram:123,max:456')
        return cls(get('MINIAPP_DB','var/miniapp-demo.sqlite3' if demo else 'var/miniapp.sqlite3'),
                   demo,secret,get('MINIAPP_TELEGRAM_TOKEN',''),get('MINIAPP_MAX_TOKEN',''),
                   get('MINIAPP_TELEGRAM_USERNAME','').lstrip('@'),get('MINIAPP_MAX_USERNAME','').lstrip('@'),
                   get('MINIAPP_URL','').rstrip('/'),get('VINOLOG_MINIAPP_BASE',''),get('VINOLOG_MINIAPP_TOKEN',''),
                   get('MINIAPP_PULL_TOKEN',''),get('VINOLOG_REGISTRY_PATH',''),
                   get('VINOLOG_ASSIGNMENTS_PATH',''),get('VINOLOG_TIMESHEET_PATH',''),
                   get('MINIAPP_CREDENTIAL_KEY',''),chiefs,get('MINIAPP_BACKGROUND','1')=='1',
                   get('MINIAPP_DW_MOCK_URL',''),get('MINIAPP_DW_MOCK_TOKEN',''),get('MINIAPP_DW_REPORTS_BASE',''),
                   get('MINIAPP_DW_REPORTS_TOKEN',''),get('MINIAPP_DW_TENANT_ID',''))

    def bot_link(self, platform, payload):
        if platform=='telegram' and self.telegram_name:
            return f'https://t.me/{self.telegram_name}?start={payload}'
        if platform=='max' and self.max_name:
            return f'https://max.ru/{self.max_name}?start={payload}'
        return None
