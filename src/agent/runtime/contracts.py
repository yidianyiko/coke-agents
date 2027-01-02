import copy
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, List, Literal, Mapping, Optional, Protocol, Tuple
import asyncio

ExecutionTarget = Literal["local", "sandbox_vm"]
EventSource = Literal["user_message", "task_report", "wake_trigger", "external_data"]
MessageSource = Literal["user", "task_report", "wake_trigger", "system"]
TrustLevel = Literal["instruction", "data"]
TaskExecState = Literal[
    "queued",
    "running",
    "cancel_requested",
    "cancelled",
    "timed_out",
    "completed",
    "failed",
]
OperationOutcome = Literal["none", "succeeded", "partial", "failed", "outcome_unknown"]
OperationState = Literal["pending", "committed", "failed", "outcome_unknown"]
DeliveryState = Literal[
    "pending",
    "queued_outbox",
    "accepted",
    "delivered",
    "failed",
    "expired",
    "closed",
]
ReceiptState = Literal["queued", "sending", "accepted", "delivered", "failed", "unknown"]
SegmentType = Literal["text", "voice", "photo"]
WaitMode = Literal["sync", "async"]
ModelTier = Literal["fast", "smart"]
InboxEventStatus = Literal["pending", "claimed", "acked", "expired"]

ACTION_CLASS_READ = "read"
ACTION_CLASS_WRITE_REMINDER = "write_reminder"
ACTION_CLASS_WRITE_TIMEZONE = "write_timezone"
ACTION_CLASS_RESEARCH = "research"
ACTION_CLASS_CONTROL = "control"
ACTION_CLASS_SANDBOX = "sandbox"

ALL_ACTION_CLASSES: FrozenSet[str] = frozenset(
    {
        ACTION_CLASS_READ,
        ACTION_CLASS_WRITE_REMINDER,
        ACTION_CLASS_WRITE_TIMEZONE,
        ACTION_CLASS_RESEARCH,
        ACTION_CLASS_CONTROL,
        ACTION_CLASS_SANDBOX,
    }
)

SOURCE_DEFAULT_ACTION_CLASSES: Mapping[str, FrozenSet[str]] = {
    "user": ALL_ACTION_CLASSES,
    "task_report": frozenset({ACTION_CLASS_READ, ACTION_CLASS_CONTROL}),
    "wake_trigger": frozenset({ACTION_CLASS_READ, ACTION_CLASS_CONTROL}),
    "system": frozenset({ACTION_CLASS_READ, ACTION_CLASS_CONTROL}),
}

EVENT_TO_MESSAGE_SOURCE: Mapping[str, MessageSource] = {
    "user_message": "user",
    "task_report": "task_report",
    "wake_trigger": "wake_trigger",
    "external_data": "system",
}


def derive_trust_level(source: EventSource) -> TrustLevel:
    if source == "user_message":
        return "instruction"
    return "data"


def narrow_action_classes(
    parent_classes: FrozenSet[str],
    requested_classes: FrozenSet[str],
) -> FrozenSet[str]:
    return parent_classes.intersection(requested_classes)


@dataclass(frozen=True)
class ExternalScope:
    user_id: str
    task_id: Optional[str]
    user_timezone: str
    locale: str
    monotonic_deadline: float


