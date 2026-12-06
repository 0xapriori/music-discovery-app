"""Regression: production 400 on 2026-12-06.

Sequence: the model presented picks and called save_recommendations_md; after
the tool result it returned an empty reply (end_turn). The engine removed the
tool_result message, leaving a tool call with no result, and the user's next
message was rejected by the API.
"""
import asyncio
from types import SimpleNamespace

from src.agents.conversation_anthropic import AnthropicConversationEngine


class _Block(SimpleNamespace):
    def model_dump(self, exclude_none=True):
        return {k: v for k, v in self.__dict__.items() if v is not None}


def _resp(blocks, stop_reason="end_turn"):
    return SimpleNamespace(content=blocks, stop_reason=stop_reason, usage=None)


class _Client:
    def __init__(self, responses):
        self._responses = list(responses)
        self.requests = []
        self.messages = self

    async def create(self, **kwargs):
        self.requests.append([dict(m) for m in kwargs["messages"]])
        return self._responses.pop(0)


def _pairs_ok(messages):
    for i, m in enumerate(messages):
        content = m["content"] if isinstance(m["content"], list) else []
        for b in content:
            if b.get("type") == "tool_use":
                nxt = messages[i + 1] if i + 1 < len(messages) else None
                assert nxt is not None, "tool_use is the last message"
                ids = [x.get("tool_use_id") for x in nxt["content"] if isinstance(nxt["content"], list)]
                assert b["id"] in ids, "tool_use without tool_result"
    return True


async def _collect(engine, text):
    return [ev async for ev in engine.send(text)]


def test_empty_reply_after_tool_result_keeps_history_valid():
    async def save(args):
        return "Saved."

    client = _Client([
        _resp([
            _Block(type="text", text="Here are your picks."),
            _Block(type="tool_use", id="toolu_1", name="save_recommendations_md", input={}),
        ], stop_reason="tool_use"),
        _resp([]),  # empty reply after the tool result
        _resp([_Block(type="text", text="Nice, Ultraviolence is great.")]),
    ])
    engine = AnthropicConversationEngine(client, "m", "sys", [], {"save_recommendations_md": save})

    events = asyncio.run(_collect(engine, "find me something new"))
    texts = [e.text for e in events if e.type == "text_delta"]
    assert texts == ["Here are your picks."]  # no "couldn't answer" tacked on
    assert _pairs_ok(engine.messages)
    assert engine.messages[-1]["role"] == "assistant"

    # The follow-up message that failed in production must now go through.
    events = asyncio.run(_collect(engine, "liking Lana Del Rey's Ultraviolence"))
    assert [e.text for e in events if e.type == "text_delta"] == ["Nice, Ultraviolence is great."]
    assert _pairs_ok(client.requests[-1])


def test_refusal_on_plain_message_drops_it_and_tells_the_user():
    client = _Client([_resp([], stop_reason="refusal")])
    engine = AnthropicConversationEngine(client, "m", "sys", [], {})
    events = asyncio.run(_collect(engine, "hello"))
    assert any(e.type == "text_delta" and "couldn't answer" in e.text for e in events)
    assert engine.messages == []
