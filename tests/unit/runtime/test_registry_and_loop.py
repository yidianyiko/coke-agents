import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from agent.runtime.contracts import (
    ACTION_CLASS_READ,
    ACTION_CLASS_SANDBOX,
    ACTION_CLASS_WRITE_REMINDER,
    SOURCE_DEFAULT_ACTION_CLASSES,
    AgentProfile,
    BudgetSpec,
    CapabilitySpec,
    EventEnvelope,
    ReplyDirective,
    ScopeContext,
    TurnState,
)
from agent.runtime.loop import LoopEngine
from agent.runtime.primitives import (
    MAIN_PRIMITIVE_NAMES,
    build_main_primitive_tools,
    dispatch_catalog_primitive,
    is_main_commit_primitive,
    parse_reply_directive,
)
from agent.runtime.registry import CapabilityRegistry
from agent.runtime.tool import build_args_schema


def _make_scope(
    *,
    message_source: str = "user",
    trust_level: str = "instruction",
    allowed_action_classes=None,
    entitlements=frozenset(),
    deadline_offset_s: float = 30.0,
) -> ScopeContext:
    return ScopeContext(
        user_id="u1",
        actor_user_id="u1",
        character_id="c1",
        conversation_id="conv1",
        platform="wechat",
        turn_id="t1",
        logical_turn_key="ltk1",
        source_message_ids=("m1",),
        message_ts=1700000000,
        reference_now_ts=1700000000,
        user_timezone="Asia/Shanghai",
        locale="zh-CN",
        message_source=message_source,
        trust_level=trust_level,
        allowed_action_classes=(
            allowed_action_classes
            if allowed_action_classes is not None
            else SOURCE_DEFAULT_ACTION_CLASSES[message_source]
        ),
        monotonic_deadline=time.monotonic() + deadline_offset_s,
        entitlements=entitlements,
    )


def _make_usage(total_tokens: int = 20):
    return SimpleNamespace(
        prompt_tokens=total_tokens // 2,
        completion_tokens=total_tokens - total_tokens // 2,
        total_tokens=total_tokens,
    )


def _make_response(content: str = "", tool_calls=None, total_tokens: int = 20):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=content, tool_calls=tool_calls or [])
            )
        ],
        usage=_make_usage(total_tokens),
    )


def _make_tool_call(call_id: str, name: str, arguments: dict):
    return SimpleNamespace(
        id=call_id,
        function=SimpleNamespace(
            name=name,
            arguments=json.dumps(arguments, ensure_ascii=False),
        ),
    )


class _FakeAsyncClient:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []
        self.chat = SimpleNamespace(completions=self)

    async def create(self, **kwargs):
        snapshot = dict(kwargs)
        snapshot["messages"] = [dict(m) for m in kwargs.get("messages", [])]
        self.calls.append(snapshot)
        return self._responses.pop(0)


