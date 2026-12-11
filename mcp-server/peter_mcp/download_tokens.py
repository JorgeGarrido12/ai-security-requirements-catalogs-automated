"""Tokens de descarga firmados con HMAC-SHA256, con caducidad y de un solo uso.

Sustituyen a la tabla `tokens` de MariaDB del flujo anterior: el token lleva dentro el
proyecto y la caducidad, y la firma impide alterarlos. El control de un solo uso se
guarda en memoria, valido para una unica instancia del servidor.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from dataclasses import dataclass


class TokenError(ValueError):
    """Token mal formado, con firma invalida, caducado o ya usado."""


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@dataclass(frozen=True)
class DownloadClaim:
    project: str
    expires_at: int
    nonce: str


class DownloadTokenService:
    def __init__(self, key: bytes, ttl_seconds: int, clock=time.time) -> None:
        if len(key) < 32:
            raise ValueError("La clave de firma debe tener al menos 32 bytes")
        self._key = key
        self._ttl = ttl_seconds
        self._clock = clock
        self._used: dict[str, int] = {}
        self._lock = threading.Lock()

    def _sign(self, payload: bytes) -> str:
        return _b64e(hmac.new(self._key, payload, hashlib.sha256).digest())

    def issue(self, project: str) -> tuple[str, int]:
        expires_at = int(self._clock()) + self._ttl
        payload = json.dumps(
            {"p": project, "e": expires_at, "n": secrets.token_urlsafe(16)},
            separators=(",", ":"),
        ).encode("utf-8")
        token = f"{_b64e(payload)}.{self._sign(payload)}"
        return token, expires_at

    def verify(self, token: str, consume: bool = True) -> DownloadClaim:
        try:
            payload_b64, signature = token.split(".", 1)
            payload = _b64d(payload_b64)
        except (ValueError, TypeError) as exc:
            raise TokenError("Token mal formado") from exc

        if not hmac.compare_digest(signature, self._sign(payload)):
            raise TokenError("Firma invalida")

        try:
            data = json.loads(payload)
            claim = DownloadClaim(project=str(data["p"]), expires_at=int(data["e"]), nonce=str(data["n"]))
        except (ValueError, KeyError, TypeError) as exc:
            raise TokenError("Contenido del token invalido") from exc

        now = int(self._clock())
        if claim.expires_at < now:
            raise TokenError("Token caducado")

        with self._lock:
            self._purge(now)
            if claim.nonce in self._used:
                raise TokenError("Token ya utilizado")
            if consume:
                self._used[claim.nonce] = claim.expires_at
        return claim

    def _purge(self, now: int) -> None:
        expired = [n for n, exp in self._used.items() if exp < now]
        for nonce in expired:
            del self._used[nonce]
