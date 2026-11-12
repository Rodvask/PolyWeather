"""Session and password handling for the admin app."""

from __future__ import annotations

import hmac

from fastapi import Request, Response
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from polyweather.admin.config import AdminConfig

COOKIE_NAME = "polyweather_admin"
SALT = "polyweather-admin-session"


class AdminAuth:
    def __init__(self, config: AdminConfig) -> None:
        self.config = config
        self.serializer = URLSafeTimedSerializer(config.secret, salt=SALT)
        self.max_age = config.session_hours * 3600

    def verify_password(self, candidate: str) -> bool:
        if self.config.password is None:
            return False
        return hmac.compare_digest(candidate.encode("utf-8"), self.config.password.encode("utf-8"))

    def verify_api_token(self, candidate: str) -> bool:
        if self.config.api_token is None:
            return False
        return hmac.compare_digest(candidate.encode("utf-8"), self.config.api_token.encode("utf-8"))

    def create_session(self) -> str:
        return self.serializer.dumps({"sub": "admin", "v": 1})

    def read_session(self, token: str | None) -> str | None:
        if not token:
            return None
        try:
            payload = self.serializer.loads(token, max_age=self.max_age)
        except (BadSignature, SignatureExpired):
            return None
        if payload.get("sub") != "admin" or payload.get("v") != 1:
            return None
        return "admin"

    def is_authenticated(self, request: Request) -> bool:
        if self.config.allow_anonymous and self.config.password is None:
            return True
        if self.read_session(request.cookies.get(COOKIE_NAME)) is not None:
            return True
        header = request.headers.get("authorization", "")
        if header.lower().startswith("bearer "):
            return self.verify_api_token(header[7:].strip())
        return False

    def set_session_cookie(self, response: Response) -> None:
        response.set_cookie(
            COOKIE_NAME,
            self.create_session(),
            max_age=self.max_age,
            httponly=True,
            secure=self.config.cookie_secure,
            samesite="lax",
            path="/",
        )

    @staticmethod
    def clear_session_cookie(response: Response) -> None:
        response.delete_cookie(COOKIE_NAME, path="/")
