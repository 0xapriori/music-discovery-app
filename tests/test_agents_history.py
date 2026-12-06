"""History trimming in the Anthropic conversation engine (no network)."""

from __future__ import annotations

import random

import pytest

from src.agents.conversation_anthropic import _MAX_HISTORY, AnthropicConversationEngine


def _engine() -> AnthropicConversationEngine:
    return AnthropicConversationEngine(
        client=None, model="test", system="sys", tool_definitions=[], tool_handlers={}
    )


_counter = 0


def _tid() -> str:
    global _counter
    _counter += 1
    return f"toolu_{_counter}"


def _user(text: str) -> dict:
    return {"role": "user", "content": text}


def _assistant_text(text: str, thinking: bool = True) -> dict:
    blocks = []
    if thinking:
        blocks.append({"type": "thinking", "thinking": "hmm", "signature": "sig"})
    blocks.append({"type": "text", "text": text})
    return {"role": "assistant", "content": blocks}


def _tool_round(n_tools: int = 1, thinking: bool = True) -> list[dict]:
    ids = [_tid() for _ in range(n_tools)]
    blocks = []
    if thinking:
        blocks.append({"type": "thinking", "thinking": "plan", "signature": "sig"})
        blocks.append({"type": "redacted_thinking", "data": "xx"})
    blocks += [{"type": "tool_use", "id": i, "name": "discover_artists", "input": {}} for i in ids]
    return [
        {"role": "assistant", "content": blocks},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": i, "content": "[]"} for i in ids]},
    ]


def _turn(rng: random.Random, i: int) -> list[dict]:
    msgs = [_user(f"q{i}")]
    for _ in range(rng.randint(0, 3)):
        msgs += _tool_round(rng.randint(1, 2), thinking=rng.random() < 0.7)
    msgs.append(_assistant_text(f"a{i}", thinking=rng.random() < 0.7))
    return msgs


def _ids(msg: dict, block_type: str, key: str) -> set[str]:
    content = msg.get("content")
    if not isinstance(content, list):
        return set()
    return {b[key] for b in content if isinstance(b, dict) and b.get("type") == block_type}


def _assert_valid(messages: list[dict]) -> None:
    first = messages[0]
    assert first["role"] == "user"
    assert not _ids(first, "tool_result", "tool_use_id")
    for idx, msg in enumerate(messages):
        results = _ids(msg, "tool_result", "tool_use_id")
        if results:
            assert idx > 0
            assert results <= _ids(messages[idx - 1], "tool_use", "id"), "orphan tool_result"
        uses = _ids(msg, "tool_use", "id")
        if uses and idx + 1 < len(messages):
            assert uses <= _ids(messages[idx + 1], "tool_result", "tool_use_id"), "tool_use lacks result"
    # roles alternate
    for a, b in zip(messages, messages[1:]):
        assert a["role"] != b["role"]


def _has_thinking(messages: list[dict]) -> bool:
    return any(
        isinstance(m.get("content"), list)
        and any(b.get("type") in ("thinking", "redacted_thinking") for b in m["content"])
        for m in messages
    )


def test_short_history_untouched():
    eng = _engine()
    eng.messages = [_user("prime"), _assistant_text("hi")] + _tool_round() + [_assistant_text("ok")]
    before = [dict(m) for m in eng.messages]
    eng._trim_history()
    assert eng.messages == before
    assert _has_thinking(eng.messages)


@pytest.mark.parametrize("seed", range(40))
def test_trim_keeps_pairs_and_strips_thinking(seed):
    rng = random.Random(seed)
    eng = _engine()
    eng.messages = [_user("prime")]
    # Sometimes the prime reply is itself a tool call
    if rng.random() < 0.5:
        eng.messages += _tool_round() + [_assistant_text("profile noted")]
    else:
        eng.messages.append(_assistant_text("profile noted"))
    for i in range(rng.randint(4, 12)):
        eng.messages += _turn(rng, i)
    # Mid-turn state: a new user message, possibly with a pending tool loop
    eng.messages.append(_user("next"))
    for _ in range(rng.randint(0, 2)):
        eng.messages += _tool_round()

    original_len = len(eng.messages)
    eng._trim_history()

    _assert_valid(eng.messages)
    if len(eng.messages) < original_len:
        assert len(eng.messages) <= _MAX_HISTORY
        assert not _has_thinking(eng.messages)
        assert eng.messages[0]["content"] == "prime"
    # The last message must be unchanged in role/identity (the pending request)
    assert eng.messages[-1]["role"] == "user"


def test_trim_with_tool_use_prime_drops_prime_reply():
    eng = _engine()
    eng.messages = [_user("prime")] + _tool_round()  # prime reply is a tool call
    eng.messages.append(_assistant_text("done"))
    for i in range(10):
        eng.messages += [_user(f"q{i}"), _assistant_text(f"a{i}")]
    eng._trim_history()
    _assert_valid(eng.messages)
    assert not _has_thinking(eng.messages)
    assert len(eng.messages) <= _MAX_HISTORY


def test_trim_noop_when_window_is_one_tool_loop():
    eng = _engine()
    eng.messages = [_user("prime"), _assistant_text("hi"), _user("go")]
    for _ in range(8):
        eng.messages += _tool_round()
    before = list(eng.messages)
    eng._trim_history()
    # Cannot trim without orphaning a tool_result; history left intact
    assert eng.messages == before
    _assert_valid(eng.messages)


def test_system_prompt_sent_as_cached_block():
    eng = _engine()
    assert eng._system_blocks == [
        {"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}
    ]
