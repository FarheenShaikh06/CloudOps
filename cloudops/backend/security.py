import hmac
import os
import secrets
import time

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, SecretStr

ORIGINS = {"http://127.0.0.1:18083", "http://localhost:18083", "http://127.0.0.1:5173", "http://localhost:5173"}
bearer = HTTPBearer(auto_error=False)


class Login(BaseModel):
    token: SecretStr = Field(min_length=24, max_length=200)


class Ticket(BaseModel):
    ticket: SecretStr = Field(min_length=24, max_length=200)


class Security:
    def __init__(self):
        self.sessions, self.tickets, self.failures = {}, {}, {}

    def check_token(self, token):
        expected = os.getenv("CLOUDOPS_ADMIN_TOKEN", "")
        return len(expected) >= 24 and hmac.compare_digest(expected.encode(), token.encode())

    def origin(self, request):
        if request.headers.get("origin") and request.headers["origin"] not in ORIGINS:
            raise HTTPException(403, "This browser origin is not permitted")

    def prune(self):
        now = time.time()
        self.sessions = {k: v for k, v in self.sessions.items() if v["expires_at"] > now}
        self.tickets = {k: v for k, v in self.tickets.items() if v > now}
        self.failures = {k: v for k, v in self.failures.items() if now-v[0] < 60}

    def login(self, request, token=None, ticket=None):
        self.origin(request)
        self.prune()
        key = request.client.host
        previous = self.failures.get(key, (time.time(), 0))
        if previous[1] >= 5:
            raise HTTPException(429, "Too many sign-in attempts; retry after one minute")
        valid = self.check_token(token) if token is not None else self.tickets.pop(ticket, 0) > time.time()
        if not valid:
            if len(self.failures) < 200:
                self.failures[key] = (previous[0], previous[1]+1)
            raise HTTPException(401, "Invalid administrator credential")
        if len(self.sessions) >= 16:
            self.sessions.pop(next(iter(self.sessions)))
        sid, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        self.sessions[sid] = {"csrf": csrf, "expires_at": time.time()+8*3600}
        return sid, self.sessions[sid]


async def authenticated(request: Request, credential: HTTPAuthorizationCredentials | None = Depends(bearer)):
    security = request.app.state.backend.security
    security.origin(request)
    security.prune()
    if credential and security.check_token(credential.credentials):
        return {"method": "bearer"}
    session = security.sessions.get(request.cookies.get("cloudops_session", ""))
    if not session:
        raise HTTPException(401, "Administrator sign-in required")
    if request.method not in {"GET", "HEAD", "OPTIONS"} and not hmac.compare_digest(session["csrf"], request.headers.get("x-cloudops-csrf", "")):
        raise HTTPException(403, "Session CSRF token required")
    return {"method": "session", **session}
