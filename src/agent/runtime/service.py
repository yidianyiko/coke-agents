import asyncio
import hashlib
import inspect
import time
import uuid
from dataclasses import dataclass, field
from typing import (
    Any,
    AsyncIterator,
    Awaitable,
    Callable,
    Dict,
    FrozenSet,
    List,
    Literal,
    Mapping,
    Optional,
    Sequence,
)

from agent.runtime.contracts import (
    ALL_ACTION_CLASSES,
    EVENT_TO_MESSAGE_SOURCE,
    SOURCE_DEFAULT_ACTION_CLASSES,
    DeliveryReceipt,
    EventEnvelope,
    MessageSource,
    ReceiptState,
    RenderedSegment,
    ReplyDirective,
    ScopeContext,
    TaskBrief,
    TaskReport,
    TurnState,
    narrow_action_classes,
)

SubagentRunner = Callable[
    [ScopeContext, TurnState, TaskBrief, asyncio.Event],
    Awaitable[TaskReport],
]

_ALLOWED_RELATION_PREFIXES = (
    "user_info",
    "character_info",
    "relationship",
    "style_directives",
)
_ACCEPTED_RECEIPT_STATES = frozenset({"accepted", "delivered"})


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _derive_turn_identity(
    events: Sequence[EventEnvelope],
    metadata: Optional[Mapping[str, Any]] = None,
) -> tuple[tuple[str, ...], str]:
    source_ids = tuple(
        str(ev.source_message_id)
        for ev in events
        if ev.source_message_id is not None and str(ev.source_message_id).strip()
    )
    if source_ids:
        material = "|".join(source_ids)
    elif metadata and metadata.get("reminder_id") and metadata.get("trigger_ts"):
        material = f"reminder:{metadata['reminder_id']}:{int(metadata['trigger_ts'])}"
    else:
        material = "|".join(ev.event_id for ev in events if ev.event_id)
    key = hashlib.sha256(material.encode("utf-8")).hexdigest()[:24] if material else ""
    return source_ids, key


def _resolve_turn_source_and_classes(
    events: Sequence[EventEnvelope],
    requested_action_classes: Optional[FrozenSet[str]] = None,
) -> tuple[MessageSource, Literal["instruction", "data"], FrozenSet[str]]:
    if any(ev.source == "user_message" for ev in events):
        message_source: MessageSource = "user"
        trust_level: Literal["instruction", "data"] = "instruction"
    elif events and all(ev.source == "task_report" for ev in events):
        message_source = "task_report"
        trust_level = "data"
    elif events and all(ev.source == "wake_trigger" for ev in events):
        message_source = "wake_trigger"
        trust_level = "data"
    elif events:
        message_source = EVENT_TO_MESSAGE_SOURCE.get(events[-1].source, "system")
        trust_level = "data"
    else:
        message_source = "system"
        trust_level = "data"

    source_classes = SOURCE_DEFAULT_ACTION_CLASSES.get(
        message_source, SOURCE_DEFAULT_ACTION_CLASSES["system"]
    )
    if requested_action_classes is not None:
        effective = narrow_action_classes(source_classes, requested_action_classes)
    else:
        effective = source_classes
    return message_source, trust_level, effective


def is_due_reminder_turn(
    events: Sequence[EventEnvelope],
    metadata: Optional[Mapping[str, Any]] = None,
) -> bool:
    meta = metadata or {}
    if meta.get("must_deliver") is True:
        return True
    if str(meta.get("message_source") or "") == "reminder":
        return True
    if meta.get("reminder_id"):
        return True
    for ev in events:
        if ev.source != "wake_trigger":
            continue
        payload = ev.payload or {}
        if payload.get("must_deliver") is True:
            return True
        if str(payload.get("kind") or "") in ("due_reminder", "reminder"):
            return True
        if payload.get("reminder_id"):
            return True
    return False


def _receipt_state_from_result(result: Any) -> ReceiptState:
    if isinstance(result, DeliveryReceipt):
        return result.state
    if isinstance(result, Mapping):
        state = result.get("state")
        if state in ("queued", "sending", "accepted", "delivered", "failed", "unknown"):
            return state
        if result.get("ok") is True:
            return "accepted"
        return "failed"
    if isinstance(result, bool):
        return "accepted" if result else "failed"
    return "unknown"


