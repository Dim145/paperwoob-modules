"""Names available to modules (see paperwoob's ``compat/jose``)."""

from __future__ import annotations

from typing import Any


def get_unverified_header(token: str | bytes) -> dict[str, Any]:
    raise NotImplementedError(token)


def get_unverified_claims(token: str | bytes) -> dict[str, Any]:
    raise NotImplementedError(token)
