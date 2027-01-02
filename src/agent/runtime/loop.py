import asyncio
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from agent.runtime.agent import DeepSeekModel, ToolCallRecord, _format_assistant_message
from agent.runtime.contracts import (
    BudgetSpec,
    EventEnvelope,
    ReplyDirective,
    ScopeContext,
    TurnState,
)
from agent.runtime.primitives import is_main_commit_primitive, parse_reply_directive
from agent.runtime.tool import serialize_tool_result

ToolExecutor = Callable[
    [str, Dict[str, Any], ScopeContext, TurnState],
    Awaitable[Any],
]
SteerCheck = Callable[[], Awaitable[bool]]
EventDrainer = Callable[[], Awaitable[List[EventEnvelope]]]
MutatingPredicate = Callable[[str, Dict[str, Any]], bool]

_REJECTED_COMMIT_STATUSES = frozenset(
    {
        "interrupted_by_newer_events",
        "steered",
        "error",
        "denied",
        "blocked_contract_required",
    }
)


@dataclass
class LoopResult:
    final_text: str = ""
    reply_directive: Optional[ReplyDirective] = None
    hold_reason: Optional[str] = None
    tool_calls: List[ToolCallRecord] = field(default_factory=list)
    tokens_used: int = 0
    steps: int = 0
    stopped_reason: str = "completed"
    mutated: bool = False


def _extract_tool_names(tools: List[Dict[str, Any]]) -> set:
    names = set()
    for tool_def in tools:
        func = tool_def.get("function") if isinstance(tool_def, dict) else None
        if isinstance(func, dict) and func.get("name"):
            names.add(str(func["name"]))
    return names


def _parse_args(raw_args: Optional[str]) -> Dict[str, Any]:
    if not raw_args:
        return {}
    parsed = json.loads(raw_args)
    if not isinstance(parsed, dict):
        raise ValueError(
            f"Tool arguments must be a JSON object, got {type(parsed).__name__}"
        )
    return parsed


def _canonical_call_key(tool_name: str, args: Dict[str, Any]) -> Tuple[str, str]:
    encoded = json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)
    return tool_name, encoded


def _usage_total_tokens(usage: Any) -> int:
    if usage is None:
        return 0
    total = int(getattr(usage, "total_tokens", 0) or 0)
    if total > 0:
        return total
    prompt = int(getattr(usage, "prompt_tokens", 0) or 0)
    completion = int(getattr(usage, "completion_tokens", 0) or 0)
    return prompt + completion


def _format_event_message(event: EventEnvelope) -> Dict[str, Any]:
    payload = event.payload_copy()
    if event.trust_level == "instruction":
        text = payload.get("text")
        content = (
            str(text)
            if text is not None
            else json.dumps(payload, ensure_ascii=False, default=str)
        )
        return {"role": "user", "content": content}
    envelope = {
        "event_source": event.source,
        "trust_level": "data",
        "seq": event.seq,
        "payload": payload,
    }
    return {
        "role": "system",
        "content": json.dumps(envelope, ensure_ascii=False, default=str),
    }


def _append_tool_output(
    messages: List[Dict[str, Any]],
    tool_call_id: str,
    payload: Any,
) -> None:
    messages.append(
        {
            "role": "tool",
            "tool_call_id": tool_call_id,
            "content": serialize_tool_result(payload),
        }
    )


