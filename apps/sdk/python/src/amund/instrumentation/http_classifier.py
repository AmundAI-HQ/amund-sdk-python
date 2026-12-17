"""HTTP endpoint classifier — maps known vector-store URLs to memory_type.

Pure functions only. Never raises — returns None on any error.
"""

from __future__ import annotations

import re

# Each entry: (compiled_host_pattern, compiled_path_pattern, memory_type)
# "retrieval" = read/query operation; "store" = write/upsert operation.
_VECTOR_STORE_PATTERNS_RAW = [
    # Pinecone REST (classic + integrated records API)
    (r".*\.pinecone\.io", r"/query", "retrieval"),
    (r".*\.pinecone\.io", r"/records/namespaces/.+/search", "retrieval"),
    (r".*\.pinecone\.io", r"/vectors/upsert", "store"),
    (r".*\.pinecone\.io", r"/records/namespaces/.+/upsert", "store"),
    # Weaviate REST (legacy v3 / explicit REST; v4 gRPC is not visible to HTTP hooks)
    (r".*\.weaviate\.network", r"/v1/graphql", "retrieval"),
    (r".*\.weaviate\.network", r"/v1/objects", "store"),
    # Chroma v4 (chromadb < 0.5)
    (
        r"localhost|127\.0\.0\.1|.*\.trychroma\.com",
        r"/api/v1/collections/.+/query",
        "retrieval",
    ),
    (
        r"localhost|127\.0\.0\.1|.*\.trychroma\.com",
        r"/api/v1/collections/.+/(?:add|upsert)",
        "store",
    ),
    # Chroma 0.5+ / 1.x (HttpClient / AsyncHttpClient)
    (
        r"localhost|127\.0\.0\.1|.*\.trychroma\.com",
        r"/api/v2/tenants/.+/collections/.+/query",
        "retrieval",
    ),
    (
        r"localhost|127\.0\.0\.1|.*\.trychroma\.com",
        r"/api/v2/tenants/.+/collections/.+/(?:add|upsert)",
        "store",
    ),
    # Qdrant HTTP (cloud or local; prefer_grpc=True is not visible to HTTP hooks)
    (
        r".*\.qdrant\.io|localhost|127\.0\.0\.1",
        r"/collections/.+/points/(?:search|query)",
        "retrieval",
    ),
    (
        r".*\.qdrant\.io|localhost|127\.0\.0\.1",
        r"/collections/.+/points",
        "store",
    ),
]

# Compiled once at module load.
_COMPILED_PATTERNS: list[tuple[re.Pattern[str], re.Pattern[str], str]] = [
    (re.compile(host), re.compile(path), memory_type)
    for host, path, memory_type in _VECTOR_STORE_PATTERNS_RAW
]


def _normalize_host(host: str) -> str:
    """Lowercase hostname with any trailing ``:port`` stripped."""
    h = host.strip().lower()
    if h.startswith("["):
        # IPv6 literal like [::1]:8000
        end = h.find("]")
        return h[1:end] if end != -1 else h
    if ":" in h:
        return h.split(":", 1)[0]
    return h


def _normalize_path(path: str) -> str:
    """URL path component with any query string / fragment stripped."""
    p = path.split("?", 1)[0].split("#", 1)[0]
    return p.rstrip("/") if len(p) > 1 else p


def classify_http_span(host: str, path: str) -> str | None:
    """Return memory_type ("retrieval" or "store") if URL matches a known vector store.

    Args:
        host: Hostname (with optional ``:port``), e.g. "api.pinecone.io".
        path: URL path component (query string stripped), e.g. "/query".

    Returns:
        "retrieval", "store", or None when no pattern matches or an error occurs.
    """
    try:
        if not host or not path:
            return None
        norm_host = _normalize_host(host)
        norm_path = _normalize_path(path)
        for host_pat, path_pat, memory_type in _COMPILED_PATTERNS:
            if host_pat.fullmatch(norm_host) and path_pat.fullmatch(norm_path):
                return memory_type
        return None
    except Exception:  # noqa: BLE001
        return None
