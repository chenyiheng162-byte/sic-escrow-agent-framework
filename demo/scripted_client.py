"""A deterministic stand-in for an LLM, so the demo runs offline with no API key.

It only chooses which tool to call next. Agent Framework's real function-invocation loop,
approval flow and MCP client execute the call. Swap in any Agent Framework chat client to
let a model make the choices.
"""

from __future__ import annotations

import itertools
import json

from agent_framework import BaseChatClient, ChatResponse, Content, FunctionInvocationLayer, Message


class ScriptedChatClient(FunctionInvocationLayer, BaseChatClient):
    def __init__(self) -> None:
        super().__init__()
        self.queue: list[tuple[str, dict]] = []
        self.results: dict[str, object] = {}
        self._ids = itertools.count(1)

    def _inner_get_response(self, *, messages, stream, options, **kwargs):
        if stream:
            raise NotImplementedError("the scripted client does not stream")

        async def respond() -> ChatResponse:
            for message in messages:
                for content in message.contents:
                    if content.type == "function_result":
                        self.results[content.call_id] = content.result
            if not self.queue:
                return ChatResponse(messages=[Message(role="assistant", contents=["done"])])
            name, arguments = self.queue.pop(0)
            call = Content.from_function_call(
                call_id=f"call-{id(self)}-{next(self._ids)}", name=name, arguments=json.dumps(arguments)
            )
            return ChatResponse(messages=[Message(role="assistant", contents=[call])])

        return respond()


async def call_tool(agent, client: ScriptedChatClient, session, name: str, arguments: dict, approve=True):
    """Run one agent turn that calls `name`. Returns (parsed_result, approval_was_requested)."""
    client.queue.append((name, arguments))
    before = set(client.results)
    response = await agent.run(f"Call {name}.", session=session)
    asked = False
    while response.user_input_requests:
        asked = True
        answers = [r.to_function_approval_response(approve) for r in response.user_input_requests]
        response = await agent.run(Message(role="user", contents=answers), session=session)
    new = [value for key, value in client.results.items() if key not in before]
    if len(new) != 1:
        raise RuntimeError(f"{name}: expected one tool result, got {len(new)}")
    try:
        return json.loads(new[0]), asked
    except (TypeError, ValueError):
        return new[0], asked
