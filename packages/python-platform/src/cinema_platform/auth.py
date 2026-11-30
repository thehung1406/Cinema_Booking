"""Fail-closed, uncached identity adapter and per-caller internal service auth."""

from collections.abc import Callable, Collection, Mapping
import hashlib
import hmac
import ipaddress
import json
import re
from typing import Annotated

import httpx
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError
from pydantic_settings import NoDecode

_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_SERVICE_AUTH_DETAILS = {
    503: "Service caller credentials are not configured",
    401: "Invalid service credential",
    403: "Service caller is not permitted",
}


def _parse_caller_key_hashes(value: object) -> object:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return {}
    if not isinstance(value, Mapping) or not all(
        isinstance(caller, str) and isinstance(digest, str) for caller, digest in value.items()
    ):
        return {}
    return value


# An empty map denies internal requests without taking down the rest of the service.
CallerKeyHashes = Annotated[dict[str, str], NoDecode, BeforeValidator(_parse_caller_key_hashes)]


class Principal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: int = Field(gt=0)
    role: str
    permissions: list[str]
    is_active: bool


class AuthError(Exception):
    def __init__(self, status_code: int):
        self.status_code = status_code
        super().__init__("Identity validation failed")


def hash_service_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _normalize_ip(value: str | None) -> str | None:
    if not value:
        return None
    try:
        addr = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    return str(addr.ipv4_mapped) if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped else str(addr)


def extract_client_ip(
    request, *, require_valid_ip: bool = False, fallback: str = "127.0.0.1"
) -> str:
    forwarded = _normalize_ip(request.headers.get("x-real-ip"))
    if forwarded is not None:
        return forwarded
    peer = request.client.host if request.client and request.client.host else None
    normalized_peer = _normalize_ip(peer)
    if normalized_peer is not None:
        return normalized_peer
    if not require_valid_ip and peer:
        return peer
    return fallback


def verify_service_caller(
    x_service_key: str,
    caller_key_hashes: Mapping[str, str],
    allowed: Collection[str],
) -> str:
    allowed_set = frozenset(allowed)
    if not allowed_set:
        raise ValueError("Allowed callers must not be empty")
    if not caller_key_hashes:
        raise AuthError(503)
    seen: set[str] = set()
    for caller, expected in caller_key_hashes.items():
        if not caller or not isinstance(expected, str) or not _SHA256_HEX.fullmatch(expected):
            raise AuthError(503)
        if expected in seen:
            raise AuthError(503)
        seen.add(expected)
    if len(x_service_key) < 32 or len(x_service_key) > 512:
        raise AuthError(401)
    digest = hash_service_key(x_service_key)
    matched: str | None = None
    # Scan every entry without short-circuiting so response timing does not leak slot order.
    for caller, expected in caller_key_hashes.items():
        if hmac.compare_digest(digest, expected):
            matched = caller
    if matched is None:
        raise AuthError(401)
    if matched not in allowed_set:
        raise AuthError(403)
    return matched


def require_service_caller(
    caller_key_hashes: Mapping[str, str] | Callable[[], Mapping[str, str]],
    allowed: Collection[str],
):
    from fastapi import Header, HTTPException

    allowed_set = frozenset(allowed)
    if not allowed_set:
        raise ValueError("Allowed callers must not be empty")

    def dependency(x_service_key: str = Header(default="")) -> str:
        hashes = caller_key_hashes() if callable(caller_key_hashes) else caller_key_hashes
        try:
            return verify_service_caller(x_service_key, hashes, allowed_set)
        except AuthError as exc:
            raise HTTPException(
                exc.status_code,
                _SERVICE_AUTH_DETAILS.get(exc.status_code, "Service authentication failed"),
            ) from exc

    return dependency


class AuthClient:
    def __init__(self, client: httpx.AsyncClient, origin: str, service_key: str):
        url = httpx.URL(origin)
        if url.scheme not in {"http", "https"} or not url.host or url.userinfo or url.path != "/" or url.query or url.fragment:
            raise ValueError("Identity origin must be HTTP(S), without path/credentials")
        self.client, self.origin, self.service_key = client, str(url).rstrip("/"), service_key

    async def introspect(self, token: str, permission: str | None = None) -> Principal:
        if len(self.service_key) < 32:
            raise AuthError(503)
        try:
            response = await self.client.post(
                self.origin + "/internal/v1/auth/introspect",
                headers={"X-Service-Key": self.service_key}, json={"token": token},
                timeout=5, follow_redirects=False,
            )
            if response.status_code in {401, 403}:
                raise AuthError(response.status_code)
            if response.status_code != 200:
                raise AuthError(503)
            principal = Principal.model_validate(response.json())
        except (httpx.RequestError, ValidationError, ValueError) as exc:
            raise AuthError(503) from exc
        if not principal.is_active or (permission and permission not in principal.permissions):
            raise AuthError(403)
        return principal
