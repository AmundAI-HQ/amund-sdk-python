"""Tests for the compat manifest loader."""

from __future__ import annotations

import pytest

from amund.data.compat import get_library_status, load_manifest


@pytest.mark.req("MEM-20")
def test_load_manifest_returns_dict_with_known_keys() -> None:
    manifest = load_manifest()
    assert isinstance(manifest, dict)
    for key in (
        "chromadb",
        "pinecone",
        "weaviate-client",
        "qdrant-client",
        "mem0ai",
        "mem0",
        "langgraph",
        "langchain",
        "openai",
        "anthropic",
        "pgvector",
    ):
        assert key in manifest, f"Missing key: {key}"


@pytest.mark.req("MEM-20")
def test_get_chromadb_v5_adapter() -> None:
    adapter = get_library_status("chromadb", "0.5.3")
    assert adapter is not None
    assert adapter["id"] == "chroma_v5"
    assert adapter["status"] == "unsupported"


@pytest.mark.req("MEM-20")
def test_get_unknown_library_returns_none() -> None:
    result = get_library_status("unknown_lib")
    assert result is None


@pytest.mark.req("MEM-20")
def test_get_openai_no_version_returns_first_adapter() -> None:
    adapter = get_library_status("openai")
    assert adapter is not None
    assert adapter["id"] == "openai_v1"
    assert adapter["status"] == "full"


@pytest.mark.req("MEM-20")
def test_get_chromadb_v4_adapter() -> None:
    adapter = get_library_status("chromadb", "0.4.0")
    assert adapter is not None
    assert adapter["id"] == "chroma_v4"
    assert adapter["status"] == "unsupported"


@pytest.mark.req("MEM-20")
def test_get_pinecone_v2_adapter() -> None:
    adapter = get_library_status("pinecone", "2.5.0")
    assert adapter is not None
    assert adapter["id"] == "pinecone_v2"
    assert adapter["status"] == "unsupported"


@pytest.mark.req("MEM-20")
def test_uncaptured_vector_stores_and_mem0_are_not_claimed_supported() -> None:
    """amund-agile#576: compat_manifest must reflect what is captured today."""
    manifest = load_manifest()
    uncaptured = (
        "chromadb",
        "pinecone",
        "weaviate-client",
        "qdrant-client",
        "mem0ai",
        "mem0",
    )
    for lib in uncaptured:
        for adapter in manifest[lib]["adapters"]:
            assert adapter["status"] == "unsupported", (
                f"{lib}/{adapter['id']} claimed {adapter['status']!r}"
            )
    for lib in ("langgraph", "langchain", "openai", "anthropic"):
        for adapter in manifest[lib]["adapters"]:
            assert adapter["status"] == "full"