@dataclass(frozen=True)
class ScopeContext:
    user_id: str
    actor_user_id: str
    character_id: str
    conversation_id: str
    platform: str
    turn_id: str
    logical_turn_key: str
    source_message_ids: Tuple[str, ...]
    message_ts: int
    reference_now_ts: int
    user_timezone: str
    locale: str
    message_source: MessageSource
    trust_level: TrustLevel
    allowed_action_classes: FrozenSet[str]
    monotonic_deadline: float
    task_id: Optional[str] = None
    parent_task_id: Optional[str] = None
    entitlements: FrozenSet[str] = frozenset()
    chatroom_name: Optional[str] = None

    def to_external_scope(self) -> ExternalScope:
        return ExternalScope(
            user_id=self.user_id,
            task_id=self.task_id,
            user_timezone=self.user_timezone,
            locale=self.locale,
            monotonic_deadline=self.monotonic_deadline,
        )

    def child_scope(
        self,
        *,
        task_id: str,
        allowed_action_classes: FrozenSet[str],
        monotonic_deadline: Optional[float] = None,
    ) -> "ScopeContext":
        child_deadline = self.monotonic_deadline
        if monotonic_deadline is not None:
            child_deadline = min(self.monotonic_deadline, monotonic_deadline)
        return ScopeContext(
            user_id=self.user_id,
            actor_user_id=self.actor_user_id,
            character_id=self.character_id,
            conversation_id=self.conversation_id,
            platform=self.platform,
            turn_id=self.turn_id,
            logical_turn_key=self.logical_turn_key,
            source_message_ids=self.source_message_ids,
            message_ts=self.message_ts,
            reference_now_ts=self.reference_now_ts,
            user_timezone=self.user_timezone,
            locale=self.locale,
            message_source=self.message_source,
            trust_level=self.trust_level,
            allowed_action_classes=narrow_action_classes(
                self.allowed_action_classes, allowed_action_classes
            ),
            monotonic_deadline=child_deadline,
            task_id=task_id,
            parent_task_id=self.task_id,
            entitlements=self.entitlements,
            chatroom_name=self.chatroom_name,
        )

    def with_timezone(self, user_timezone: str, reference_now_ts: Optional[int] = None) -> "ScopeContext":
        return ScopeContext(
            user_id=self.user_id,
            actor_user_id=self.actor_user_id,
            character_id=self.character_id,
            conversation_id=self.conversation_id,
            platform=self.platform,
            turn_id=self.turn_id,
            logical_turn_key=self.logical_turn_key,
            source_message_ids=self.source_message_ids,
            message_ts=self.message_ts,
            reference_now_ts=reference_now_ts if reference_now_ts is not None else self.reference_now_ts,
            user_timezone=user_timezone,
            locale=self.locale,
            message_source=self.message_source,
            trust_level=self.trust_level,
            allowed_action_classes=self.allowed_action_classes,
            monotonic_deadline=self.monotonic_deadline,
            task_id=self.task_id,
            parent_task_id=self.parent_task_id,
            entitlements=self.entitlements,
            chatroom_name=self.chatroom_name,
        )


@dataclass
class TurnState:
    consumed_event_seq: int = 0
    reminder_snapshot: Optional[Dict[str, Any]] = None
    displayed_order_snapshot: List[Dict[str, Any]] = field(default_factory=list)
    tool_facts: List[Dict[str, Any]] = field(default_factory=list)
    operation_records: List[Dict[str, Any]] = field(default_factory=list)
    style_directives: List[str] = field(default_factory=list)
    contracts_read: set = field(default_factory=set)
    reminder_messages: List[str] = field(default_factory=list)
    timezone_messages: List[str] = field(default_factory=list)
    tool_execution_context: Dict[str, Any] = field(default_factory=dict)
    user_timezone: Optional[str] = None
    turn_degraded: Optional[str] = None
    mutated: bool = False
    tokens_used: int = 0
    tasks_spawned: int = 0


@dataclass(frozen=True)
class EventEnvelope:
    event_id: str
    conversation_id: str
    seq: int
    source: EventSource
    actor_user_id: str
    character_id: str
    platform: str
    source_message_id: Optional[str]
    payload: Mapping[str, Any]
    created_at: float
    trust_level: TrustLevel
    chatroom_name: Optional[str] = None
    status: InboxEventStatus = "pending"

    @classmethod
    def from_source(
        cls,
        *,
        event_id: str,
        conversation_id: str,
        seq: int,
        source: EventSource,
        actor_user_id: str,
        character_id: str,
        platform: str,
        payload: Mapping[str, Any],
        created_at: float,
        source_message_id: Optional[str] = None,
        chatroom_name: Optional[str] = None,
        status: InboxEventStatus = "pending",
    ) -> "EventEnvelope":
        return cls(
            event_id=event_id,
            conversation_id=conversation_id,
            seq=seq,
            source=source,
            actor_user_id=actor_user_id,
            character_id=character_id,
            platform=platform,
            source_message_id=source_message_id,
            payload=copy.deepcopy(dict(payload)),
            created_at=created_at,
            trust_level=derive_trust_level(source),
            chatroom_name=chatroom_name,
            status=status,
        )

    def payload_copy(self) -> Dict[str, Any]:
        return copy.deepcopy(dict(self.payload))


@dataclass(frozen=True)
class BudgetSpec:
    max_steps: int = 12
    tool_timeout_s: float = 30.0
    turn_timeout_s: float = 120.0
    max_output_tokens: int = 8000
    repeat_call_limit: int = 2
    max_concurrent_tasks: int = 4
    max_tasks_per_turn: int = 6
    max_turn_tokens: int = 60000


