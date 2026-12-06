"""Conversation engine using OpenAI-compatible API (works with DeepSeek, Groq, OpenAI, etc.)."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Callable

from openai import AsyncOpenAI

logger = logging.getLogger(__name__)


@dataclass
class StreamEvent:
    """Events yielded during a conversation turn."""

    type: str  # "text_delta", "tool_start", "tool_result", "turn_complete", "error"
    text: str = ""
    tool_name: str = ""
    tool_input: dict | None = None


def _to_openai_tools(tool_definitions: list[dict[str, Any]]) -> list[dict]:
    """Convert our tool definitions to OpenAI function calling format."""
    tools = []
    for defn in tool_definitions:
        tools.append({
            "type": "function",
            "function": {
                "name": defn["name"],
                "description": defn.get("description", ""),
                "parameters": defn.get("input_schema", {"type": "object", "properties": {}}),
            },
        })
    return tools


class ConversationEngine:
    """Manages a conversation with tool use via OpenAI-compatible API.

    Works with DeepSeek, Groq, OpenAI, and any provider that implements
    the OpenAI chat completions API with function calling.
    """

    def __init__(
        self,
        client: AsyncOpenAI,
        model: str,
        system: str,
        tool_definitions: list[dict[str, Any]],
        tool_handlers: dict[str, Callable],
    ) -> None:
        self.client = client
        self.model = model
        self.system = system
        self.tools = _to_openai_tools(tool_definitions)
        self.tool_handlers = tool_handlers
        self.messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
        ]

    async def send(self, user_message: str) -> AsyncIterator[StreamEvent]:
        """Send a user message and yield streaming events."""
        self.messages.append({"role": "user", "content": user_message})

        while True:
            logger.info(
                "LLM call: %d messages, model=%s",
                len(self.messages),
                self.model,
            )

            response = await self.client.chat.completions.create(
                model=self.model,
                messages=self.messages,
                tools=self.tools if self.tools else None,
            )

            choice = response.choices[0]
            message = choice.message

            # Append assistant message to history
            self.messages.append(message.model_dump(exclude_none=True))

            # Yield text content
            if message.content:
                yield StreamEvent(type="text_delta", text=message.content)

            # Check for tool calls
            if not message.tool_calls:
                yield StreamEvent(type="turn_complete")
                break

            # Execute tool calls
            for tool_call in message.tool_calls:
                func = tool_call.function
                tool_name = func.name
                try:
                    tool_args = json.loads(func.arguments) if func.arguments else {}
                except json.JSONDecodeError:
                    tool_args = {}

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

                # Add tool result to message history
                self.messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": result_text,
                })
