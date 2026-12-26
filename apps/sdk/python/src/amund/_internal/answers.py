"""Spot an answer that did not come from the Amund API (amund-agile#661).

A sign-in page or proxy in front of the API answers a key with a redirect, or with
an HTML page and a 200. Neither means the data was saved, and following the redirect
would hand the request to another host.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from collections.abc import Mapping


class NotAnAmundAnswerError(Exception):
    """A redirect or a web page came back instead of an answer from the API."""


def not_an_amund_answer(status: int, headers: Mapping[str, str]) -> str | None:
    """Say what came back when it was not the API, else None.

    Names only the redirect's host: a sign-in URL carries tokens in its query.
    """
    if 300 <= status < 400 and status != 304:
        try:
            host = urlsplit(headers.get("Location") or "").hostname
        except ValueError:
            host = None
        got = f"a redirect (HTTP {status}{f' to {host}' if host else ''})"
    elif 200 <= status < 300 and (headers.get("Content-Type") or "").lower().startswith(
        "text/html"
    ):
        got = f"a web page (HTTP {status})"
    else:
        return None
    return (
        f"got {got} instead of an answer from the Amund API. A sign-in page or proxy "
        "may be in front of it; check AMUND_ENDPOINT"
    )