def _coerce_directive(value: Any, fallback_reply_id: str) -> Optional[ReplyDirective]:
    if value is None:
        return None
    if isinstance(value, ReplyDirective):
        return value
    if isinstance(value, Mapping):
        return ReplyDirective(
            reply_id=str(value.get("reply_id") or fallback_reply_id),
            intent=str(value.get("intent") or "respond"),
            verified_facts=list(value.get("verified_facts") or []),
            must_mention=list(value.get("must_mention") or []),
            must_not_claim=list(value.get("must_not_claim") or []),
            suggested_media=value.get("suggested_media") or "auto",
            tone_hint=value.get("tone_hint"),
            display_items=list(value.get("display_items") or []),
        )
    if isinstance(value, str):
        return ReplyDirective(
            reply_id=fallback_reply_id,
            intent=value,
        )
    return None


@dataclass(frozen=True)
class CommitGateResult:
    allowed: bool
    reason: Optional[str] = None
    latest_seq: Optional[int] = None
    fencing_version: Optional[int] = None


@dataclass
class MainDecision:
    action: Literal["reply", "hold", "none"]
    reply_directive: Optional[ReplyDirective] = None
    hold_reason: Optional[str] = None
    task_reports: List[TaskReport] = field(default_factory=list)
    is_content_blocked: bool = False


@dataclass
class TurnResult:
    turn_id: str
    conversation_id: str
    logical_turn_key: str
    outcome: Literal[
        "delivered",
        "held",
        "stale",
        "lease_lost",
        "blocked",
        "failed",
        "empty",
    ]
    rendered_segments: List[RenderedSegment] = field(default_factory=list)
    persisted_messages: List[Dict[str, Any]] = field(default_factory=list)
    reply_directive: Optional[ReplyDirective] = None
    task_reports: List[TaskReport] = field(default_factory=list)
    due_reminder_delivered: bool = False
    is_rollback: bool = False
    is_content_blocked: bool = False
    hold_reason: Optional[str] = None
    error: Optional[str] = None
    fencing_version: Optional[int] = None
    turn_state: Optional[TurnState] = None


class CommitGate:
    def __init__(
        self,
        *,
        conversation_id: str,
        turn_state: TurnState,
        abort: asyncio.Event,
        fencing_version: Optional[int],
        lease_handle: Any = None,
        inbox: Any = None,
        lease_manager: Any = None,
        is_lease_lost: Optional[Callable[[], bool]] = None,
    ) -> None:
        self.conversation_id = conversation_id
        self.turn_state = turn_state
        self.abort = abort
        self.fencing_version = fencing_version
        self._lease_handle = lease_handle
        self._inbox = inbox
        self._lease_manager = lease_manager
        self._is_lease_lost = is_lease_lost or (lambda: False)

    async def check(self, stage: str) -> CommitGateResult:
        if self.abort.is_set() or self._is_lease_lost():
            return CommitGateResult(
                allowed=False,
                reason=f"lease_lost_before_{stage}",
                fencing_version=self.fencing_version,
            )

        if self._lease_manager is not None:
            ok: Optional[bool] = None
            if self.fencing_version is not None and hasattr(
                self._lease_manager, "verify_fencing"
            ):
                ok = bool(
                    await _maybe_await(
                        self._lease_manager.verify_fencing(
                            self.conversation_id, self.fencing_version
                        )
                    )
                )
            elif self._lease_handle is not None and hasattr(
                self._lease_manager, "verify_async"
            ):
                ok = bool(await self._lease_manager.verify_async(self._lease_handle))
            elif self._lease_handle is not None and hasattr(
                self._lease_manager, "verify"
            ):
                ok = bool(
                    await _maybe_await(self._lease_manager.verify(self._lease_handle))
                )
            if ok is False:
                self.abort.set()
                return CommitGateResult(
                    allowed=False,
                    reason=f"fencing_mismatch_before_{stage}",
                    fencing_version=self.fencing_version,
                )

        latest_seq: Optional[int] = None
        if self._inbox is not None and hasattr(self._inbox, "latest_seq"):
            raw_seq = await _maybe_await(self._inbox.latest_seq(self.conversation_id))
            if raw_seq is not None:
                latest_seq = int(raw_seq)
                if latest_seq > self.turn_state.consumed_event_seq:
                    return CommitGateResult(
                        allowed=False,
                        reason=f"stale_event_before_{stage}",
                        latest_seq=latest_seq,
                        fencing_version=self.fencing_version,
                    )

        return CommitGateResult(
            allowed=True,
            latest_seq=latest_seq,
            fencing_version=self.fencing_version,
        )