@dataclass(frozen=True)
class AgentProfile:
    name: str
    description: str
    system_prompt: str
    model_tier: ModelTier
    allowed_actions: FrozenSet[str]
    allowed_action_classes: FrozenSet[str] = ALL_ACTION_CLASSES
    execution_target: ExecutionTarget = "local"
    required_entitlement: Optional[str] = None
    budget: BudgetSpec = field(default_factory=BudgetSpec)
    can_reply_user: bool = False
    can_manage_tasks: bool = False


@dataclass(frozen=True)
class CapabilitySpec:
    action_id: str
    domain: str
    summary: str
    contract_doc: str
    mutating: bool
    idempotent: bool
    retryable: bool
    resource_class: str
    action_class: str
    timeout_s: float
    allowed_sources: FrozenSet[str]
    args_schema: Mapping[str, Any]
    version: str = "v1"
    execution_target: ExecutionTarget = "local"
    required_entitlement: Optional[str] = None
    requires_contract_read: bool = True


@dataclass(frozen=True)
class TaskBrief:
    task_id: str
    profile: str
    goal: str
    inputs: Dict[str, Any]
    context_tail: Tuple[Dict[str, str], ...]
    wait_mode: WaitMode
    operation_id: str
    target_ids: Tuple[str, ...] = ()

    def copy_inputs(self) -> Dict[str, Any]:
        return copy.deepcopy(self.inputs)


@dataclass(frozen=True)
class TaskReport:
    task_id: str
    profile: str
    exec_state: TaskExecState
    op_outcome: OperationOutcome = "none"
    delivery_state: DeliveryState = "pending"
    facts: List[Dict[str, Any]] = field(default_factory=list)
    artifacts: List[Dict[str, Any]] = field(default_factory=list)
    errors: List[Dict[str, Any]] = field(default_factory=list)
    needs_user_input: Optional[str] = None
    mutated: bool = False
    operation_id: Optional[str] = None
    display_items: List[Dict[str, Any]] = field(default_factory=list)

    def to_tool_payload(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "task_id": self.task_id,
            "profile": self.profile,
            "exec_state": self.exec_state,
            "op_outcome": self.op_outcome,
            "mutated": self.mutated,
            "facts": copy.deepcopy(self.facts),
            "artifacts": copy.deepcopy(self.artifacts),
            "errors": copy.deepcopy(self.errors),
        }
        if self.needs_user_input:
            payload["needs_user_input"] = self.needs_user_input
        if self.operation_id:
            payload["operation_id"] = self.operation_id
        if self.display_items:
            payload["display_items"] = copy.deepcopy(self.display_items)
        return payload


@dataclass(frozen=True)
class OperationRecord:
    operation_id: str
    conversation_id: str
    user_id: str
    logical_turn_key: str
    action_id: str
    target_ids: Tuple[str, ...]
    state: OperationState
    created_at: float
    updated_at: float
    task_id: Optional[str] = None
    result_summary: Optional[Dict[str, Any]] = None
    error: Optional[str] = None


@dataclass(frozen=True)
class ReplyDirective:
    reply_id: str
    intent: str
    verified_facts: List[Dict[str, Any]] = field(default_factory=list)
    must_mention: List[str] = field(default_factory=list)
    must_not_claim: List[str] = field(default_factory=list)
    suggested_media: Literal["auto", "text", "voice", "photo"] = "auto"
    tone_hint: Optional[str] = None
    display_items: List[Dict[str, Any]] = field(default_factory=list)

    def to_prompt_payload(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "intent": self.intent,
            "verified_facts": copy.deepcopy(self.verified_facts),
            "must_mention": list(self.must_mention),
            "must_not_claim": list(self.must_not_claim),
            "suggested_media": self.suggested_media,
        }
        if self.tone_hint:
            payload["tone_hint"] = self.tone_hint
        if self.display_items:
            payload["display_items"] = copy.deepcopy(self.display_items)
        return payload


@dataclass(frozen=True)
class RenderedSegment:
    reply_id: str
    segment_id: str
    message_type: SegmentType
    content: str
    emotion: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_legacy_dict(self) -> Dict[str, Any]:
        return {
            "type": self.message_type,
            "content": self.content,
            "emotion": self.emotion,
        }


@dataclass(frozen=True)
class DeliveryReceipt:
    state: ReceiptState
    api_code: Optional[str] = None
    checked_at: Optional[int] = None
    error: Optional[str] = None


class SandboxProvider(Protocol):
    async def execute(
        self,
        scope: ExternalScope,
        brief: TaskBrief,
        abort: asyncio.Event,
    ) -> TaskReport:
        ...