def _build_sample_registry() -> CapabilityRegistry:
    registry = CapabilityRegistry()

    def search_memory(query: str, scope: ScopeContext, turn_state: TurnState) -> dict:
        return {"query": query}

    def create_reminder(
        title: str, scope: ScopeContext, turn_state: TurnState
    ) -> dict:
        return {"title": title}

    def run_sandbox(cmd: str, scope: ScopeContext, turn_state: TurnState) -> dict:
        return {"cmd": cmd}

    registry.register_profile(
        AgentProfile(
            name="reminder",
            description="Manages reminders and timezone.",
            system_prompt="Manage reminders.",
            model_tier="fast",
            allowed_actions=frozenset({"reminder.create", "memory.search"}),
            allowed_action_classes=frozenset(
                {ACTION_CLASS_READ, ACTION_CLASS_WRITE_REMINDER}
            ),
        )
    )
    registry.register_action(
        CapabilitySpec(
            action_id="memory.search",
            domain="memory",
            summary="Search conversation memory.",
            contract_doc="Pass query string to search memory.",
            mutating=False,
            idempotent=True,
            retryable=True,
            resource_class="memory",
            action_class=ACTION_CLASS_READ,
            timeout_s=5.0,
            allowed_sources=frozenset({"user", "task_report", "wake_trigger", "system"}),
            args_schema=build_args_schema(search_memory),
            requires_contract_read=False,
        ),
        search_memory,
    )
    registry.register_action(
        CapabilitySpec(
            action_id="reminder.create",
            domain="reminder",
            summary="Create a new reminder.",
            contract_doc="Provide title and verified trigger time.",
            mutating=True,
            idempotent=False,
            retryable=False,
            resource_class="reminder",
            action_class=ACTION_CLASS_WRITE_REMINDER,
            timeout_s=10.0,
            allowed_sources=frozenset({"user"}),
            args_schema=build_args_schema(create_reminder),
            requires_contract_read=True,
        ),
        create_reminder,
    )
    registry.register_action(
        CapabilitySpec(
            action_id="sandbox.exec",
            domain="sandbox",
            summary="Execute command inside user VM.",
            contract_doc="Requires user_vm entitlement.",
            mutating=True,
            idempotent=False,
            retryable=False,
            resource_class="sandbox",
            action_class=ACTION_CLASS_SANDBOX,
            timeout_s=30.0,
            allowed_sources=frozenset({"user"}),
            args_schema=build_args_schema(run_sandbox),
            execution_target="sandbox_vm",
            required_entitlement="user_vm",
            requires_contract_read=True,
        ),
        run_sandbox,
    )
    return registry


def test_registry_l1_index_l2_lookup_and_profile_tools():
    registry = _build_sample_registry()
    index = registry.build_l1_index()
    lines = index.splitlines()
    assert len(lines) == 4
    assert any(line.startswith("profile:reminder - ") for line in lines)
    assert any(line.startswith("domain:memory - ") for line in lines)
    assert any(line.startswith("domain:reminder - ") for line in lines)
    assert any(line.startswith("domain:sandbox - ") for line in lines)

    search_hits = registry.catalog_search("reminder")
    assert [item["action_id"] for item in search_hits] == ["reminder.create"]

    turn_state = TurnState()
    contract = registry.get_contract("reminder.create", turn_state)
    assert contract["status"] == "ok"
    assert contract["contract"] == "Provide title and verified trigger time."
    assert set(contract["args_schema"]["properties"]) == {"title"}
    assert "reminder.create" in turn_state.contracts_read

    missing = registry.get_contract("does.not.exist", turn_state)
    assert missing["status"] == "not_found"

    profile = registry.get_profile("reminder")
    assert profile is not None
    openai_tools = registry.get_openai_tools_for_profile(profile)
    assert [t["function"]["name"] for t in openai_tools] == [
        "memory.search",
        "reminder.create",
    ]
    assert set(openai_tools[1]["function"]["parameters"]["properties"]) == {"title"}


def test_registry_help_gate_and_default_deny_authorization():
    registry = _build_sample_registry()
    user_scope = _make_scope()
    state = TurnState()

    first = registry.check_and_authorize(user_scope, state, "reminder.create")
    assert first["status"] == "blocked_contract_required"
    assert first["contract"] == "Provide title and verified trigger time."
    assert "reminder.create" in state.contracts_read

    second = registry.check_and_authorize(user_scope, state, "reminder.create")
    assert second["status"] == "ok"

    fresh_state = TurnState()
    catalog_res = dispatch_catalog_primitive(
        registry, fresh_state, {"action_id": "reminder.create"}
    )
    assert catalog_res["status"] == "ok"
    assert (
        registry.check_and_authorize(user_scope, fresh_state, "reminder.create")[
            "status"
        ]
        == "ok"
    )

    unknown = registry.check_and_authorize(user_scope, state, "nope.action")
    assert unknown["status"] == "denied"
    assert unknown["reason"] == "unknown_action"

    task_scope = _make_scope(message_source="task_report", trust_level="data")
    denied_source = registry.check_and_authorize(task_scope, state, "reminder.create")
    assert denied_source["status"] == "denied"
    assert denied_source["reason"] == "source_not_allowed"

    narrow_scope = _make_scope(allowed_action_classes=frozenset({ACTION_CLASS_READ}))
    denied_class = registry.check_and_authorize(narrow_scope, state, "reminder.create")
    assert denied_class["status"] == "denied"
    assert denied_class["reason"] == "action_class_not_allowed"

    untrusted_user = _make_scope(message_source="user", trust_level="data")
    denied_trust = registry.check_and_authorize(
        untrusted_user, state, "reminder.create"
    )
    assert denied_trust["status"] == "denied"
    assert denied_trust["reason"] == "mutating_requires_instruction"

    denied_ent = registry.check_and_authorize(user_scope, state, "sandbox.exec")
    assert denied_ent["status"] == "denied"
    assert denied_ent["reason"] == "entitlement_required"

    entitled_scope = _make_scope(entitlements=frozenset({"user_vm"}))
    blocked_ent = registry.check_and_authorize(entitled_scope, TurnState(), "sandbox.exec")
    assert blocked_ent["status"] == "blocked_contract_required"


