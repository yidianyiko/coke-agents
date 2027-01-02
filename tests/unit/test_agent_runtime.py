import json
from types import SimpleNamespace
from typing import Literal, Optional

import pytest
from pydantic import BaseModel

from agent.runtime import Agent, DeepSeekModel, RunChunk, ToolSpec, tool
from agent.runtime.tool import build_args_schema, runtime_injected_params


class _SampleSchema(BaseModel):
    answer: str
    score: int


def _make_usage(
    prompt_tokens: int = 10,
    completion_tokens: int = 5,
    total_tokens: int = 15,
    cached_tokens: int = 0,
    reasoning_tokens: int = 0,
):
    return SimpleNamespace(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        prompt_tokens_details=SimpleNamespace(cached_tokens=cached_tokens),
        completion_tokens_details=SimpleNamespace(reasoning_tokens=reasoning_tokens),
    )


def _make_response(content: str = "", tool_calls=None, usage=None):
    message = SimpleNamespace(content=content, tool_calls=tool_calls or [])
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message)],
        usage=usage,
    )


def _make_tool_call(call_id: str, name: str, arguments: dict):
    return SimpleNamespace(
        id=call_id,
        function=SimpleNamespace(
            name=name,
            arguments=json.dumps(arguments, ensure_ascii=False),
        ),
    )


class _FakeAsyncCompletions:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        item = self._responses.pop(0)
        if kwargs.get("stream"):
            async def _gen():
                for text in item:
                    yield SimpleNamespace(
                        choices=[
                            SimpleNamespace(delta=SimpleNamespace(content=text))
                        ]
                    )

            return _gen()
        return item


class _FakeSyncCompletions:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self._responses.pop(0)


def _make_async_model(responses, **kwargs):
    completions = _FakeAsyncCompletions(responses)
    model = DeepSeekModel(id="deepseek-v4-flash", api_key="test-key", **kwargs)
    model._async_client = SimpleNamespace(
        chat=SimpleNamespace(completions=completions)
    )
    return model, completions


def _make_sync_model(responses, **kwargs):
    completions = _FakeSyncCompletions(responses)
    model = DeepSeekModel(id="deepseek-v4-flash", api_key="test-key", **kwargs)
    model._sync_client = SimpleNamespace(
        chat=SimpleNamespace(completions=completions)
    )
    return model, completions


def test_tool_decorator_builds_spec_and_preserves_entrypoint():
    @tool(description="Add two numbers", stop_after_tool_call=True)
    def add(a: int, b: int, label: Optional[str] = None) -> dict:
        return {"sum": a + b, "label": label}

    assert isinstance(add, ToolSpec)
    assert add.name == "add"
    assert add.description == "Add two numbers"
    assert add.stop_after_tool_call is True
    assert add.entrypoint(2, 3) == {"sum": 5, "label": None}
    assert add(4, 5, label="ok") == {"sum": 9, "label": "ok"}

    openai_tool = add.to_openai_tool()
    assert openai_tool["type"] == "function"
    assert openai_tool["function"]["name"] == "add"
    params = openai_tool["function"]["parameters"]
    assert params["required"] == ["a", "b"]
    assert "label" in params["properties"]


def test_tool_decorator_handles_literal_and_bare_usage():
    @tool
    def pick(mode: Literal["fast", "smart"] = "fast") -> str:
        """Pick mode."""
        return mode

    assert isinstance(pick, ToolSpec)
    assert pick.description == "Pick mode."
    assert pick() == "fast"
    mode_schema = pick.parameters["properties"]["mode"]
    assert mode_schema["enum"] == ["fast", "smart"]
    assert mode_schema["default"] == "fast"


