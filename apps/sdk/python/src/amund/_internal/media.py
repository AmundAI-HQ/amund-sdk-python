"""Shared inline binary media stubbing for Amund Python SDK (amund-agile#645).

Replaces inline base64 / raw-byte media parts across OpenAI (Chat Completions
and Responses), Anthropic, Gemini, and OTel GenAI shapes with a compact
OTel GenAI-shaped blob stub containing no binary content and no hash:

    {
        "type": "blob",
        "modality": "image" | "audio" | "video" | "document",
        "mime_type": "<from part or data URI>",
        "amund.bytes": <decoded byte length>,
        "amund.stripped": True,
    }

HTTP(S) URL references, provider file IDs, and plain text pass through
unchanged. Decoded byte length is estimated arithmetically from base64 length
and padding without decoding the payload.
"""

from __future__ import annotations

import base64
import binascii
import mimetypes
from typing import Any

_VALID_MODALITIES = frozenset({"image", "audio", "video", "document"})

_AUDIO_FORMAT_MIME: dict[str, str] = {
    "wav": "audio/wav",
    "mp3": "audio/mpeg",
    "mpeg": "audio/mpeg",
    "ogg": "audio/ogg",
    "opus": "audio/opus",
    "flac": "audio/flac",
    "aac": "audio/aac",
    "m4a": "audio/mp4",
    "webm": "audio/webm",
    "pcm": "audio/pcm",
    "pcm16": "audio/pcm",
}


