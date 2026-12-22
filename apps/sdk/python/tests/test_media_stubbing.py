"""Tests for Multimedia Phase 0a inline media stubbing (amund-agile#645)."""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace

import pytest

from amund._internal.media import (
    decoded_base64_length,
    strip_inline_media,
    strip_inline_media_with_count,
)
from amund.adapters.anthropic import _safe_input_messages as anthropic_safe_input
from amund.adapters.google_genai import _request_messages as gemini_request_messages
from amund.adapters.openai import (
    _responses_messages as openai_responses_messages,
)
from amund.adapters.openai import (
    _safe_input_messages as openai_safe_input,
)


def _b64(n_bytes: int) -> str:
    return base64.b64encode(b"x" * n_bytes).decode("ascii")


@pytest.mark.parametrize("n_bytes", [0, 1, 2, 3, 4, 17, 1024, 1_048_576])
def test_decoded_base64_length_exact_without_decoding(n_bytes: int) -> None:
    assert decoded_base64_length(_b64(n_bytes)) == n_bytes


def test_openai_chat_media_parts_become_stubs_and_urls_file_ids_unchanged() -> None:
    img_b64 = _b64(120)
    audio_b64 = _b64(340)
    pdf_b64 = _b64(512)
    kwargs = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Analyze these"},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{img_b64}"},
                    },
                    {
                        "type": "image_url",
                        "image_url": {"url": "https://example.com/photo.png"},
                    },
                    {
                        "type": "input_audio",
                        "input_audio": {"data": audio_b64, "format": "wav"},
                    },
                    {
                        "type": "file",
                        "file": {
                            "file_data": f"data:application/pdf;base64,{pdf_b64}",
                            "filename": "report.pdf",
                        },
                    },
                    {
                        "type": "file",
                        "file": {"file_id": "file-abc123"},
                    },
                ],
            }
        ]
    }
    captured = openai_safe_input(kwargs)
    assert captured is not None
    parts = captured["messages"][0]["content"]

    assert parts[0] == {"type": "text", "text": "Analyze these"}
    assert parts[1] == {
        "type": "blob",
        "modality": "image",
        "mime_type": "image/png",
        "amund.bytes": 120,
        "amund.stripped": True,
    }
    assert parts[2] == {
        "type": "image_url",
        "image_url": {"url": "https://example.com/photo.png"},
    }
    assert parts[3] == {
        "type": "blob",
        "modality": "audio",
        "mime_type": "audio/wav",
        "amund.bytes": 340,
        "amund.stripped": True,
    }
    assert parts[4] == {
        "type": "blob",
        "modality": "document",
        "mime_type": "application/pdf",
        "amund.bytes": 512,
        "amund.stripped": True,
    }
    assert parts[5] == {"type": "file", "file": {"file_id": "file-abc123"}}
    # No hash keys anywhere
    assert "sha256" not in json.dumps(captured)


def test_openai_responses_media_parts_become_stubs() -> None:
    img_b64 = _b64(250)
    file_b64 = _b64(600)
    kwargs = {
        "input": [
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": "Describe"},
                    {
                        "type": "input_image",
                        "image_url": f"data:image/jpeg;base64,{img_b64}",
                    },
                    {
                        "type": "input_image",
                        "image_url": "https://cdn.example.com/pic.jpg",
                    },
                    {
                        "type": "input_file",
                        "file_data": file_b64,
                        "filename": "notes.pdf",
                    },
                    {
                        "type": "input_file",
                        "file_id": "file-xyz",
                    },
                ],
            }
        ]
    }
    msgs = openai_responses_messages(kwargs)
    parts = msgs[0]["content"]
    assert parts[0] == {"type": "input_text", "text": "Describe"}
    assert parts[1] == {
        "type": "blob",
        "modality": "image",
        "mime_type": "image/jpeg",
        "amund.bytes": 250,
        "amund.stripped": True,
    }
    assert parts[2] == {
        "type": "input_image",
        "image_url": "https://cdn.example.com/pic.jpg",
    }
    assert parts[3] == {
        "type": "blob",
        "modality": "document",
        "mime_type": "application/pdf",
        "amund.bytes": 600,
        "amund.stripped": True,
    }
    assert parts[4] == {"type": "input_file", "file_id": "file-xyz"}


