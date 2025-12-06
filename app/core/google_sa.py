import os, time, json
from typing import Optional, Dict, Any

from dotenv import load_dotenv
from google.oauth2 import service_account
from google.auth.transport.requests import Request

load_dotenv()

GOOGLE_TOKEN_SCOPES = os.getenv("GOOGLE_TOKEN_SCOPES", "https://www.googleapis.com/auth/calendar")
GOOGLE_SA_KEY_JSON = os.getenv("GOOGLE_SA_KEY_JSON", "")

_creds: Optional[service_account.Credentials] = None
_cached_token: Optional[str] = None
_cached_exp: int = 0

def _load_sa_info() -> Dict[str, Any]:
    if not GOOGLE_SA_KEY_JSON:
        raise RuntimeError("GOOGLE_SA_KEY_JSON is empty")
    try:
        data = json.loads(GOOGLE_SA_KEY_JSON)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"GOOGLE_SA_KEY_JSON is not valid JSON: {e}") from e
    for k in ("type","project_id","private_key_id","private_key","client_email"):
        if not data.get(k):
            raise RuntimeError(f"GOOGLE_SA_KEY_JSON missing field: {k}")
    data.setdefault("token_uri", "https://oauth2.googleapis.com/token")
    return data

def _build_creds():
    global _creds
    info = _load_sa_info()
    scopes = [s.strip() for s in GOOGLE_TOKEN_SCOPES.replace(",", " ").split() if s.strip()]
    _creds = service_account.Credentials.from_service_account_info(info, scopes=scopes)

async def get_google_access_token() -> str:
    global _creds, _cached_token, _cached_exp
    now = int(time.time())
    if _creds is None:
        _build_creds()
    if not (_cached_token and _cached_exp - now > 300 and _creds and _creds.valid):
        _creds.refresh(Request())
        _cached_token = _creds.token
        _cached_exp = int(_creds.expiry.timestamp()) if _creds.expiry else now + 3000
    return _cached_token
