"""Greenhouse Harvest v3 OAuth token management."""

import base64
import logging
import time
from dataclasses import dataclass

import httpx

logger = logging.getLogger(__name__)


@dataclass
class TokenInfo:
    access_token: str
    expires_at: float
    token_type: str = "Bearer"


class GreenhouseAuth:
    """Manages OAuth tokens for Greenhouse Harvest v3 API."""

    REFRESH_BUFFER_SECONDS = 300

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        auth_url: str = "https://auth.greenhouse.io/token",
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._auth_url = auth_url
        self._token: TokenInfo | None = None
        self._http_client: httpx.AsyncClient | None = None

    def _build_basic_auth_header(self) -> str:
        credentials = f"{self._client_id}:{self._client_secret}"
        encoded = base64.b64encode(credentials.encode()).decode()
        return f"Basic {encoded}"

    async def _get_http_client(self) -> httpx.AsyncClient:
        if self._http_client is None:
            self._http_client = httpx.AsyncClient(timeout=30.0)
        return self._http_client

    async def _fetch_token(self) -> TokenInfo:
        client = await self._get_http_client()
        response = await client.post(
            self._auth_url,
            headers={
                "Authorization": self._build_basic_auth_header(),
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data={"grant_type": "client_credentials"},
        )
        response.raise_for_status()

        body = response.json()
        if "access_token" not in body:
            raise ValueError(f"Unexpected auth response: missing access_token")

        expires_at = body.get("expires_at")
        if isinstance(expires_at, str):
            from datetime import datetime

            expires_at = datetime.fromisoformat(expires_at).timestamp()
        elif expires_at is None:
            expires_at = time.time() + 3600

        token = TokenInfo(
            access_token=body["access_token"],
            expires_at=float(expires_at),
            token_type=body.get("token_type", "Bearer"),
        )
        logger.info("Greenhouse OAuth token acquired, expires at %s", expires_at)
        return token

    def _is_token_valid(self) -> bool:
        if self._token is None:
            return False
        return time.time() + self.REFRESH_BUFFER_SECONDS < self._token.expires_at

    async def get_token(self) -> str:
        if not self._is_token_valid():
            self._token = await self._fetch_token()
        return self._token.access_token

    def invalidate_token(self) -> None:
        self._token = None

    async def close(self) -> None:
        if self._http_client:
            await self._http_client.aclose()
            self._http_client = None