def test_primitives_schemas_and_reply_directive_parser():
    tools = build_main_primitive_tools()
    names = {tool["function"]["name"] for tool in tools}
    assert names == MAIN_PRIMITIVE_NAMES
    assert len(tools) == 5

    directive = parse_reply_directive(
        "r1",
        {
            "intent": "confirm_reminder",
            "verified_facts": [{"title": "drink water"}],
            "must_mention": ["09:00"],
            "must_not_claim": ["deleted"],
            "suggested_media": "voice",
            "tone_hint": "warm",
            "display_items": [{"id": "rem1", "title": "drink water"}],
        },
    )
    assert isinstance(directive, ReplyDirective)
    assert directive.reply_id == "r1"
    assert directive.suggested_media == "voice"
    assert directive.tone_hint == "warm"
    assert directive.display_items == [{"id": "rem1", "title": "drink water"}]

    assert is_main_commit_primitive("reply", {}) is True
    assert is_main_commit_primitive("hold", {}) is True
    assert is_main_commit_primitive("task", {"op": "spawn"}) is True
    assert is_main_commit_primitive("task", {"op": "status"}) is False

    with pytest.raises(ValueError, match="intent"):
        parse_reply_directive("r2", {"intent": "   "})

    with pytest.raises(ValueError, match="suggested_media"):
        parse_reply_directive("r3", {"intent": "hi", "suggested_media": "video"})


async def test_loop_commits_reply_directive_without_json_response_format():
    client = _FakeAsyncClient(
        [
            _make_response(
                tool_calls=[
                    _make_tool_call(
                        "c1",
                        "reply",
                        {
                            "intent": "answer_greeting",
                            "verified_facts": [{"ok": True}],
                        },
                    )
                ],
                total_tokens=30,
            )
        ]
    )
    engine = LoopEngine(client=client, model_id="deepseek-v4-flash")
    scope = _make_scope()
    state = TurnState()

    async def executor(name, args, sc, ts):
        return {"status": "ok"}

    result = await engine.run(
        system_prompt="Main orchestrator.",
        messages=[{"role": "user", "content": "hi"}],
        tools=build_main_primitive_tools(),
        tool_executor=executor,
        scope=scope,
        turn_state=state,
        reply_id_factory=lambda: "reply-1",
    )

    assert result.stopped_reason == "reply"
    assert result.reply_directive is not None
    assert result.reply_directive.reply_id == "reply-1"
    assert result.reply_directive.intent == "answer_greeting"
    assert result.tokens_used == 30
    assert state.tokens_used == 30
    assert result.steps == 1
    assert "tools" in client.calls[0]
    assert "response_format" not in client.calls[0]


