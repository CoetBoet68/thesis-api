"""Authenticated bridge-only OAuth context. No credentials in bodies or ambient state."""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request


@dataclass(frozen=True, repr=False)
class PersonalAccess:
    service: str
    token: str
    target: dict[str, str]

    def headers(self) -> dict[str, str]:
        result = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
        if self.service == "github":
            result.update({"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
        return result


_KEYS = {
    "github": {"owner", "installation_id"},
    "jira": {"cloud_id", "project"},
    "gcal": {"calendar_id"},
}


def _unique(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError
    return values


def _target(service: str, encoded: str) -> dict[str, str]:
    if len(encoded) > 4096:
        raise ValueError
    raw = base64.b64decode(encoded, altchars=b"-_", validate=True)
    if base64.urlsafe_b64encode(raw).decode() != encoded:
        raise ValueError
    target = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(target, dict) or target.keys() != _KEYS[service]:
        raise ValueError
    if not all(isinstance(value, str) and value for value in target.values()):
        raise ValueError
    if service == "github":
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", target["owner"]) or not re.fullmatch(
            r"[1-9][0-9]{0,19}", target["installation_id"]
        ):
            raise ValueError
    elif service == "jira":
        cloud = UUID(target["cloud_id"])
        if not cloud.int or str(cloud) != target["cloud_id"].lower():
            raise ValueError
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,254}", target["project"]):
            raise ValueError
        target["project"] = target["project"].upper()
    else:
        calendar = target["calendar_id"]
        if calendar in (".", "..") or not re.fullmatch(r"[A-Za-z0-9._@+#-]{1,1024}", calendar):
            raise ValueError
    return target


def _check_scope(access: PersonalAccess, body: dict) -> None:
    target = access.target
    if access.service == "github":
        matches = (
            isinstance(body.get("owner"), str)
            and body["owner"].lower() == target["owner"].lower()
            and "installation_id" not in body
            and ("repo" not in body or isinstance(body["repo"], str))
        )
    elif access.service == "gcal":
        matches = body.get("calendarId") == target["calendar_id"]
    else:
        project = body.get("project", target["project"])
        matches = (
            isinstance(project, str)
            and project.upper() == target["project"]
            and body.get("cloud_id", target["cloud_id"]) == target["cloud_id"]
            and "jql" not in body
        )
    if not matches:
        raise HTTPException(403, "Request outside the selected provider resource.")


async def _access(request: Request) -> PersonalAccess:
    # Registered route, never an externally supplied host/path or model output.
    parts = request.scope["route"].path.split("/")
    tokens = request.headers.getlist("X-Provider-Token")
    targets = request.headers.getlist("X-Provider-Target")
    if len(parts) < 4 or parts[1] != "personal" or parts[2] not in _KEYS:
        raise HTTPException(403, "Invalid provider route.")

    service = parts[2]
    try:
        if len(tokens) != 1 or len(targets) != 1:
            raise ValueError
        token = tokens[0]
        if not re.fullmatch(r"[A-Za-z0-9._~+/-]{1,12288}=*", token):
            raise ValueError
        if service == "github" and token.startswith(("ghp_", "github_pat_", "ghr_", "ghs_")):
            raise ValueError
        connection = PersonalAccess(service, token, _target(service, targets[0]))
    except (ValueError, RecursionError):
        raise HTTPException(400, "Invalid personal provider context.") from None
    try:
        body = await request.json()
    except (ValueError, RecursionError):
        raise HTTPException(422, "Invalid provider request.") from None
    if not isinstance(body, dict):
        raise HTTPException(422, "Invalid provider request.")
    _check_scope(connection, body)
    return connection


Provider = Annotated[PersonalAccess, Depends(_access)]