def test_anthropic_image_and_document_base64_become_stubs_and_url_unchanged() -> None:
    img_b64 = _b64(400)
    doc_b64 = _b64(800)
    kwargs = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Check this"},
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/webp",
                            "data": img_b64,
                        },
                    },
                    {
                        "type": "image",
                        "source": {
                            "type": "url",
                            "url": "https://example.com/a.webp",
                        },
                    },
                    {
                        "type": "document",
                        "source": {
                            "type": "base64",
                            "media_type": "application/pdf",
                            "data": doc_b64,
                        },
                    },
                ],
            }
        ]
    }
    captured = anthropic_safe_input(kwargs)
    assert captured is not None
    parts = captured["messages"][0]["content"]
    assert parts[0] == {"type": "text", "text": "Check this"}
    assert parts[1] == {
        "type": "blob",
        "modality": "image",
        "mime_type": "image/webp",
        "amund.bytes": 400,
        "amund.stripped": True,
    }
    assert parts[2] == {
        "type": "image",
        "source": {"type": "url", "url": "https://example.com/a.webp"},
    }
    assert parts[3] == {
        "type": "blob",
        "modality": "document",
        "mime_type": "application/pdf",
        "amund.bytes": 800,
        "amund.stripped": True,
    }


def test_gemini_inline_data_becomes_stub_not_dropped() -> None:
    raw = b"\x89PNG" + b"0" * 996
    content = SimpleNamespace(
        role="user",
        parts=[
            SimpleNamespace(text="What is in this video?"),
            SimpleNamespace(
                inline_data=SimpleNamespace(mime_type="video/mp4", data=raw)
            ),
        ],
    )
    msgs = gemini_request_messages({"contents": [content]})
    assert len(msgs) == 1
    assert msgs[0]["role"] == "user"
    assert msgs[0]["content"] == [
        {"type": "text", "text": "What is in this video?"},
        {
            "type": "blob",
            "modality": "video",
            "mime_type": "video/mp4",
            "amund.bytes": 1000,
            "amund.stripped": True,
        },
    ]

    # Dict inlineData with unknown modality falls back to "document" keeping mime_type
    out, count = strip_inline_media_with_count(
        {"inlineData": {"mimeType": "application/vnd.custom+bin", "data": _b64(42)}}
    )
    assert count == 1
    assert out == {
        "type": "blob",
        "modality": "document",
        "mime_type": "application/vnd.custom+bin",
        "amund.bytes": 42,
        "amund.stripped": True,
    }


def test_one_megabyte_image_stays_well_under_512kb() -> None:
    one_mb_b64 = _b64(1_048_576)
    kwargs = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Caption"},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{one_mb_b64}"},
                    },
                ],
            }
        ]
    }
    captured = openai_safe_input(kwargs)
    serialized = json.dumps(captured).encode("utf-8")
    assert len(serialized) < 512 * 1024
    assert captured["messages"][0]["content"][1]["amund.bytes"] == 1_048_576


def test_langchain_standard_and_v1_blocks_become_stubs() -> None:
    img_b64 = _b64(320)
    aud_b64 = _b64(480)
    pdf_b64 = _b64(640)
    parts = [
        {
            "type": "image",
            "source_type": "base64",
            "data": img_b64,
            "mime_type": "image/png",
        },
        {
            "type": "image",
            "source_type": "url",
            "url": "https://example.com/lc.png",
        },
        {
            "type": "audio",
            "base64": aud_b64,
            "mime_type": "audio/wav",
        },
        {
            "type": "file",
            "source_type": "base64",
            "data": pdf_b64,
            "mime_type": "application/pdf",
        },
    ]
    out, count = strip_inline_media_with_count(parts)
    assert count == 3
    assert out[0] == {
        "type": "blob",
        "modality": "image",
        "mime_type": "image/png",
        "amund.bytes": 320,
        "amund.stripped": True,
    }
    assert out[1] == parts[1]
    assert out[2] == {
        "type": "blob",
        "modality": "audio",
        "mime_type": "audio/wav",
        "amund.bytes": 480,
        "amund.stripped": True,
    }
    assert out[3] == {
        "type": "blob",
        "modality": "document",
        "mime_type": "application/pdf",
        "amund.bytes": 640,
        "amund.stripped": True,
    }


def test_stub_is_idempotent_and_plain_text_unchanged() -> None:
    stub = {
        "type": "blob",
        "modality": "image",
        "mime_type": "image/png",
        "amund.bytes": 123,
        "amund.stripped": True,
    }
    out, count = strip_inline_media_with_count(stub)
    assert count == 0
    assert out == stub
    assert strip_inline_media("hello world") == "hello world"
