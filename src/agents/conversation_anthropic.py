"""Conversation engine using the Anthropic API (Claude models)."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any, Callable

from anthropic import AsyncAnthropic, RateLimitError

from .conversation import StreamEvent

logger = logging.getLogger(__name__)

# Keep the first 2 messages (system prime + response) + last N messages
_MAX_HISTORY = 14


def _has_block(message: dict[str, Any], block_type: str) -> bool:
    """True if the message content contains a block of the given type."""
    content = message.get("content")
    if not isinstance(content, list):
        return False
    return any(isinstance(b, dict) and b.get("type") == block_type for b in content)


def _without_thinking(message: dict[str, Any]) -> dict[str, Any]:
    """Return the message with its thinking blocks removed.

    Current Claude models tie each thinking block to everything that came
    before it in the conversation. Trimming old turns changes that history, so
    thinking blocks kept after a trim would be rejected or misread. Dropping
    all of them at trim time is the supported way to cut history.
    """
    content = message.get("content")
    if message.get("role") != "assistant" or not isinstance(content, list):
        return message
    kept = [
        b for b in content
        if not (isinstance(b, dict) and b.get("type") in ("thinking", "redacted_thinking"))
    ]
    if not kept:
        kept = [{"type": "text", "text": "(no reply)"}]
    return {**message, "content": kept}


class AnthropicConversationEngine:
    """Manages a conversation with tool use via the Anthropic API.

    Same interface as ConversationEngine but uses Claude's native format:
    - System prompt is a separate parameter (not in messages)
    - Tool definitions use {name, description, input_schema} directly
    - Tool inputs arrive as parsed dicts (not JSON strings)
    - Tool results go in a user message with tool_result content blocks
    """

    def __init__(
        self,
        client: AsyncAnthropic,
        model: str,
        system: str,
        tool_definitions: list[dict[str, Any]],
        tool_handlers: dict[str, Callable],
    ) -> None:
        self.client = client
        self.model = model
        self.system = system
        # Sent as one cached block. Tools render before system, so this
        # breakpoint caches tool definitions + system prompt together. Built
        # once so the prefix is byte-identical on every call.
        self._system_blocks: list[dict[str, Any]] = [
            {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}
        ]
        self.tools = tool_definitions
        self.tool_handlers = tool_handlers
        self.messages: list[dict[str, Any]] = []

    def _trim_history(self) -> None:
        """Keep first 2 messages (prime + response) + last N messages.

        This prevents unbounded context growth from tool results (discovery
        JSON can be 20K+ tokens). The profile prime is preserved so the LLM
        always knows who the user is.
        """
        if len(self.messages) <= _MAX_HISTORY:
            return

        # Keep first 2 (prime exchange) + last (_MAX_HISTORY - 2)
        head = self.messages[:2]
        # If the first reply is itself a tool call, its tool_result lives in
        # message 3, which may be trimmed. Keep only the prime in that case.
        # Stand in a short text reply so user/assistant turns still alternate.
        if len(head) == 2 and _has_block(head[1], "tool_use"):
            head = [head[0], {"role": "assistant", "content": [{"type": "text", "text": "Got it."}]}]
        tail = self.messages[-(_MAX_HISTORY - 2):]

        # The tail must start with a plain user turn. A user message carrying
        # tool_result blocks is not a valid start: its matching tool_use sits
        # in the assistant message just before it, which has been cut off, and
        # the API rejects the orphan with a 400.
        while tail and (tail[0].get("role") != "user" or _has_block(tail[0], "tool_result")):
            tail = tail[1:]

        if not tail:
            # The whole window is one unfinished tool loop; trimming would
            # break it. Leave history alone until the turn completes.
            return

        self.messages = [_without_thinking(m) for m in head + tail]
        logger.info("Trimmed history to %d messages", len(self.messages))

    async def send(self, user_message: str) -> AsyncIterator[StreamEvent]:
        """Send a user message and yield streaming events."""
        self.messages.append({"role": "user", "content": user_message})

        while True:
            self._trim_history()

            logger.info(
                "Anthropic call: %d messages, model=%s",
                len(self.messages),
                self.model,
            )

            # Retry with backoff on rate limit errors
            for attempt in range(3):
                try:
                    response = await self.client.messages.create(
                        model=self.model,
                        system=self._system_blocks,
                        messages=self.messages,
                        tools=self.tools,
                        # Thinking counts toward max_tokens on current models,
                        # so leave room for it on top of the reply itself.
                        max_tokens=16000,
                    )
                    break
                except RateLimitError:
                    if attempt < 2:
                        wait = (attempt + 1) * 5
                        logger.warning("Rate limited, retrying in %ds (attempt %d/3)", wait, attempt + 1)
                        await asyncio.sleep(wait)
                    else:
                        raise

            usage = getattr(response, "usage", None)
            if usage is not None:
                cache_read = getattr(usage, "cache_read_input_tokens", None)
                cache_write = getattr(usage, "cache_creation_input_tokens", None)
                if cache_read is not None or cache_write is not None:
                    logger.info(
                        "Anthropic usage: input=%s output=%s cache_read=%s cache_creation=%s",
                        getattr(usage, "input_tokens", None),
                        getattr(usage, "output_tokens", None),
                        cache_read,
                        cache_write,
                    )

            # The model can decline a request outright; the reply is then empty
            # and must not go into history (an empty assistant turn is invalid).
            refused = response.stop_reason == "refusal"
            if refused or not response.content:
                logger.warning("Empty or refused response (stop_reason=%s)", response.stop_reason)
                last = self.messages[-1] if self.messages else None
                after_tool = last is not None and _has_block(last, "tool_result")
                if after_tool:
                    # The last message carries tool results. Removing it would
                    # orphan the tool call before it, so close the turn with a
                    # short assistant message instead.
                    self.messages.append(
                        {"role": "assistant", "content": [{"type": "text", "text": "Done."}]}
                    )
                elif last is not None and last.get("role") == "user":
                    self.messages.pop()
                # An empty reply right after a tool ran (typically after saving
                # recommendations) just means the model had nothing to add —
                # the user already has their answer, so say nothing more.
                if refused or not after_tool:
                    yield StreamEvent(
                        type="text_delta",
                        text="I couldn't answer that one. Try asking it a different way?",
                    )
                yield StreamEvent(type="turn_complete")
                break

            # Append assistant message to history (serialize content blocks)
            self.messages.append({
                "role": "assistant",
                "content": [block.model_dump(exclude_none=True) for block in response.content],
            })

            # Process content blocks
            tool_use_blocks = []
            for block in response.content:
                if block.type == "text":
                    if block.text:
                        yield StreamEvent(type="text_delta", text=block.text)
                elif block.type == "tool_use":
                    tool_use_blocks.append(block)

            # If no tool calls, we're done
            if not tool_use_blocks:
                yield StreamEvent(type="turn_complete")
                break

            # Execute tool calls and collect results
            tool_results = []
            for block in tool_use_blocks:
                tool_name = block.name
                tool_args = block.input  # already a dict, no JSON parsing needed

                logger.info("Tool call: %s(%s)", tool_name, json.dumps(tool_args)[:200])
                yield StreamEvent(type="tool_start", tool_name=tool_name, tool_input=tool_args)

                handler = self.tool_handlers.get(tool_name)
                if handler is None:
                    result_text = f"Unknown tool: {tool_name}"
                else:
                    try:
                        result = await handler(tool_args)
                        if isinstance(result, dict) and "content" in result:
                            result_text = result["content"][0]["text"]
                        elif isinstance(result, str):
                            result_text = result
                        else:
                            result_text = json.dumps(result)
                    except Exception as e:
                        logger.exception("Tool %s failed", tool_name)
                        result_text = f"Tool error: {e}"

                logger.info("Tool result: %s -> %s", tool_name, result_text[:200])
                yield StreamEvent(type="tool_result", tool_name=tool_name, text=result_text)

                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": result_text,
                })

            # Add all tool results as a single user message
            self.messages.append({
                "role": "user",
                "content": tool_results,
            })