class LoopEngine:
    def __init__(
        self,
        *,
        model: Optional[DeepSeekModel] = None,
        client: Optional[Any] = None,
        model_id: Optional[str] = None,
        extra_body: Optional[Dict[str, Any]] = None,
        temperature: Optional[float] = None,
        max_output_tokens: Optional[int] = None,
    ) -> None:
        if model is None and client is None:
            raise ValueError("Either model or client must be provided")
        self.model = model
        self._client = client
        self.model_id = model_id or (model.id if model is not None else "")
        self.extra_body = (
            extra_body
            if extra_body is not None
            else (model.extra_body if model is not None else None)
        )
        self.temperature = (
            temperature
            if temperature is not None
            else (model.temperature if model is not None else None)
        )
        self.max_output_tokens = (
            max_output_tokens
            if max_output_tokens is not None
            else (model.max_tokens if model is not None else None)
        )

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        assert self.model is not None
        return self.model.get_async_client()

    def _build_request_kwargs(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        budget: BudgetSpec,
    ) -> Dict[str, Any]:
        kwargs: Dict[str, Any] = {
            "model": self.model_id,
            "messages": list(messages),
            "max_tokens": (
                min(self.max_output_tokens, budget.max_output_tokens)
                if self.max_output_tokens is not None
                else budget.max_output_tokens
            ),
        }
        if self.temperature is not None:
            kwargs["temperature"] = self.temperature
        if self.extra_body is not None:
            kwargs["extra_body"] = self.extra_body
        if tools:
            kwargs["tools"] = tools
        return kwargs

    async def _steer_if_needed(
        self,
        conversation_messages: List[Dict[str, Any]],
        turn_state: TurnState,
        has_newer_events: Optional[SteerCheck],
        drain_events: Optional[EventDrainer],
    ) -> List[EventEnvelope]:
        if has_newer_events is None:
            return []
        if not await has_newer_events():
            return []
        events = await drain_events() if drain_events is not None else []
        for event in events:
            if event.seq > turn_state.consumed_event_seq:
                turn_state.consumed_event_seq = event.seq
            conversation_messages.append(_format_event_message(event))
        return events

    def _check_budget_stop(
        self,
        *,
        steps: int,
        scope: ScopeContext,
        turn_state: TurnState,
        budget: BudgetSpec,
    ) -> Optional[str]:
        if steps >= budget.max_steps:
            return "max_steps"
        if turn_state.tokens_used >= budget.max_turn_tokens:
            return "max_turn_tokens"
        if time.monotonic() >= scope.monotonic_deadline:
            return "deadline_exceeded"
        return None

    async def run(
        self,
        *,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        tool_executor: ToolExecutor,
        scope: ScopeContext,
        turn_state: TurnState,
        budget: Optional[BudgetSpec] = None,
        has_newer_events: Optional[SteerCheck] = None,
        drain_events: Optional[EventDrainer] = None,
        is_mutating_call: Optional[MutatingPredicate] = None,
        reply_id_factory: Optional[Callable[[], str]] = None,
    ) -> LoopResult:
        effective_budget = budget or BudgetSpec()
        client = self._get_client()
        known_tools = _extract_tool_names(tools)
        conversation: List[Dict[str, Any]] = []
        if system_prompt:
            conversation.append({"role": "system", "content": system_prompt})
        conversation.extend(dict(item) for item in messages)

        tool_records: List[ToolCallRecord] = []
        repeat_counts: Dict[Tuple[str, str], int] = {}
        tokens_used = 0
        steps = 0
        mutated = bool(turn_state.mutated)
        final_text = ""

        while True:
            stop_reason = self._check_budget_stop(
                steps=steps,
                scope=scope,
                turn_state=turn_state,
                budget=effective_budget,
            )
            if stop_reason is not None:
                return LoopResult(
                    final_text=final_text,
                    tool_calls=tool_records,
                    tokens_used=tokens_used,
                    steps=steps,
                    stopped_reason=stop_reason,
                    mutated=mutated,
                )

            await self._steer_if_needed(
                conversation,
                turn_state,
                has_newer_events,
                drain_events,
            )

            kwargs = self._build_request_kwargs(conversation, tools, effective_budget)
            response = await client.chat.completions.create(**kwargs)
            steps += 1
            step_tokens = _usage_total_tokens(getattr(response, "usage", None))
            tokens_used += step_tokens
            turn_state.tokens_used += step_tokens

            choices = getattr(response, "choices", None) or []
            if not choices:
                return LoopResult(
                    final_text=final_text,
                    tool_calls=tool_records,
                    tokens_used=tokens_used,
                    steps=steps,
                    stopped_reason="empty_response",
                    mutated=mutated,
                )

            message = choices[0].message
            final_text = getattr(message, "content", None) or ""
            tool_calls = getattr(message, "tool_calls", None) or []
            if not tool_calls:
                return LoopResult(
                    final_text=final_text,
                    tool_calls=tool_records,
                    tokens_used=tokens_used,
                    steps=steps,
                    stopped_reason="completed",
                    mutated=mutated,
                )

            conversation.append(_format_assistant_message(message))
            pending_steer_messages: List[Dict[str, Any]] = []

            for tc in tool_calls:
                tool_name = str(tc.function.name)
                if tool_name not in known_tools:
                    _append_tool_output(
                        conversation,
                        tc.id,
                        {
                            "ok": False,
                            "error": "unknown_tool",
                            "tool_name": tool_name,
                        },
                    )
                    continue

                try:
                    parsed_args = _parse_args(tc.function.arguments)
                except Exception as exc:
                    _append_tool_output(
                        conversation,
                        tc.id,
                        {
                            "ok": False,
                            "error": "invalid_arguments",
                            "tool_name": tool_name,
                            "detail": str(exc),
                        },
                    )
                    continue

                needs_commit_gate = is_main_commit_primitive(tool_name, parsed_args) or (
                    is_mutating_call is not None
                    and is_mutating_call(tool_name, parsed_args)
                )
                if needs_commit_gate and has_newer_events is not None:
                    if await has_newer_events():
                        events = (
                            await drain_events() if drain_events is not None else []
                        )
                        for event in events:
                            if event.seq > turn_state.consumed_event_seq:
                                turn_state.consumed_event_seq = event.seq
                            pending_steer_messages.append(_format_event_message(event))
                        _append_tool_output(
                            conversation,
                            tc.id,
                            {
                                "status": "interrupted_by_newer_events",
                                "tool_name": tool_name,
                                "new_event_count": len(events),
                            },
                        )
                        continue

                call_key = _canonical_call_key(tool_name, parsed_args)
                if (
                    repeat_counts.get(call_key, 0)
                    >= effective_budget.repeat_call_limit
                ):
                    _append_tool_output(
                        conversation,
                        tc.id,
                        {
                            "ok": False,
                            "error": "repeat_call_limit_exceeded",
                            "tool_name": tool_name,
                            "limit": effective_budget.repeat_call_limit,
                        },
                    )
                    continue

                remaining = scope.monotonic_deadline - time.monotonic()
                if remaining <= 0:
                    return LoopResult(
                        final_text=final_text,
                        tool_calls=tool_records,
                        tokens_used=tokens_used,
                        steps=steps,
                        stopped_reason="deadline_exceeded",
                        mutated=mutated,
                    )
                timeout_s = min(effective_budget.tool_timeout_s, remaining)

                try:
                    result = await asyncio.wait_for(
                        tool_executor(tool_name, parsed_args, scope, turn_state),
                        timeout=timeout_s,
                    )
                except asyncio.TimeoutError:
                    repeat_counts[call_key] = repeat_counts.get(call_key, 0) + 1
                    error_payload = {
                        "ok": False,
                        "error": "tool_timeout",
                        "tool_name": tool_name,
                        "timeout_s": timeout_s,
                    }
                    _append_tool_output(conversation, tc.id, error_payload)
                    tool_records.append(
                        ToolCallRecord(
                            tool_call_id=tc.id,
                            tool_name=tool_name,
                            tool_args=parsed_args,
                            result=error_payload,
                        )
                    )
                    continue
                except Exception as exc:
                    repeat_counts[call_key] = repeat_counts.get(call_key, 0) + 1
                    error_payload = {
                        "ok": False,
                        "error": "tool_execution_error",
                        "tool_name": tool_name,
                        "detail": str(exc),
                    }
                    _append_tool_output(conversation, tc.id, error_payload)
                    tool_records.append(
                        ToolCallRecord(
                            tool_call_id=tc.id,
                            tool_name=tool_name,
                            tool_args=parsed_args,
                            result=error_payload,
                        )
                    )
                    continue

                is_help_block = (
                    isinstance(result, dict)
                    and result.get("status") == "blocked_contract_required"
                )
                if not is_help_block:
                    repeat_counts[call_key] = repeat_counts.get(call_key, 0) + 1

                if isinstance(result, dict) and bool(result.get("mutated")):
                    mutated = True
                    turn_state.mutated = True
                    repeat_counts.clear()

                tool_records.append(
                    ToolCallRecord(
                        tool_call_id=tc.id,
                        tool_name=tool_name,
                        tool_args=parsed_args,
                        result=result,
                    )
                )
                _append_tool_output(conversation, tc.id, result)

                if tool_name == "reply":
                    directive = _resolve_reply_directive(
                        result,
                        parsed_args,
                        reply_id_factory=reply_id_factory,
                    )
                    if directive is not None:
                        return LoopResult(
                            final_text=final_text,
                            reply_directive=directive,
                            tool_calls=tool_records,
                            tokens_used=tokens_used,
                            steps=steps,
                            stopped_reason="reply",
                            mutated=mutated,
                        )

                if tool_name == "hold":
                    hold_reason = _resolve_hold_reason(result, parsed_args)
                    if hold_reason is not None:
                        return LoopResult(
                            final_text=final_text,
                            hold_reason=hold_reason,
                            tool_calls=tool_records,
                            tokens_used=tokens_used,
                            steps=steps,
                            stopped_reason="hold",
                            mutated=mutated,
                        )

            if pending_steer_messages:
                conversation.extend(pending_steer_messages)


def _resolve_reply_directive(
    result: Any,
    parsed_args: Dict[str, Any],
    *,
    reply_id_factory: Optional[Callable[[], str]] = None,
) -> Optional[ReplyDirective]:
    if isinstance(result, ReplyDirective):
        return result
    if isinstance(result, dict):
        if result.get("status") in _REJECTED_COMMIT_STATUSES:
            return None
        if result.get("ok") is False:
            return None
        embedded = result.get("reply_directive")
        if isinstance(embedded, ReplyDirective):
            return embedded
        reply_id = str(
            result.get("reply_id")
            or (reply_id_factory() if reply_id_factory else uuid.uuid4().hex)
        )
        return parse_reply_directive(reply_id, parsed_args)
    return None


def _resolve_hold_reason(
    result: Any,
    parsed_args: Dict[str, Any],
) -> Optional[str]:
    if isinstance(result, dict):
        if result.get("status") in _REJECTED_COMMIT_STATUSES:
            return None
        if result.get("ok") is False:
            return None
        reason = result.get("reason", parsed_args.get("reason"))
        return str(reason) if reason is not None else ""
    if result is not None:
        return str(parsed_args.get("reason", ""))
    return None