def test_deepseek_model_requires_api_key_lazily(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    model = DeepSeekModel(id="deepseek-v4-flash")
    with pytest.raises(ValueError, match="DEEPSEEK_API_KEY"):
        model.get_async_client()


async def test_agent_arun_returns_validated_schema_and_metrics():
    model, completions = _make_async_model(
        [
            _make_response(
                content='```json\n{"answer": "ok", "score": 7}\n```',
                usage=_make_usage(
                    prompt_tokens=100,
                    completion_tokens=20,
                    total_tokens=120,
                    cached_tokens=64,
                    reasoning_tokens=8,
                ),
            )
        ],
        max_tokens=1024,
        extra_body={"thinking": {"type": "disabled"}},
    )
    agent = Agent(
        name="SchemaAgent",
        model=model,
        instructions="Return JSON.",
        output_schema=_SampleSchema,
        use_json_mode=True,
    )

    result = await agent.arun(input="hello", session_state={})

    assert isinstance(result.content, _SampleSchema)
    assert result.content.answer == "ok"
    assert result.content.score == 7
    assert result.metrics.input_tokens == 100
    assert result.metrics.output_tokens == 20
    assert result.metrics.total_tokens == 120
    assert result.metrics.cache_read_tokens == 64
    assert result.metrics.reasoning_tokens == 8
    assert result.metrics.duration >= 0.0
    assert completions.calls[0]["response_format"] == {"type": "json_object"}
    assert completions.calls[0]["extra_body"] == {"thinking": {"type": "disabled"}}
    system_msg = completions.calls[0]["messages"][0]["content"]
    assert "json" in system_msg.lower()
    assert "answer" in system_msg
    assert "score" in system_msg


async def test_agent_arun_executes_tool_and_stops_when_flagged():
    captured = []

    @tool(description="Set zone", stop_after_tool_call=True)
    def set_zone(timezone: str) -> dict:
        captured.append(timezone)
        return {"ok": True, "timezone": timezone}

    model, completions = _make_async_model(
        [
            _make_response(
                tool_calls=[
                    _make_tool_call("call_1", "set_zone", {"timezone": "Europe/Berlin"})
                ],
                usage=_make_usage(10, 5, 15),
            )
        ]
    )
    agent = Agent(
        name="ZoneAgent",
        model=model,
        tools=[set_zone],
        tool_call_limit=1,
    )

    result = await agent.arun(input="I am in Berlin")

    assert captured == ["Europe/Berlin"]
    assert len(completions.calls) == 1
    assert len(result.tools) == 1
    assert result.tools[0].tool_name == "set_zone"
    assert json.loads(result.content) == {"ok": True, "timezone": "Europe/Berlin"}


async def test_agent_arun_loops_back_when_tool_continues():
    @tool(description="Lookup value")
    def lookup(key: str) -> dict:
        return {"value": f"v:{key}"}

    model, completions = _make_async_model(
        [
            _make_response(
                tool_calls=[_make_tool_call("call_1", "lookup", {"key": "k1"})],
                usage=_make_usage(10, 4, 14),
            ),
            _make_response(
                content="Found v:k1",
                usage=_make_usage(20, 6, 26),
            ),
        ]
    )
    agent = Agent(
        name="LoopAgent",
        model=model,
        tools=[lookup],
        tool_call_limit=1,
    )

    result = await agent.arun(input="find k1")

    assert result.content == "Found v:k1"
    assert len(completions.calls) == 2
    assert "tools" in completions.calls[0]
    assert "tools" not in completions.calls[1]
    assert result.metrics.total_tokens == 40
    assert completions.calls[1]["messages"][-1]["role"] == "tool"


async def test_agent_arun_handles_unknown_tool_gracefully():
    @tool(description="Noop")
    def noop() -> str:
        return "ok"

    model, completions = _make_async_model(
        [
            _make_response(
                tool_calls=[_make_tool_call("call_1", "missing_tool", {})],
            ),
            _make_response(content="Could not run missing tool."),
        ]
    )
    agent = Agent(name="SafeAgent", model=model, tools=[noop], tool_call_limit=2)

    result = await agent.arun(input="do something")

    assert result.content == "Could not run missing tool."
    assert len(result.tools) == 0
    tool_msg = completions.calls[1]["messages"][-1]
    assert "unknown_tool:missing_tool" in tool_msg["content"]


async def test_agent_arun_returns_text_when_no_tool_called():
    @tool(description="Set zone", stop_after_tool_call=True)
    def set_zone(timezone: str) -> dict:
        return {"ok": True, "timezone": timezone}

    model, _ = _make_async_model(
        [_make_response(content="Which city are you in?", usage=_make_usage(8, 6, 14))]
    )
    agent = Agent(name="ZoneAgent", model=model, tools=[set_zone], tool_call_limit=1)

    result = await agent.arun(input="I am in the US")

    assert result.content == "Which city are you in?"
    assert result.tools == []


async def test_agent_arun_stream_yields_chunks():
    model, completions = _make_async_model([["[TEXT]hi", " there[/TEXT]"]])
    agent = Agent(
        name="ChatAgent",
        model=model,
        use_json_mode=True,
    )

    chunks = [
        chunk async for chunk in agent.arun(input="hi", session_state={}, stream=True)
    ]

    assert chunks == [RunChunk(content="[TEXT]hi"), RunChunk(content=" there[/TEXT]")]
    assert completions.calls[0]["stream"] is True
    assert completions.calls[0]["response_format"] == {"type": "json_object"}
    assert "json" in completions.calls[0]["messages"][0]["content"].lower()


def test_agent_run_sync_returns_content_and_metrics():
    model, _ = _make_sync_model(
        [_make_response(content="compressed summary", usage=_make_usage(30, 10, 40))]
    )
    agent = Agent(name="CompressAgent", model=model)

    result = agent.run("summarize this")

    assert result.content == "compressed summary"
    assert result.metrics.total_tokens == 40
    assert result.metrics.duration >= 0.0


async def test_agent_arun_separates_tool_calling_and_json_schema_modes():
    @tool(description="Lookup value")
    def lookup(key: str) -> dict:
        return {"value": f"v:{key}"}

    model, completions = _make_async_model(
        [
            _make_response(
                tool_calls=[_make_tool_call("call_1", "lookup", {"key": "k1"})],
                usage=_make_usage(10, 4, 14),
            ),
            _make_response(
                content='{"answer": "v:k1", "score": 9}',
                usage=_make_usage(20, 6, 26),
            ),
        ]
    )
    agent = Agent(
        name="MixedModeAgent",
        model=model,
        tools=[lookup],
        tool_call_limit=1,
        output_schema=_SampleSchema,
        use_json_mode=True,
    )

    result = await agent.arun(input="find k1")

    assert isinstance(result.content, _SampleSchema)
    assert result.content.answer == "v:k1"
    assert result.content.score == 9
    assert len(completions.calls) == 2

    first_call = completions.calls[0]
    assert "tools" in first_call
    assert "response_format" not in first_call

    second_call = completions.calls[1]
    assert "tools" not in second_call
    assert second_call["response_format"] == {"type": "json_object"}
    system_msg = second_call["messages"][0]["content"]
    assert "json" in system_msg.lower()
    assert "answer" in system_msg
    assert "score" in system_msg


def test_agent_run_sync_executes_tool_and_separates_modes():
    @tool(description="Lookup value")
    def lookup(key: str) -> dict:
        return {"value": f"sync:{key}"}

    model, completions = _make_sync_model(
        [
            _make_response(
                tool_calls=[_make_tool_call("call_1", "lookup", {"key": "a"})],
                usage=_make_usage(5, 3, 8),
            ),
            _make_response(
                content='{"answer": "sync:a", "score": 3}',
                usage=_make_usage(12, 4, 16),
            ),
        ]
    )
    agent = Agent(
        name="SyncLoopAgent",
        model=model,
        tools=[lookup],
        tool_call_limit=1,
        output_schema=_SampleSchema,
        use_json_mode=True,
    )

    result = agent.run("find a")

    assert isinstance(result.content, _SampleSchema)
    assert result.content.answer == "sync:a"
    assert result.content.score == 3
    assert len(result.tools) == 1
    assert "tools" in completions.calls[0]
    assert "response_format" not in completions.calls[0]
    assert "tools" not in completions.calls[1]
    assert completions.calls[1]["response_format"] == {"type": "json_object"}


def test_agent_run_sync_handles_unknown_and_invalid_tool_args():
    @tool(description="Add")
    def add(a: int, b: int) -> int:
        return a + b

    model, completions = _make_sync_model(
        [
            _make_response(
                tool_calls=[
                    _make_tool_call("c1", "missing", {}),
                    SimpleNamespace(
                        id="c2",
                        function=SimpleNamespace(name="add", arguments="{bad json"),
                    ),
                ],
            ),
            _make_response(content="recovered"),
        ]
    )
    agent = Agent(name="SyncSafeAgent", model=model, tools=[add], tool_call_limit=2)

    result = agent.run("go")

    assert result.content == "recovered"
    tool_msgs = [
        m for m in completions.calls[1]["messages"] if m.get("role") == "tool"
    ]
    assert len(tool_msgs) == 2
    assert "unknown_tool:missing" in tool_msgs[0]["content"]
    assert '"ok": false' in tool_msgs[1]["content"].lower()


def test_build_args_schema_omits_runtime_injected_params_for_sync_and_async():
    def sync_handler(
        title: str,
        scope: object,
        turn_state: object,
        count: int = 1,
    ) -> dict:
        return {"title": title, "count": count}

    async def async_handler(
        query: str,
        scope: object,
        turn_state: object,
        limit: Optional[int] = None,
    ) -> dict:
        return {"query": query, "limit": limit}

    sync_schema = build_args_schema(sync_handler)
    assert set(sync_schema["properties"]) == {"title", "count"}
    assert sync_schema["required"] == ["title"]
    assert sync_schema["properties"]["count"]["default"] == 1
    assert runtime_injected_params(sync_handler) == ("scope", "turn_state")

    async_schema = build_args_schema(async_handler)
    assert set(async_schema["properties"]) == {"query", "limit"}
    assert async_schema["required"] == ["query"]
    assert runtime_injected_params(async_handler) == ("scope", "turn_state")

    full_schema = build_args_schema(sync_handler, exclude_params=())
    assert set(full_schema["properties"]) == {"title", "scope", "turn_state", "count"}
