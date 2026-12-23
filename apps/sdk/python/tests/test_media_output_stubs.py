"""Output-side media (amund-agile#645): media bytes in model outputs become stubs."""

from __future__ import annotations

import base64
import os

from amund._internal.media import strip_inline_media_with_count

B64 = base64.b64encode(os.urandom(3000)).decode()


def _stub(value, modality, mime):
    assert value == {
        "type": "blob",
        "modality": modality,
        "mime_type": mime,
        "amund.bytes": 3000,
        "amund.stripped": True,
    }


def test_chat_completions_assistant_audio_keeps_the_transcript():
    out = {
        "role": "assistant",
        "audio": {"id": "a1", "data": B64, "transcript": "hi", "expires_at": 1},
    }
    got, n = strip_inline_media_with_count(out)
    assert n == 1
    assert got["audio"]["transcript"] == "hi" and got["audio"]["id"] == "a1"
    _stub(got["audio"]["data"], "audio", "audio/octet-stream")


def test_responses_image_generation_and_output_audio():
    out = [
        {
            "type": "image_generation_call",
            "id": "ig1",
            "result": B64,
            "output_format": "webp",
        },
        {"type": "output_audio", "data": B64, "format": "mp3", "transcript": "ok"},
    ]
    got, n = strip_inline_media_with_count(out)
    assert n == 2
    _stub(got[0]["result"], "image", "image/webp")
    assert got[0]["id"] == "ig1"
    _stub(got[1]["data"], "audio", "audio/octet-stream")
    assert got[1]["transcript"] == "ok"


def test_images_api_b64_json():
    got, n = strip_inline_media_with_count(
        {"data": [{"b64_json": B64, "revised_prompt": "a cat"}]}
    )
    assert n == 1
    _stub(got["data"][0]["b64_json"], "image", "image/png")
    assert got["data"][0]["revised_prompt"] == "a cat"


def test_text_and_urls_beside_these_keys_are_left_alone():
    keep = {
        "audio": {"data": "not base64, a sentence.", "transcript": "x"},
        "img": {
            "type": "image_generation_call",
            "result": "https://cdn.example.com/a.png",
        },
        "b": {"b64_json": "short"},
    }
    got, n = strip_inline_media_with_count(keep)
    assert n == 0 and got == keep


def test_idempotent():
    once, _ = strip_inline_media_with_count({"audio": {"data": B64, "transcript": "t"}})
    again, n = strip_inline_media_with_count(once)
    assert n == 0 and again == once


def test_sibling_media_in_a_stubbed_item_is_also_stripped():
    item = {
        "type": "image_generation_call",
        "result": B64,
        "extra": {"type": "input_audio", "input_audio": {"data": B64, "format": "wav"}},
        "b64_json": B64,
    }
    got, n = strip_inline_media_with_count(item)
    assert n == 3
    assert B64 not in str(got)


def test_loose_base64_still_counts_as_bytes():
    raw = base64.urlsafe_b64encode(os.urandom(3000)).decode().rstrip("=")
    wrapped = "\n ".join(raw[i : i + 76] for i in range(0, len(raw), 76))
    for data in (raw, wrapped, "data:audio/wav;base64," + B64):
        got, n = strip_inline_media_with_count({"data": data, "transcript": "t"})
        assert n == 1 and got["data"]["amund.stripped"] is True
