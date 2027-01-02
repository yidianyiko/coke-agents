import inspect
import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Coroutine, Dict, List, Optional, Tuple, Union

from openai import AsyncOpenAI, OpenAI

from agent.runtime.tool import ToolSpec, ensure_tool_spec, serialize_tool_result

_CODE_FENCE_RE = re.compile(
    r"^\s*```(?:json)?\s*(.*?)\s*```\s*$",
    re.DOTALL | re.IGNORECASE,
)


@dataclass
class RunMetrics:
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    duration: float = 0.0
    cache_read_tokens: int = 0
    reasoning_tokens: int = 0

    def add_usage(self, usage: Any) -> None:
        if usage is None:
            return
        self.input_tokens += int(getattr(usage, "prompt_tokens", 0) or 0)
        self.output_tokens += int(getattr(usage, "completion_tokens", 0) or 0)
        self.total_tokens += int(getattr(usage, "total_tokens", 0) or 0)

        prompt_details = getattr(usage, "prompt_tokens_details", None)
        if prompt_details is not None:
            self.cache_read_tokens += int(
                getattr(prompt_details, "cached_tokens", 0) or 0
            )

        completion_details = getattr(usage, "completion_tokens_details", None)
        if completion_details is not None:
            self.reasoning_tokens += int(
                getattr(completion_details, "reasoning_tokens", 0) or 0
            )


@dataclass
class ToolCallRecord:
    tool_call_id: str
    tool_name: str
    tool_args: Dict[str, Any]
    result: Any


@dataclass
class RunOutput:
    content: Any = None
    metrics: RunMetrics = field(default_factory=RunMetrics)
    tools: List[ToolCallRecord] = field(default_factory=list)


@dataclass
class RunChunk:
    content: str = ""


@dataclass
class _LoopState:
    messages: List[Dict[str, Any]]
    start_time: float
    metrics: RunMetrics = field(default_factory=RunMetrics)
    tool_records: List[ToolCallRecord] = field(default_factory=list)
    last_content: str = ""
    calls_executed: int = 0


class DeepSeekModel:
    def __init__(
        self,
        id: str,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        max_retries: int = 2,
        max_tokens: Optional[int] = None,
        extra_body: Optional[Dict[str, Any]] = None,
        temperature: Optional[float] = None,
    ) -> None:
        self.id = id
        self.base_url = base_url
        self.api_key = api_key
        self.max_retries = max_retries
        self.max_tokens = max_tokens
        self.extra_body = extra_body
        self.temperature = temperature
        self._sync_client: Optional[OpenAI] = None
        self._async_client: Optional[AsyncOpenAI] = None

    def _resolve_api_key(self) -> str:
        key = self.api_key or os.getenv("DEEPSEEK_API_KEY", "")
        if not key:
            raise ValueError("DEEPSEEK_API_KEY is not configured")
        return key

    def get_sync_client(self) -> OpenAI:
        if self._sync_client is None:
            kwargs: Dict[str, Any] = {
                "api_key": self._resolve_api_key(),
                "max_retries": self.max_retries,
            }
            if self.base_url:
                kwargs["base_url"] = self.base_url
            self._sync_client = OpenAI(**kwargs)
        return self._sync_client

    def get_async_client(self) -> AsyncOpenAI:
        if self._async_client is None:
            kwargs: Dict[str, Any] = {
                "api_key": self._resolve_api_key(),
                "max_retries": self.max_retries,
            }
            if self.base_url:
                kwargs["base_url"] = self.base_url
            self._async_client = AsyncOpenAI(**kwargs)
        return self._async_client


def _strip_code_fence(text: str) -> str:
    match = _CODE_FENCE_RE.match(text)
    if match:
        return match.group(1).strip()
    return text.strip()


def _parse_json_payload(text: str) -> Any:
    cleaned = _strip_code_fence(text)
    return json.loads(cleaned)


def _coerce_output_content(
    raw_content: str,
    output_schema: Optional[Any],
    use_json_mode: bool,
) -> Any:
    if output_schema is None:
        return raw_content
    if not raw_content:
        return None
    try:
        parsed = _parse_json_payload(raw_content)
    except Exception:
        if use_json_mode:
            return raw_content
        return raw_content
    if hasattr(output_schema, "model_validate"):
        try:
            return output_schema.model_validate(parsed)
        except Exception:
            return parsed
    return parsed


