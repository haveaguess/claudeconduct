import httpx
import pytest

from claudeconduct.classify import (
    _build_prompt,
    _truncate_fallback,
    summarise,
    to_speech,
)


def test_truncate_fallback_no_tag() -> None:
    text = " ".join(["word"] * 30)
    out = _truncate_fallback(text, None)
    assert out.endswith("...")
    assert len(out.split()) == 25  # 25 words, "..." attaches to last word


def test_truncate_fallback_with_tag() -> None:
    out = _truncate_fallback("hello world", "release / feat-foo")
    assert out == "release / feat-foo: hello world"


def test_build_prompt_includes_tag_instruction() -> None:
    prompt = _build_prompt("the reply", tag="onboard / main")
    assert "onboard / main:" in prompt
    assert "<reply>\nthe reply\n</reply>" in prompt


def test_build_prompt_omits_tag_block_when_missing() -> None:
    prompt = _build_prompt("the reply", tag=None)
    assert "literal tag" not in prompt


def test_summarise_returns_fallback_when_no_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    # Override the whole lookup chain — env var, ~/.grobot/.env, repo .env.
    # Patching get_api_key is cleaner than patching three separate sources.
    monkeypatch.setattr("claudeconduct.classify.get_api_key", lambda: None)
    out = summarise("a short reply", tag="t")
    assert out == "t: a short reply"


def test_summarise_handles_http_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x" * 120)

    def boom(*args, **kwargs):
        raise httpx.ConnectError("nope")

    monkeypatch.setattr(httpx, "post", boom)
    out = summarise("the reply text", tag=None)
    assert out == "the reply text"


def test_to_speech_expands_numeric_range_with_hyphen() -> None:
    # The bug: "5-8 GB" was spoken as "five minus eight G B"
    assert to_speech("we need 5-8 GB free") == "we need 5 to 8 gigabytes free"


def test_to_speech_expands_units() -> None:
    assert "500 milliseconds" in to_speech("response in 500ms")
    assert "30 seconds" in to_speech("30s timeout")
    assert "20 percent" in to_speech("CPU at 20% headroom")


def test_to_speech_handles_tilde_approx() -> None:
    assert to_speech("~600MB free") == "around 600 megabytes free"


def test_to_speech_replaces_slashes_in_paths() -> None:
    out = to_speech("hit /api/v1/messages endpoint")
    assert "slash" in out
    assert "/api" not in out


def test_to_speech_passthrough_for_plain_english() -> None:
    plain = "LinkedIn login is live for customers"
    assert to_speech(plain) == plain


def test_summarise_strips_quotes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x" * 120)

    class FakeResp:
        def raise_for_status(self) -> None: ...
        def json(self) -> dict:
            return {"content": [{"text": '"release: CI green, ready to merge"'}]}

    monkeypatch.setattr(httpx, "post", lambda *a, **k: FakeResp())
    out = summarise("anything", tag="release")
    assert out == "release: CI green, ready to merge"