async def test_loop_pre_commit_steer_interrupts_reply_and_preserves_data_role():
    client = _FakeAsyncClient(
        [
            _make_response(
                tool_calls=[_make_tool_call("c1", "reply", {"intent": "first"})]
            ),
            _make_response(
                tool_calls=[_make_tool_call("c2", "reply", {"intent": "updated"})]
            ),
        ]
    )
    engine = LoopEngine(client=client, model_id="deepseek-v4-flash")
    scope = _make_scope()
    state = TurnState(consumed_event_seq=1)
    steer_checks = [False, True]
    drained = [
        EventEnvelope.from_source(
            event_id="ev2",
            conversation_id="conv1",
            seq=2,
            source="task_report",
            actor_user_id="system",
            character_id="c1",
            platform="wechat",
            payload={"summary": "reminder created"},
            created_at=1700000001.0,
        )
    ]

    async def has_newer() -> bool:
        if steer_checks:
            return steer_checks.pop(0)
        return False

    async def drain():
        items = list(drained)
        drained.clear()
        return items

    executed = []

    async def executor(name, args, sc, ts):
        executed.append((name, args))
        return {"status": "ok"}

    result = await engine.run(
        system_prompt="Main.",
        messages=[{"role": "user", "content": "set reminder"}],
        tools=build_main_primitive_tools(),
        tool_executor=executor,
        scope=scope,
        turn_state=state,
        has_newer_events=has_newer,
        drain_events=drain,
        reply_id_factory=lambda: "reply-2",
    )

    assert result.stopped_reason == "reply"
    assert result.reply_directive is not None
    assert result.reply_directive.intent == "updated"
    assert len(executed) == 1
    assert executed[0][1]["intent"] == "updated"
    assert state.consumed_event_seq == 2
    second_call_messages = client.calls[1]["messages"]
    assert second_call_messages[-2]["role"] == "tool"
    assert "interrupted_by_newer_events" in second_call_messages[-2]["content"]
    assert second_call_messages[-1]["role"] == "system"
    assert '"trust_level": "data"' in second_call_messages[-1]["content"]


async def test_loop_multi_tool_steer_keeps_tool_messages_contiguous():
    client = _FakeAsyncClient(
        [
            _make_response(
                tool_calls=[
                    _make_tool_call("c1", "task", {"op": "spawn", "profile": "reminder"}),
                    _make_tool_call("c2", "task", {"op": "status", "task_id": "t0"}),
                ]
            ),
            _make_response(
                tool_calls=[_make_tool_call("c3", "hold", {"reason": "waiting"})]
            ),
        ]
    )
    engine = LoopEngine(client=client, model_id="deepseek-v4-flash")
    scope = _make_scope()
    state = TurnState(consumed_event_seq=1)
    flags = [False, True, False]

    async def has_newer() -> bool:
        return flags.pop(0) if flags else False

    async def drain():
        return [
            EventEnvelope.from_source(
                event_id="ev2",
                conversation_id="conv1",
                seq=2,
                source="user_message",
                actor_user_id="u1",
                character_id="c1",
                platform="wechat",
                payload={"text": "actually cancel"},
                created_at=1700000002.0,
            )
        ]

    async def executor(name, args, sc, ts):
        return {"status": "ok", "op": args.get("op")}

    result = await engine.run(
        system_prompt="Main.",
        messages=[{"role": "user", "content": "do it"}],
        tools=build_main_primitive_tools(),
        tool_executor=executor,
        scope=scope,
        turn_state=state,
        has_newer_events=has_newer,
        drain_events=drain,
    )

    assert result.stopped_reason == "hold"
    assert result.hold_reason == "waiting"
    msgs = client.calls[1]["messages"]
    assert msgs[-3]["role"] == "tool"
    assert msgs[-2]["role"] == "tool"
    assert msgs[-1]["role"] == "user"
    assert msgs[-1]["content"] == "actually cancel"


