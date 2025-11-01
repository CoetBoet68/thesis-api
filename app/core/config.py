import base64, os
from typing import Dict
from fastapi import HTTPException
from dotenv import load_dotenv
from app.core.google_sa import get_google_access_token

load_dotenv()

JIRA_BASE_URL = os.getenv("JIRA_BASE_URL", "").rstrip("/")
JIRA_EMAIL = os.getenv("JIRA_EMAIL", "")
JIRA_API_TOKEN = os.getenv("JIRA_API_TOKEN", "")

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")

def jira_headers() -> Dict[str, str]:
    if not (JIRA_BASE_URL and JIRA_EMAIL and JIRA_API_TOKEN):
        raise HTTPException(500, "Jira credentials not configured")
    token = base64.b64encode(f"{JIRA_EMAIL}:{JIRA_API_TOKEN}".encode()).decode()
    return {"Authorization": f"Basic {token}", "Accept": "application/json", "Content-Type": "application/json"}

def github_headers() -> Dict[str, str]:
    if not GITHUB_TOKEN:
        raise HTTPException(500, "GitHub token not configured")
    return {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }

async def gcal_headers() -> Dict[str, str]:
    token = await get_google_access_token()
    return {"Authorization": f"Bearer {token}", "Accept": "application/json", "Content-Type": "application/json"}