def decoded_base64_length(b64: str) -> int:
    """Compute decoded byte length from a base64 string without decoding it."""
    if not b64:
        return 0
    # Ignore surrounding whitespace; strip embedded newlines if present.
    s = b64.strip()
    if "\n" in s or "\r" in s:
        s = s.replace("\n", "").replace("\r", "")
    n = len(s)
    if n == 0:
        return 0
    padding = 2 if s.endswith("==") else (1 if s.endswith("=") else 0)
    return max(0, (n * 3) // 4 - padding)


def modality_from_mime(mime_type: str | None, fallback: str = "document") -> str:
    """Derive OTel GenAI modality from a MIME type."""
    if isinstance(mime_type, str):
        prefix = mime_type.strip().lower().split("/", 1)[0]
        if prefix in ("image", "audio", "video"):
            return prefix
    return fallback if fallback in _VALID_MODALITIES else "document"


def parse_data_uri(uri: str) -> tuple[str, int] | None:
    """Parse ``data:[<mime>][;base64],<payload>`` -> ``(mime_type, byte_len)``.

    Returns ``None`` if ``uri`` is not a ``data:`` URI.
    """
    if not isinstance(uri, str) or not uri.startswith("data:"):
        return None
    comma = uri.find(",")
    if comma == -1:
        return None
    header = uri[5:comma]
    payload = uri[comma + 1 :]
    parts = [p.strip() for p in header.split(";") if p.strip()]
    is_base64 = any(p.lower() == "base64" for p in parts)
    mime_type = "application/octet-stream"
    for p in parts:
        if p.lower() != "base64" and "/" in p:
            mime_type = p.lower()
            break
    byte_len = (
        decoded_base64_length(payload) if is_base64 else len(payload.encode("utf-8"))
    )
    return mime_type, byte_len


def make_blob_stub(
    mime_type: str | None,
    data: str | bytes | bytearray | None = None,
    *,
    byte_len: int | None = None,
    fallback_modality: str = "document",
) -> dict[str, Any]:
    """Construct the canonical OTel GenAI-shaped blob stub (no content, no hash)."""
    resolved_mime = (
        mime_type.strip()
        if isinstance(mime_type, str) and mime_type.strip()
        else "application/octet-stream"
    )
    if byte_len is None:
        if isinstance(data, (bytes, bytearray)):
            byte_len = len(data)
        elif isinstance(data, str):
            parsed = parse_data_uri(data)
            if parsed is not None:
                if resolved_mime == "application/octet-stream":
                    resolved_mime = parsed[0]
                byte_len = parsed[1]
            else:
                byte_len = decoded_base64_length(data)
        else:
            byte_len = 0
    return {
        "type": "blob",
        "modality": modality_from_mime(resolved_mime, fallback=fallback_modality),
        "mime_type": resolved_mime,
        "amund.bytes": byte_len,
        "amund.stripped": True,
    }


def _mime_from_filename(filename: Any) -> str | None:
    if not isinstance(filename, str) or not filename:
        return None
    guessed, _ = mimetypes.guess_type(filename)
    return guessed


def _audio_mime(fmt: Any) -> str:
    if isinstance(fmt, str) and fmt.strip():
        key = fmt.strip().lower()
        if "/" in key:
            return key
        return _AUDIO_FORMAT_MIME.get(key, f"audio/{key}")
    return "audio/octet-stream"


def _is_http_url(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    lower = value.strip().lower()
    return lower.startswith(("http://", "https://"))


def _is_inline_payload(value: Any) -> bool:
    """Raw bytes, or a string that decodes as base64 (never a transcript)."""
    if isinstance(value, (bytes, bytearray)):
        return True
    if not isinstance(value, str) or len(value) < 16 or _is_http_url(value):
        return False
    if parse_data_uri(value) is not None:
        return True
    # Fail closed: accept whitespace, URL-safe alphabet and missing padding.
    compact = "".join(value.split()).replace("-", "+").replace("_", "/")
    try:
        base64.b64decode(compact + "=" * (-len(compact) % 4), validate=True)
    except (binascii.Error, ValueError):
        return False
    return True


def _image_mime(fmt: Any) -> str:
    if isinstance(fmt, str) and fmt.strip():
        key = fmt.strip().lower()
        return key if "/" in key else f"image/{'jpeg' if key == 'jpg' else key}"
    return "image/png"


def _try_stub_output(part: dict[str, Any]) -> dict[str, Any] | None:
    """Model outputs that carry media bytes beside useful fields (transcript, id).

    The bytes field is replaced by a stub; everything else in the item is kept.
    """
    part_type = part.get("type")

    # OpenAI Chat Completions assistant audio: {id, data, transcript, expires_at}
    if _is_inline_payload(part.get("data")) and (
        "transcript" in part or "expires_at" in part
    ):
        return {
            **part,
            "data": make_blob_stub(
                "audio/octet-stream", part["data"], fallback_modality="audio"
            ),
        }

    # OpenAI Responses image generation: {"type": "image_generation_call", "result"}
    if part_type == "image_generation_call" and _is_inline_payload(part.get("result")):
        mime = _image_mime(part.get("output_format"))
        return {
            **part,
            "result": make_blob_stub(mime, part["result"], fallback_modality="image"),
        }

    # OpenAI Responses / Realtime audio output parts: {"type": "output_audio", "data"}
    if part_type in ("output_audio", "audio") and _is_inline_payload(part.get("data")):
        mime = _audio_mime(part.get("format"))
        return {
            **part,
            "data": make_blob_stub(mime, part["data"], fallback_modality="audio"),
        }

    # OpenAI Images API: {"data": [{"b64_json": "<b64>", "revised_prompt": ...}]}
    if _is_inline_payload(part.get("b64_json")):
        mime = _image_mime(part.get("output_format"))
        return {
            **part,
            "b64_json": make_blob_stub(
                mime, part["b64_json"], fallback_modality="image"
            ),
        }

    return None


def _try_stub_dict(part: dict[str, Any]) -> dict[str, Any] | None:
    """Return a blob stub if ``part`` is an inline binary media part, else ``None``."""
    part_type = part.get("type")

    # Already a stripped blob stub — leave untouched (idempotent).
    if (
        part_type == "blob"
        and part.get("amund.stripped") is True
        and "content" not in part
    ):
        return None

    # OTel GenAI BlobPart with inline content.
    if part_type == "blob" and isinstance(part.get("content"), (str, bytes, bytearray)):
        mod = part.get("modality")
        fallback = (
            mod if isinstance(mod, str) and mod in _VALID_MODALITIES else "document"
        )
        return make_blob_stub(
            part.get("mime_type") or part.get("mimeType"),
            part["content"],
            fallback_modality=fallback,
        )

    # OpenAI Chat Completions: {"type": "image_url", "image_url": {"url": "data:..."}}
    if part_type == "image_url":
        img = part.get("image_url")
        url = (
            img.get("url")
            if isinstance(img, dict)
            else (img if isinstance(img, str) else None)
        )
        if isinstance(url, str):
            parsed = parse_data_uri(url)
            if parsed is not None:
                return make_blob_stub(
                    parsed[0], byte_len=parsed[1], fallback_modality="image"
                )
        return None

    # OpenAI Chat Completions: input_audio {data, format}
    if part_type == "input_audio":
        audio = part.get("input_audio")
        if isinstance(audio, dict) and isinstance(
            audio.get("data"), (str, bytes, bytearray)
        ):
            return make_blob_stub(
                _audio_mime(audio.get("format")),
                audio["data"],
                fallback_modality="audio",
            )
        return None

    # OpenAI Chat Completions: file {file_data, filename?}
    if part_type == "file":
        file_obj = part.get("file")
        if isinstance(file_obj, dict) and isinstance(
            file_obj.get("file_data"), (str, bytes, bytearray)
        ):
            mime = _mime_from_filename(file_obj.get("filename"))
            return make_blob_stub(
                mime, file_obj["file_data"], fallback_modality="document"
            )

    # OpenAI Responses API: {"type": "input_image", "image_url": "data:..."}
    if part_type == "input_image":
        img = part.get("image_url")
        url = (
            img.get("url")
            if isinstance(img, dict)
            else (img if isinstance(img, str) else None)
        )
        if isinstance(url, str):
            parsed = parse_data_uri(url)
            if parsed is not None:
                return make_blob_stub(
                    parsed[0], byte_len=parsed[1], fallback_modality="image"
                )
        return None

    # OpenAI Responses API: input_file {file_data, filename?}
    if part_type == "input_file":
        if isinstance(part.get("file_data"), (str, bytes, bytearray)):
            mime = _mime_from_filename(part.get("filename"))
            return make_blob_stub(mime, part["file_data"], fallback_modality="document")
        return None

    # Anthropic: image/document with source.type == "base64"
    if part_type in ("image", "document"):
        source = part.get("source")
        if (
            isinstance(source, dict)
            and source.get("type") == "base64"
            and isinstance(source.get("data"), (str, bytes, bytearray))
        ):
            mime = source.get("media_type") or source.get("mediaType")
            return make_blob_stub(
                mime,
                source["data"],
                fallback_modality="image" if part_type == "image" else "document",
            )

    # LangChain standard (source_type="base64") and v1 ("base64" key) blocks
    if part_type in ("image", "audio", "video", "file"):
        fallback_mod = (
            part_type if part_type in ("image", "audio", "video") else "document"
        )
        mime = part.get("mime_type") or part.get("mimeType") or part.get("mediaType")
        if part.get("source_type") == "base64" and isinstance(
            part.get("data"), (str, bytes, bytearray)
        ):
            return make_blob_stub(mime, part["data"], fallback_modality=fallback_mod)
        if isinstance(part.get("base64"), (str, bytes, bytearray)):
            return make_blob_stub(mime, part["base64"], fallback_modality=fallback_mod)

    # Gemini dict form: inline_data / inlineData
    inline = (
        part.get("inline_data") if "inline_data" in part else part.get("inlineData")
    )
    if isinstance(inline, dict) and isinstance(
        inline.get("data"), (str, bytes, bytearray)
    ):
        mime = inline.get("mime_type") or inline.get("mimeType")
        return make_blob_stub(mime, inline["data"], fallback_modality="document")

    # Generic OTel GenAI URI part carrying a data: URI.
    if part_type == "uri" and isinstance(part.get("uri"), str):
        parsed = parse_data_uri(part["uri"])
        if parsed is not None:
            mod = part.get("modality")
            fallback = (
                mod if isinstance(mod, str) and mod in _VALID_MODALITIES else "document"
            )
            return make_blob_stub(
                part.get("mime_type") or parsed[0],
                byte_len=parsed[1],
                fallback_modality=fallback,
            )

    return None


def strip_inline_media_with_count(
    value: Any, *, _max_depth: int = 32
) -> tuple[Any, int]:
    """Recursively replace inline binary media parts with blob stubs.

    Returns ``(normalized_value, stripped_count)``. Never mutates the input.
    """
    if _max_depth <= 0 or value is None or isinstance(value, (str, int, float, bool)):
        return value, 0

    if isinstance(value, dict):
        output = _try_stub_output(value)
        if output is not None:
            # Kept fields may hold more media (a second bytes field): scan them too.
            rest, n = strip_inline_media_with_count(output, _max_depth=_max_depth - 1)
            return rest, n + 1
        stub = _try_stub_dict(value)
        if stub is not None:
            return stub, 1
        total = 0
        changed = False
        out: dict[Any, Any] = {}
        for k, v in value.items():
            nv, c = strip_inline_media_with_count(v, _max_depth=_max_depth - 1)
            out[k] = nv
            if c:
                total += c
                changed = True
        return (out, total) if changed else (value, 0)

    if isinstance(value, list):
        total = 0
        changed = False
        out_list: list[Any] = []
        for item in value:
            ni, c = strip_inline_media_with_count(item, _max_depth=_max_depth - 1)
            out_list.append(ni)
            if c:
                total += c
                changed = True
        return (out_list, total) if changed else (value, 0)

    if isinstance(value, tuple):
        total = 0
        changed = False
        out_items: list[Any] = []
        for item in value:
            ni, c = strip_inline_media_with_count(item, _max_depth=_max_depth - 1)
            out_items.append(ni)
            if c:
                total += c
                changed = True
        return (tuple(out_items), total) if changed else (value, 0)

    return value, 0


def strip_inline_media(value: Any) -> Any:
    """Replace inline binary media parts with OTel GenAI-shaped blob stubs."""
    normalized, _ = strip_inline_media_with_count(value)
    return normalized