async def test_loop_repeat_guard_skips_help_blocks_and_resets_after_mutation():
    client = _FakeAsyncClient(
        [
            _make_response(
                tool_calls=[
                    _make_tool_call("c1", "run_action", {"action_id": "rem.list"})
                ]
            ),
            _make_response(
                tool_calls=[
                    _make_tool_call("c2", "run_action", {"action_id": "rem.list"})
                ]
            ),
            _make_response(
                tool_calls=[
                    _make_tool_call("c3", "run_action", {"action_id": "rem.list"})
                ]
            ),
            _make_response(
                tool_calls=[
                    _make_tool_call("c4", "run_action", {"action_id": "rem.del"})
                ]
            ),
            _make_response(
                tool_calls=[
                    _make_tool_call("c5", "run_action", {"action_id": "rem.list"})
                ]
            ),
            _make_response(content="done"),
        ]
    )
    engine = LoopEngine(client=client, model_id="deepseek-v4-flash")
    scope = _make_scope()
    state = TurnState()
    read_calls = 0

    async def executor(name, args, sc, ts):
        nonlocal read_calls
        action_id = args["action_id"]
        if action_id == "rem.list":
            if read_calls == 0:
                read_calls += 1
                return {"status": "blocked_contract_required", "contract": "read me"}
            read_calls += 1
            return {"status": "ok", "items": [1]}
        if action_id == "rem.del":
            return {"status": "ok", "mutated": True}
        return {"status": "ok"}

    result = await engine.run(
        system_prompt="Main.",
        messages=[{"role": "user", "content": "list and delete"}],
        tools=build_main_primitive_tools(),
        tool_executor=executor,
        scope=scope,
        turn_state=state,
        budget=BudgetSpec(max_steps=10, repeat_call_limit=1),
    )

    assert result.stopped_reason == "completed"
    assert result.mutated is True
    assert state.mutated is True
    assert read_calls == 3

    tool_msgs = [
        m for m in client.calls[3]["messages"] if m.get("role") == "tool"
    ]
    assert "repeat_call_limit_exceeded" in tool_msgs[-1]["content"]


async def test_loop_enforces_budgets_and_handles_invalid_unknown_timeout():
    client_steps = _FakeAsyncClient(
        [
            _make_response(
                tool_calls=[_make_tool_call("c1", "unknown_fn", {})],
                total_tokens=10,
            ),
            _make_response(
                tool_calls=[
                    SimpleNamespace(
                        id="c2",
                        function=SimpleNamespace(name="run_action", arguments="[1,2]"),
                    )
                ],
                total_tokens=10,
            ),
            _make_response(
                tool_calls=[
                    _make_tool_call("c3", "run_action", {"action_id": "slow.op"})
                ],
                total_tokens=10,
            ),
        ]
    )
    engine = LoopEngine(client=client_steps, model_id="deepseek-v4-flash")
    scope = _make_scope()
    state = TurnState()

    async def slow_executor(name, args, sc, ts):
        await asyncio.sleep(0.2)
        return {"status": "ok"}

    result = await engine.run(
        system_prompt="Main.",
        messages=[{"role": "user", "content": "go"}],
        tools=build_main_primitive_tools(),
        tool_executor=slow_executor,
        scope=scope,
        turn_state=state,
        budget=BudgetSpec(max_steps=3, tool_timeout_s=0.02, max_turn_tokens=100),
    )

    assert result.stopped_reason == "max_steps"
    assert result.steps == 3
    assert result.tokens_used == 30
    assert result.tool_calls[0].result["error"] == "tool_timeout"
    assert "unknown_tool" in client_steps.calls[1]["messages"][-1]["content"]
    assert "invalid_arguments" in client_steps.calls[2]["messages"][-1]["content"]

    client_tok = _FakeAsyncClient([_make_response(content="big", total_tokens=50)])
    engine_tok = LoopEngine(client=client_tok, model_id="deepseek-v4-flash")
    state_tok = TurnState(tokens_used=50)
    res_tok = await engine_tok.run(
        system_prompt="Main.",
        messages=[{"role": "user", "content": "go"}],
        tools=[],
        tool_executor=slow_executor,
        scope=_make_scope(),
        turn_state=state_tok,
        budget=BudgetSpec(max_turn_tokens=50),
    )
    assert res_tok.stopped_reason == "max_turn_tokens"
    assert client_tok.calls == []

    res_deadline = await engine_tok.run(
        system_prompt="Main.",
        messages=[{"role": "user", "content": "go"}],
        tools=[],
        tool_executor=slow_executor,
        scope=_make_scope(deadline_offset_s=-1.0),
        turn_state=TurnState(),
        budget=BudgetSpec(),
    )
    assert res_deadline.stopped_reason == "deadline_exceeded"