def _normalize_dotted_set(
    updates: Mapping[str, Any],
    *,
    allowed_prefixes: Optional[tuple[str, ...]] = None,
    root_prefix: str = "",
) -> Dict[str, Any]:
    set_doc: Dict[str, Any] = {}
    for raw_key, value in updates.items():
        key = str(raw_key).strip()
        if not key:
            continue
        if allowed_prefixes is not None:
            head = key.split(".", 1)[0]
            if head not in allowed_prefixes:
                raise ValueError(f"Disallowed relation update field: {key}")
        dotted_key = f"{root_prefix}.{key}" if root_prefix else key
        set_doc[dotted_key] = value
    return set_doc


class AgentRuntimeService:
    def __init__(
        self,
        *,
        loop_factory: Callable[..., Any],
        registry: Any = None,
        inbox: Any = None,
        task_manager: Any = None,
        lease_manager: Any = None,
        renderer: Any = None,
        outbox_writer: Optional[Callable[..., Any]] = None,
        post_analyze_hook: Optional[Callable[..., Any]] = None,
        subagent_runners: Optional[Mapping[str, SubagentRunner]] = None,
        relation_collection: Any = None,
        conversation_collection: Any = None,
        heartbeat_interval_s: float = 10.0,
        turn_timeout_s: float = 120.0,
        clock: Optional[Callable[[], int]] = None,
    ) -> None:
        self.loop_factory = loop_factory
        self.registry = registry
        self.inbox = inbox
        self.task_manager = task_manager
        self.lease_manager = lease_manager
        self.renderer = renderer
        self.outbox_writer = outbox_writer
        self.post_analyze_hook = post_analyze_hook
        self.subagent_runners: Dict[str, SubagentRunner] = dict(subagent_runners or {})
        self.relation_collection = relation_collection
        self.conversation_collection = conversation_collection
        self.heartbeat_interval_s = float(heartbeat_interval_s)
        self.turn_timeout_s = float(turn_timeout_s)
        self._clock = clock or (lambda: int(time.time()))

    def _build_scope(
        self,
        *,
        events: Sequence[EventEnvelope],
        user: Mapping[str, Any],
        character: Mapping[str, Any],
        conversation: Mapping[str, Any],
        conversation_id: str,
        turn_id: str,
        metadata: Optional[Mapping[str, Any]] = None,
        requested_action_classes: Optional[FrozenSet[str]] = None,
    ) -> ScopeContext:
        message_source, trust_level, allowed_classes = _resolve_turn_source_and_classes(
            events, requested_action_classes=requested_action_classes
        )
        source_ids, logical_turn_key = _derive_turn_identity(events, metadata=metadata)
        now_ts = int(self._clock())
        user_id = str(user.get("_id") or "")
        actor_user_id = str(
            events[-1].actor_user_id if events else user_id
        )
        character_id = str(character.get("_id") or "")
        platform = str(
            conversation.get("platform")
            or (events[-1].platform if events else "wechat")
        )
        timezone_name = str(user.get("timezone") or "Asia/Shanghai")
        locale = str(user.get("locale") or "zh-CN")
        entitlements = frozenset(str(e) for e in (user.get("entitlements") or ()))
        chatroom_name = conversation.get("chatroom_name")
        msg_ts = int(events[-1].created_at) if events else now_ts

        return ScopeContext(
            user_id=user_id,
            actor_user_id=actor_user_id,
            character_id=character_id,
            conversation_id=conversation_id,
            platform=platform,
            turn_id=turn_id,
            logical_turn_key=logical_turn_key,
            source_message_ids=source_ids,
            message_ts=msg_ts,
            reference_now_ts=now_ts,
            user_timezone=timezone_name,
            locale=locale,
            message_source=message_source,
            trust_level=trust_level,
            allowed_action_classes=allowed_classes,
            monotonic_deadline=time.monotonic() + self.turn_timeout_s,
            entitlements=entitlements,
            chatroom_name=str(chatroom_name) if chatroom_name else None,
        )

    async def spawn_subagent(
        self,
        *,
        scope: ScopeContext,
        turn_state: TurnState,
        brief: TaskBrief,
        gate: CommitGate,
        abort: asyncio.Event,
        requested_action_classes: FrozenSet[str] = ALL_ACTION_CLASSES,
    ) -> TaskReport:
        check = await gate.check("spawn")
        if not check.allowed:
            return TaskReport(
                task_id=brief.task_id,
                profile=brief.profile,
                exec_state="cancelled",
                op_outcome="none",
                errors=[{"reason": check.reason or "commit_gate_blocked"}],
                operation_id=brief.operation_id,
            )

        runner = self.subagent_runners.get(brief.profile)
        if runner is None:
            return TaskReport(
                task_id=brief.task_id,
                profile=brief.profile,
                exec_state="failed",
                op_outcome="failed",
                errors=[{"reason": "unknown_profile", "profile": brief.profile}],
                operation_id=brief.operation_id,
            )

        child_scope = scope.child_scope(
            task_id=brief.task_id,
            allowed_action_classes=requested_action_classes,
        )
        turn_state.tasks_spawned += 1

        if self.task_manager is not None and hasattr(self.task_manager, "spawn") and not hasattr(
            self.task_manager, "record_spawn"
        ):
            return await _maybe_await(
                self.task_manager.spawn(
                    child_scope,
                    brief,
                    runner,
                    wait_mode=brief.wait_mode,
                    turn_state=turn_state,
                )
            )

        if self.task_manager is not None and hasattr(self.task_manager, "record_spawn"):
            await _maybe_await(
                self.task_manager.record_spawn(child_scope, brief)
            )

        report = await runner(child_scope, turn_state, brief, abort)

        if self.task_manager is not None and hasattr(self.task_manager, "record_report"):
            await _maybe_await(
                self.task_manager.record_report(child_scope, report)
            )

        return report

    async def _run_heartbeat(
        self,
        *,
        conversation_id: str,
        owner_id: str,
        lease_handle: Any,
        stop_event: asyncio.Event,
        abort: asyncio.Event,
        mark_lease_lost: Callable[[], None],
    ) -> None:
        if self.lease_manager is None or not (
            hasattr(self.lease_manager, "renew")
            or hasattr(self.lease_manager, "renew_async")
        ):
            return
        use_handle_api = hasattr(self.lease_manager, "renew_async") or (
            lease_handle is not None and not isinstance(lease_handle, Mapping)
        )
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self.heartbeat_interval_s)
                break
            except asyncio.TimeoutError:
                pass
            try:
                if hasattr(self.lease_manager, "renew_async"):
                    renewed = await self.lease_manager.renew_async(lease_handle)
                elif use_handle_api:
                    renewed = await _maybe_await(
                        self.lease_manager.renew(lease_handle)
                    )
                else:
                    renewed = await _maybe_await(
                        self.lease_manager.renew(conversation_id, owner_id)
                    )
            except Exception:
                renewed = False
            if not renewed:
                mark_lease_lost()
                abort.set()
                break

    async def _iter_rendered_segments(
        self,
        directive: ReplyDirective,
        context: Mapping[str, Any],
    ) -> AsyncIterator[RenderedSegment]:
        if self.renderer is None:
            return
        if hasattr(self.renderer, "stream"):
            stream = self.renderer.stream(directive, context)
        elif hasattr(self.renderer, "render_stream"):
            stream = self.renderer.render_stream(directive, context)
        elif callable(self.renderer):
            stream = self.renderer(directive, context)
        else:
            return

        if inspect.isawaitable(stream):
            stream = await stream

        async for segment in stream:
            yield segment

    async def run_turn(
        self,
        *,
        events: Sequence[EventEnvelope],
        user: Mapping[str, Any],
        character: Mapping[str, Any],
        conversation: Mapping[str, Any],
        lock_id: Optional[str] = None,
        external_lock_id: Optional[str] = None,
        conversation_id: Optional[str] = None,
        metadata: Optional[Mapping[str, Any]] = None,
        requested_action_classes: Optional[FrozenSet[str]] = None,
        turn_state: Optional[TurnState] = None,
    ) -> TurnResult:
        conv_id = str(conversation_id or conversation.get("_id") or (events[0].conversation_id if events else ""))
        turn_id = f"turn_{uuid.uuid4().hex[:12]}"
        owner_id = str(lock_id or f"lease_{uuid.uuid4().hex[:12]}")
        state = turn_state if turn_state is not None else TurnState()
        if events:
            state.consumed_event_seq = max(
                state.consumed_event_seq, max(ev.seq for ev in events)
            )

        scope = self._build_scope(
            events=events,
            user=user,
            character=character,
            conversation=conversation,
            conversation_id=conv_id,
            turn_id=turn_id,
            metadata=metadata,
            requested_action_classes=requested_action_classes,
        )
        due_reminder = is_due_reminder_turn(events, metadata=metadata)
        abort = asyncio.Event()
        lease_stop = asyncio.Event()
        lease_lost_flag = {"lost": False}
        fencing_version: Optional[int] = None
        lease_handle: Any = None
        acquired_lease = False
        heartbeat_task: Optional[asyncio.Task[None]] = None

        def _mark_lease_lost() -> None:
            lease_lost_flag["lost"] = True

        result = TurnResult(
            turn_id=turn_id,
            conversation_id=conv_id,
            logical_turn_key=scope.logical_turn_key,
            outcome="empty",
            turn_state=state,
        )

        try:
            if self.lease_manager is not None and (
                hasattr(self.lease_manager, "acquire_async")
                or hasattr(self.lease_manager, "acquire")
            ):
                if hasattr(self.lease_manager, "acquire_async"):
                    if external_lock_id:
                        lease_handle = await self.lease_manager.acquire_async(
                            conv_id, owner_id, existing_lock_id=external_lock_id
                        )
                    else:
                        lease_handle = await self.lease_manager.acquire_async(
                            conv_id, owner_id
                        )
                else:
                    if external_lock_id:
                        lease_handle = await _maybe_await(
                            self.lease_manager.acquire(
                                conv_id, owner_id, existing_lock_id=external_lock_id
                            )
                        )
                    else:
                        lease_handle = await _maybe_await(
                            self.lease_manager.acquire(conv_id, owner_id)
                        )
                if not lease_handle:
                    result.outcome = "lease_lost"
                    result.error = "lease_acquire_failed"
                    return result
                acquired_lease = True
                if isinstance(lease_handle, Mapping):
                    fencing_version = lease_handle.get("fencing_version")
                else:
                    fencing_version = getattr(lease_handle, "fencing_version", None)
                result.fencing_version = fencing_version

                heartbeat_task = asyncio.create_task(
                    self._run_heartbeat(
                        conversation_id=conv_id,
                        owner_id=owner_id,
                        lease_handle=lease_handle,
                        stop_event=lease_stop,
                        abort=abort,
                        mark_lease_lost=_mark_lease_lost,
                    )
                )

            gate = CommitGate(
                conversation_id=conv_id,
                turn_state=state,
                abort=abort,
                fencing_version=fencing_version,
                lease_handle=lease_handle,
                inbox=self.inbox,
                lease_manager=self.lease_manager,
                is_lease_lost=lambda: lease_lost_flag["lost"],
            )

            async def _spawn_cb(
                brief: TaskBrief,
                req_classes: FrozenSet[str] = ALL_ACTION_CLASSES,
            ) -> TaskReport:
                return await self.spawn_subagent(
                    scope=scope,
                    turn_state=state,
                    brief=brief,
                    gate=gate,
                    abort=abort,
                    requested_action_classes=req_classes,
                )

            has_user_message = any(ev.source == "user_message" for ev in events)
            loop = self.loop_factory(
                scope=scope,
                turn_state=state,
                gate=gate,
                spawn=_spawn_cb,
                registry=self.registry,
                subagent_runners=self.subagent_runners,
                abort=abort,
                events=list(events),
                user=user,
                character=character,
                conversation=conversation,
            )

            raw_decision = await _maybe_await(loop.run(list(events)))
            if isinstance(raw_decision, MainDecision):
                decision = raw_decision
            elif isinstance(raw_decision, Mapping):
                directive = _coerce_directive(
                    raw_decision.get("reply_directive"), f"reply_{turn_id}"
                )
                decision = MainDecision(
                    action=raw_decision.get("action") or ("reply" if directive else "none"),
                    reply_directive=directive,
                    hold_reason=raw_decision.get("hold_reason"),
                    task_reports=list(raw_decision.get("task_reports") or []),
                    is_content_blocked=bool(raw_decision.get("is_content_blocked", False)),
                )
            else:
                decision = MainDecision(action="none")

            result.task_reports = list(decision.task_reports)
            if decision.is_content_blocked:
                result.outcome = "blocked"
                result.is_content_blocked = True
                return result

            if decision.action == "hold":
                hold_check = await gate.check("hold")
                if not hold_check.allowed:
                    result.outcome = (
                        "lease_lost"
                        if (hold_check.reason or "").startswith(("lease_lost", "fencing_"))
                        else "stale"
                    )
                    result.error = hold_check.reason
                    return result

                if due_reminder:
                    result.outcome = "failed"
                    result.due_reminder_delivered = False
                    result.error = "due_reminder_cannot_be_held"
                    return result

                result.outcome = "held"
                result.hold_reason = decision.hold_reason or "waiting"
                return result

            if decision.action == "reply" and decision.reply_directive is not None:
                directive = decision.reply_directive
                result.reply_directive = directive

                reply_check = await gate.check("reply")
                if not reply_check.allowed:
                    result.outcome = (
                        "lease_lost"
                        if (reply_check.reason or "").startswith(("lease_lost", "fencing_"))
                        else "stale"
                    )
                    result.is_rollback = True
                    result.error = reply_check.reason
                    return result

                render_context = {
                    "scope": scope,
                    "user": user,
                    "character": character,
                    "conversation": conversation,
                    "turn_state": state,
                }
                if (
                    due_reminder
                    and not has_user_message
                    and metadata
                    and metadata.get("message_source") == "reminder"
                    and metadata.get("is_grouped")
                ):
                    render_context["grouped_reminder"] = metadata
                accepted_count = 0
                async for segment in self._iter_rendered_segments(directive, render_context):
                    seg_check = await gate.check("reply_segment")
                    if not seg_check.allowed:
                        result.outcome = (
                            "lease_lost"
                            if (seg_check.reason or "").startswith(("lease_lost", "fencing_"))
                            else "stale"
                        )
                        result.is_rollback = True
                        result.error = seg_check.reason
                        break

                    receipt_state: ReceiptState = "queued"
                    if self.outbox_writer is not None:
                        write_res = await _maybe_await(
                            self.outbox_writer(scope, segment, fencing_version)
                        )
                        receipt_state = _receipt_state_from_result(write_res)
                    else:
                        receipt_state = "accepted"

                    result.rendered_segments.append(segment)
                    legacy_msg = segment.to_legacy_dict()
                    legacy_msg["reply_id"] = segment.reply_id
                    legacy_msg["segment_id"] = segment.segment_id
                    legacy_msg["receipt_state"] = receipt_state
                    result.persisted_messages.append(legacy_msg)

                    if receipt_state in _ACCEPTED_RECEIPT_STATES:
                        accepted_count += 1

                if not result.is_rollback:
                    if accepted_count > 0:
                        result.outcome = "delivered"
                        if due_reminder:
                            result.due_reminder_delivered = True
                    elif result.rendered_segments:
                        result.outcome = "failed"
                        result.error = "outbox_not_accepted"
                    else:
                        result.outcome = "empty"

                if (
                    result.outcome == "delivered"
                    and (not due_reminder or result.due_reminder_delivered)
                    and self.inbox is not None
                    and events
                ):
                    event_ids = [ev.event_id for ev in events]
                    if hasattr(self.inbox, "ack_events"):
                        await _maybe_await(self.inbox.ack_events(conv_id, event_ids))
                    elif hasattr(self.inbox, "ack"):
                        await _maybe_await(self.inbox.ack(event_ids))

                if (
                    self.post_analyze_hook is not None
                    and result.outcome == "delivered"
                    and (has_user_message or not due_reminder)
                ):
                    await _maybe_await(
                        self.post_analyze_hook(scope, state, result)
                    )

                return result

            result.outcome = "empty"
            return result
        except Exception as exc:
            result.outcome = "failed"
            result.error = str(exc)
            result.due_reminder_delivered = False
            return result
        finally:
            lease_stop.set()
            abort.set()
            if heartbeat_task is not None:
                heartbeat_task.cancel()
                try:
                    await heartbeat_task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    pass
            if acquired_lease and self.lease_manager is not None:
                try:
                    if hasattr(self.lease_manager, "release_async"):
                        await self.lease_manager.release_async(lease_handle)
                    elif hasattr(self.lease_manager, "release"):
                        use_handle_api = lease_handle is not None and not isinstance(
                            lease_handle, Mapping
                        )
                        if use_handle_api:
                            await _maybe_await(
                                self.lease_manager.release(lease_handle)
                            )
                        else:
                            await _maybe_await(
                                self.lease_manager.release(conv_id, owner_id)
                            )
                except Exception:
                    pass

    async def post_analyze_field_update(
        self,
        *,
        relation_id: Optional[str] = None,
        conversation_id: Optional[str] = None,
        relation_updates: Optional[Mapping[str, Any]] = None,
        future_updates: Optional[Mapping[str, Any]] = None,
        expected_version: Optional[int] = None,
        message_source: str = "user",
        metadata: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        if message_source in ("reminder", "task_report") or is_due_reminder_turn(
            (), metadata=metadata
        ):
            return {
                "ok": True,
                "skipped": True,
                "reason": "reminder_turn_skip",
                "updated_relation": False,
                "updated_future": False,
            }

        relation_set_doc: Dict[str, Any] = {}
        future_set_doc: Dict[str, Any] = {}
        updated_relation = False
        updated_future = False
        version_conflict = False

        if relation_updates:
            relation_set_doc = _normalize_dotted_set(
                relation_updates,
                allowed_prefixes=_ALLOWED_RELATION_PREFIXES,
            )
            if relation_set_doc and self.relation_collection is not None and relation_id:
                rel_filter: Dict[str, Any] = {"_id": relation_id}
                if expected_version is not None:
                    rel_filter["version"] = expected_version
                rel_update = {
                    "$set": dict(relation_set_doc),
                    "$inc": {"version": 1},
                }
                res = await _maybe_await(
                    self.relation_collection.update_one(rel_filter, rel_update)
                )
                matched = getattr(res, "matched_count", None)
                modified = getattr(res, "modified_count", None)
                if matched == 0 and expected_version is not None:
                    version_conflict = True
                else:
                    updated_relation = bool(modified is None or modified > 0)

        if future_updates:
            future_set_doc = _normalize_dotted_set(
                future_updates,
                root_prefix="conversation_info.future",
            )
            if future_set_doc and self.conversation_collection is not None and conversation_id:
                conv_filter: Dict[str, Any] = {"_id": conversation_id}
                if expected_version is not None:
                    conv_filter["conversation_info.future.version"] = expected_version
                conv_update = {
                    "$set": dict(future_set_doc),
                    "$inc": {"conversation_info.future.version": 1},
                }
                res = await _maybe_await(
                    self.conversation_collection.update_one(conv_filter, conv_update)
                )
                matched = getattr(res, "matched_count", None)
                modified = getattr(res, "modified_count", None)
                if matched == 0 and expected_version is not None:
                    version_conflict = True
                else:
                    updated_future = bool(modified is None or modified > 0)

        return {
            "ok": not version_conflict,
            "skipped": False,
            "updated_relation": updated_relation,
            "updated_future": updated_future,
            "version_conflict": version_conflict,
            "relation_set_doc": relation_set_doc,
            "future_set_doc": future_set_doc,
        }