def _parse_tool_arguments(raw_args: Optional[str]) -> Dict[str, Any]:
    if not raw_args:
        return {}
    parsed = json.loads(raw_args)
    if isinstance(parsed, dict):
        return parsed
    raise ValueError(
        f"Tool arguments must be a JSON object, got {type(parsed).__name__}"
    )


def _extract_instructions(instructions: Any) -> str:
    if instructions is None:
        return ""
    if callable(instructions):
        result = instructions()
        return str(result) if result else ""
    if isinstance(instructions, list):
        return "\n".join(str(item) for item in instructions if item)
    return str(instructions)


def _build_schema_instruction(output_schema: Optional[Any]) -> str:
    if output_schema is None:
        return ""
    if hasattr(output_schema, "model_json_schema"):
        schema_json = json.dumps(
            output_schema.model_json_schema(),
            ensure_ascii=False,
        )
        return (
            "Respond strictly with a valid JSON object matching this JSON schema. "
            "Do not include markdown code fences or extra commentary.\n"
            f"{schema_json}"
        )
    return "Respond strictly with a valid JSON object."


def _ensure_json_word(messages: List[Dict[str, Any]]) -> None:
    if any("json" in str(m.get("content", "")).lower() for m in messages):
        return
    if messages and messages[0]["role"] == "system":
        messages[0]["content"] = (
            f"{messages[0]['content']}\n\nRespond with a valid JSON object."
        )
    else:
        messages.insert(
            0,
            {"role": "system", "content": "Respond with a valid JSON object."},
        )


def _inject_json_schema_instructions(
    messages: List[Dict[str, Any]],
    output_schema: Optional[Any],
) -> List[Dict[str, Any]]:
    copied = [dict(message) for message in messages]
    schema_instruction = _build_schema_instruction(output_schema)
    if schema_instruction:
        if copied and copied[0]["role"] == "system":
            if schema_instruction not in str(copied[0].get("content", "")):
                copied[0]["content"] = (
                    f"{copied[0]['content']}\n\n{schema_instruction}"
                )
        else:
            copied.insert(0, {"role": "system", "content": schema_instruction})
    _ensure_json_word(copied)
    return copied


def _format_assistant_message(message: Any) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "role": "assistant",
        "content": getattr(message, "content", None) or "",
    }
    tool_calls = getattr(message, "tool_calls", None)
    if tool_calls:
        payload["tool_calls"] = [
            {
                "id": tc.id,
                "type": "function",
                "function": {
                    "name": tc.function.name,
                    "arguments": tc.function.arguments or "{}",
                },
            }
            for tc in tool_calls
        ]
    return payload


class Agent:
    def __init__(
        self,
        *,
        id: Optional[str] = None,
        name: Optional[str] = None,
        model: DeepSeekModel,
        description: Optional[str] = None,
        tools: Optional[List[Any]] = None,
        tool_call_limit: Optional[int] = None,
        instructions: Optional[Any] = None,
        output_schema: Optional[Any] = None,
        use_json_mode: bool = False,
        markdown: bool = False,
        num_history_messages: Optional[int] = None,
        compress_tool_results: bool = False,
        max_tool_calls_from_history: Optional[int] = None,
    ) -> None:
        self.id = id
        self.name = name
        self.model = model
        self.description = description
        self.tools: List[ToolSpec] = [ensure_tool_spec(item) for item in (tools or [])]
        self._tool_map: Dict[str, ToolSpec] = {spec.name: spec for spec in self.tools}
        self.tool_call_limit = tool_call_limit
        self.instructions = instructions
        self.output_schema = output_schema
        self.use_json_mode = use_json_mode
        self.markdown = markdown
        self.num_history_messages = num_history_messages
        self.compress_tool_results = compress_tool_results
        self.max_tool_calls_from_history = max_tool_calls_from_history

    def _wants_json_mode(self) -> bool:
        return bool(self.use_json_mode or self.output_schema is not None)

    def _build_messages(
        self,
        input_text: str,
        *,
        inject_json_schema: bool = False,
    ) -> List[Dict[str, Any]]:
        messages: List[Dict[str, Any]] = []
        system_text = _extract_instructions(self.instructions)
        if system_text:
            messages.append({"role": "system", "content": system_text})
        messages.append({"role": "user", "content": input_text})
        if inject_json_schema and self._wants_json_mode():
            return _inject_json_schema_instructions(messages, self.output_schema)
        return messages

    def _build_request_kwargs(
        self,
        messages: List[Dict[str, Any]],
        *,
        stream: bool = False,
        include_tools: bool = True,
    ) -> Dict[str, Any]:
        use_tools = bool(include_tools and self.tools and not stream)
        use_json_response = (not use_tools) and self._wants_json_mode()
        request_messages = (
            _inject_json_schema_instructions(messages, self.output_schema)
            if use_json_response
            else messages
        )
        kwargs: Dict[str, Any] = {
            "model": self.model.id,
            "messages": request_messages,
        }
        if self.model.max_tokens is not None:
            kwargs["max_tokens"] = self.model.max_tokens
        if self.model.temperature is not None:
            kwargs["temperature"] = self.model.temperature
        if self.model.extra_body is not None:
            kwargs["extra_body"] = self.model.extra_body
        if use_tools:
            kwargs["tools"] = [spec.to_openai_tool() for spec in self.tools]
        elif use_json_response:
            kwargs["response_format"] = {"type": "json_object"}
        if stream:
            kwargs["stream"] = True
        return kwargs

    async def _invoke_tool_async(self, spec: ToolSpec, args: Dict[str, Any]) -> Any:
        result = spec.entrypoint(**args)
        if inspect.isawaitable(result):
            return await result
        return result

    def _invoke_tool_sync(self, spec: ToolSpec, args: Dict[str, Any]) -> Any:
        return spec.entrypoint(**args)

    def _max_rounds(self) -> int:
        if not self.tools:
            return 1
        if self.tool_call_limit is not None and self.tool_call_limit > 0:
            return self.tool_call_limit + 1
        return 8

    def _limit_reached(self, state: _LoopState) -> bool:
        return (
            self.tool_call_limit is not None
            and state.calls_executed >= self.tool_call_limit
        )

    def _finish(
        self,
        state: _LoopState,
        *,
        override_content: Optional[Any] = None,
    ) -> RunOutput:
        state.metrics.duration = time.monotonic() - state.start_time
        if override_content is not None:
            content = override_content
        else:
            content = _coerce_output_content(
                state.last_content,
                self.output_schema,
                self.use_json_mode,
            )
        return RunOutput(
            content=content,
            metrics=state.metrics,
            tools=state.tool_records,
        )

    def _step_request(
        self,
        state: _LoopState,
    ) -> Tuple[bool, Dict[str, Any]]:
        include_tools = bool(self.tools) and not self._limit_reached(state)
        kwargs = self._build_request_kwargs(
            state.messages,
            stream=False,
            include_tools=include_tools,
        )
        return include_tools, kwargs

    def _consume_response(
        self,
        state: _LoopState,
        response: Any,
        include_tools: bool,
    ) -> Tuple[bool, Optional[RunOutput], List[Any]]:
        state.metrics.add_usage(getattr(response, "usage", None))
        choices = getattr(response, "choices", None) or []
        if not choices:
            return True, self._finish(state), []
        message = choices[0].message
        state.last_content = getattr(message, "content", None) or ""
        tool_calls = getattr(message, "tool_calls", None) or []
        if not tool_calls or not include_tools:
            return True, self._finish(state), []
        state.messages.append(_format_assistant_message(message))
        return False, None, list(tool_calls)

    def _prepare_tool_call(
        self,
        state: _LoopState,
        tc: Any,
    ) -> Tuple[Optional[ToolSpec], Dict[str, Any], Optional[Dict[str, Any]]]:
        if self._limit_reached(state):
            return None, {}, {"ok": False, "error": "tool_call_limit_reached"}
        tool_name = tc.function.name
        spec = self._tool_map.get(tool_name)
        if spec is None:
            return None, {}, {"ok": False, "error": f"unknown_tool:{tool_name}"}
        try:
            parsed_args = _parse_tool_arguments(tc.function.arguments)
        except Exception as exc:
            return spec, {}, {"ok": False, "error": str(exc)}
        return spec, parsed_args, None

    def _append_tool_message(
        self,
        state: _LoopState,
        tool_call_id: str,
        result: Any,
    ) -> str:
        result_text = serialize_tool_result(result)
        state.messages.append(
            {
                "role": "tool",
                "tool_call_id": tool_call_id,
                "content": result_text,
            }
        )
        return result_text

    def _record_execution(
        self,
        state: _LoopState,
        tc: Any,
        spec: ToolSpec,
        parsed_args: Dict[str, Any],
        result: Any,
    ) -> Tuple[str, bool]:
        state.calls_executed += 1
        result_text = self._append_tool_message(state, tc.id, result)
        state.tool_records.append(
            ToolCallRecord(
                tool_call_id=tc.id,
                tool_name=spec.name,
                tool_args=parsed_args,
                result=result,
            )
        )
        return result_text, spec.stop_after_tool_call

    def arun(
        self,
        input: str,
        session_state: Optional[Dict[str, Any]] = None,
        stream: bool = False,
    ) -> Union[Coroutine[Any, Any, RunOutput], AsyncIterator[RunChunk]]:
        del session_state
        if stream:
            return self._arun_stream(input)
        return self._arun_once(input)

    async def _arun_stream(self, input_text: str) -> AsyncIterator[RunChunk]:
        client = self.model.get_async_client()
        messages = self._build_messages(
            input_text,
            inject_json_schema=self._wants_json_mode(),
        )
        kwargs = self._build_request_kwargs(
            messages,
            stream=True,
            include_tools=False,
        )
        stream_resp = await client.chat.completions.create(**kwargs)
        async for event in stream_resp:
            choices = getattr(event, "choices", None) or []
            if not choices:
                continue
            delta = getattr(choices[0], "delta", None)
            text = getattr(delta, "content", None) if delta is not None else None
            if text:
                yield RunChunk(content=text)

    async def _arun_once(self, input_text: str) -> RunOutput:
        client = self.model.get_async_client()
        state = _LoopState(
            messages=self._build_messages(input_text),
            start_time=time.monotonic(),
        )

        for _ in range(self._max_rounds()):
            include_tools, kwargs = self._step_request(state)
            response = await client.chat.completions.create(**kwargs)
            done, output, tool_calls = self._consume_response(
                state, response, include_tools
            )
            if done:
                return output if output is not None else self._finish(state)

            for tc in tool_calls:
                spec, parsed_args, immediate_error = self._prepare_tool_call(state, tc)
                if spec is None:
                    self._append_tool_message(state, tc.id, immediate_error)
                    continue
                if immediate_error is not None:
                    result_text, stop_now = self._record_execution(
                        state, tc, spec, parsed_args, immediate_error
                    )
                else:
                    try:
                        result = await self._invoke_tool_async(spec, parsed_args)
                    except Exception as exc:
                        result = {"ok": False, "error": str(exc)}
                    result_text, stop_now = self._record_execution(
                        state, tc, spec, parsed_args, result
                    )
                if stop_now:
                    return self._finish(state, override_content=result_text)

        return self._finish(state)

    def run(
        self,
        input: str,
        session_state: Optional[Dict[str, Any]] = None,
    ) -> RunOutput:
        del session_state
        client = self.model.get_sync_client()
        state = _LoopState(
            messages=self._build_messages(input),
            start_time=time.monotonic(),
        )

        for _ in range(self._max_rounds()):
            include_tools, kwargs = self._step_request(state)
            response = client.chat.completions.create(**kwargs)
            done, output, tool_calls = self._consume_response(
                state, response, include_tools
            )
            if done:
                return output if output is not None else self._finish(state)

            for tc in tool_calls:
                spec, parsed_args, immediate_error = self._prepare_tool_call(state, tc)
                if spec is None:
                    self._append_tool_message(state, tc.id, immediate_error)
                    continue
                if immediate_error is not None:
                    result_text, stop_now = self._record_execution(
                        state, tc, spec, parsed_args, immediate_error
                    )
                else:
                    try:
                        result = self._invoke_tool_sync(spec, parsed_args)
                    except Exception as exc:
                        result = {"ok": False, "error": str(exc)}
                    result_text, stop_now = self._record_execution(
                        state, tc, spec, parsed_args, result
                    )
                if stop_now:
                    return self._finish(state, override_content=result_text)

        return self._finish(state)
