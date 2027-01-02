import asyncio
import copy
import time
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from agent.runtime.contracts import (
    ACTION_CLASS_READ,
    ACTION_CLASS_WRITE_REMINDER,
    ACTION_CLASS_WRITE_TIMEZONE,
    AgentProfile,
    BudgetSpec,
    CapabilitySpec,
    ScopeContext,
    TaskBrief,
    TaskReport,
    TurnState,
)
from agent.runtime.profiles.history_tool import (
    HistoryLoader,
    build_history_capability,
    fetch_history_page,
)

ReminderServiceFactory = Callable[[ScopeContext, TurnState], Any]
DaoFactory = Callable[[], Any]
ClockFn = Callable[[], int]
TzNormalizerFn = Callable[[str], Tuple[Optional[str], str]]
TzFormatterFn = Callable[[int, str], str]
ReminderLLMRunner = Callable[
    [AgentProfile, "ReminderExecutionSession", TaskBrief, asyncio.Event],
    Awaitable[TaskReport],
]

_READ_ACTIONS = frozenset({"filter", "list", "ask_which", "history_page"})
_REMINDER_WRITE_ACTIONS = frozenset(
    {"create", "batch", "update", "delete", "delete_all", "undo_last"}
)
_ALL_REMINDER_ACTIONS = _READ_ACTIONS | _REMINDER_WRITE_ACTIONS | frozenset({"set_user_timezone"})

REMINDER_SYSTEM_PROMPT = (
    "You are the pure rational Reminder and Timezone Subagent. You have zero persona "
    "and never write user-facing prose or outputmessages.\n\n"
    "[Ordered Dependency Rule]\n"
    "When the user changes their timezone AND creates or updates a reminder in the same turn, "
    "ALWAYS call set_user_timezone FIRST, then compute and execute the reminder create/update call.\n\n"
    "[Rules]\n"
    "1. Bulk deletion (delete_all / target_id='*') binds exact expected_ids from the snapshot and requires "
    "confirm_all=true on a follow-up user confirmation turn.\n"
    "2. Return structured facts only (TaskReport) and report snapshot_mismatch, missing confirmation, "
    "or outcome_unknown honestly.\n"
    "3. Reminders use RFC 5545 RRULE:\n"
    "   - time_kind='relative': fixed duration from now (e.g. relative={amount:20, unit:'minute'}); stays fixed across timezone changes.\n"
    "   - time_kind='local_once': wall-clock one-time reminder (local dtstart='YYYY-MM-DDTHH:MM:SS').\n"
    "   - time_kind='recurring': local dtstart + RFC 5545 rrule (e.g. 'FREQ=MONTHLY;BYMONTHDAY=-1' for month end / 每个月末, "
    "'FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1' for last weekday of month, 'FREQ=WEEKLY;BYDAY=TU,TH').\n"
    "   - time_kind='inbox': untimed task.\n"
    "4. For monthly recurrence without a specified day (e.g. 'every month at 8pm'), "
    "default to the current local day-of-month in dtstart/BYMONTHDAY and include that date clearly in facts.\n"
    "5. Keep reminder titles in the user's original language (matching their wording), "
    "and include next_occurrences returned by the tool verbatim in facts."
)


def normalize_reminder_doc(doc: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "reminder_id": str(doc.get("reminder_id") or ""),
        "user_id": str(doc.get("user_id") or ""),
        "status": str(doc.get("status") or ""),
        "title": str(doc.get("title") or ""),
        "next_trigger_time": doc.get("next_trigger_time"),
        "timezone": doc.get("timezone"),
        "time_kind": doc.get("time_kind"),
        "dtstart": doc.get("dtstart"),
        "rrule": doc.get("rrule"),
    }


def build_explicit_session_state(
    scope: ScopeContext, turn_state: TurnState
) -> Dict[str, Any]:
    return {
        "user": {"_id": scope.user_id, "timezone": scope.user_timezone},
        "character": {"_id": scope.character_id},
        "conversation": {
            "_id": scope.conversation_id,
            "platform": scope.platform,
            "conversation_info": {
                "input_messages": [
                    {"_id": mid} for mid in scope.source_message_ids
                ],
                "logical_turn_key": scope.logical_turn_key,
                "reminder_snapshot": copy.deepcopy(turn_state.reminder_snapshot),
            },
        },
        "input_timestamp": scope.reference_now_ts,
        "logical_turn_key": scope.logical_turn_key,
        "turn_source_message_ids": list(scope.source_message_ids),
        "reminder_snapshot": copy.deepcopy(turn_state.reminder_snapshot),
    }


def _default_service_factory(scope: ScopeContext, turn_state: TurnState) -> Any:
    from agent.tools.reminder.rrule_service import RRuleReminderService

    return RRuleReminderService(
        user_id=scope.user_id,
        character_id=scope.character_id,
        conversation_id=scope.conversation_id,
        base_timestamp=scope.reference_now_ts,
        session_state=build_explicit_session_state(scope, turn_state),
    )


def _default_reminder_dao_factory() -> Any:
    from dao.reminder_dao import ReminderDAO

    return ReminderDAO()


def _default_user_dao_factory() -> Any:
    from dao.user_dao import UserDAO

    return UserDAO()


def _default_tz_normalizer(timezone_name: str) -> Tuple[Optional[str], str]:
    from util.timezone_util import normalize_timezone

    return normalize_timezone(timezone_name)


def _default_tz_formatter(timestamp: int, timezone_name: str) -> str:
    from util.time_util import timestamp2str

    return timestamp2str(timestamp, week=True, tz=timezone_name)


def _extract_snapshot_ids(
    turn_state: TurnState,
    explicit_ids: Optional[Sequence[str]],
) -> List[str]:
    if explicit_ids is not None:
        return [str(rid).strip() for rid in explicit_ids if str(rid).strip()]
    snapshot = turn_state.reminder_snapshot
    if isinstance(snapshot, Mapping):
        items = snapshot.get("items") or snapshot.get("reminders") or []
        ids: List[str] = []
        for item in items:
            if isinstance(item, Mapping):
                rid = item.get("reminder_id") or item.get("id")
                if rid:
                    ids.append(str(rid).strip())
            elif isinstance(item, str) and item.strip():
                ids.append(item.strip())
        if ids:
            return ids
        raw_ids = snapshot.get("ids") or snapshot.get("expected_ids") or []
        return [str(rid).strip() for rid in raw_ids if str(rid).strip()]
    return []


def _extract_fact(action: str, result: Mapping[str, Any]) -> Dict[str, Any]:
    if action in ("set_user_timezone", "delete_all", "history_page"):
        return {
            "action": action,
            "ok": bool(result.get("ok")),
            "status": str(
                result.get("status")
                or ("ok" if result.get("ok") else result.get("reason") or "failed")
            ),
            "result": copy.deepcopy(dict(result)),
        }
    try:
        from agent.services.fact_envelope import (
            facts_from_reminder_result,
            facts_list_from_batch_result,
            validate_facts,
        )

        if action == "batch":
            batch_facts = facts_list_from_batch_result(dict(result))
            if batch_facts is not None:
                for item_fact in batch_facts:
                    violations = validate_facts(item_fact)
                    if violations:
                        import logging

                        logging.getLogger(__name__).error(
                            "fact_envelope violation on batch item %s: %s",
                            item_fact.get("action"),
                            violations,
                        )
                return {"action": "batch", "ok": bool(result.get("ok")), "items": batch_facts}
        single_fact = facts_from_reminder_result(action, dict(result))
        if single_fact is not None:
            violations = validate_facts(single_fact)
            if violations:
                import logging

                logging.getLogger(__name__).error(
                    "fact_envelope violation on %s: %s", action, violations
                )
            return single_fact
    except Exception:
        pass
    return {
        "action": action,
        "ok": bool(result.get("ok")),
        "status": str(
            result.get("status")
            or ("ok" if result.get("ok") else result.get("reason") or "failed")
        ),
        "result": copy.deepcopy(dict(result)),
    }


def _close_quietly(resource: Any) -> None:
    close_fn = getattr(resource, "close", None)
    if callable(close_fn):
        try:
            close_fn()
        except Exception:
            pass


def _extract_display_items(result: Mapping[str, Any]) -> List[Dict[str, Any]]:
    display: List[Dict[str, Any]] = []
    for key in ("reminders", "deleted_reminders", "updated_reminders", "candidates"):
        rows = result.get(key)
        if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
            continue
        for row in rows:
            if isinstance(row, Mapping):
                display.append(normalize_reminder_doc(row))
    return display


class ReminderExecutionSession:
    def __init__(
        self,
        scope: ScopeContext,
        turn_state: TurnState,
        *,
        service_factory: Optional[ReminderServiceFactory] = None,
        reminder_dao_factory: Optional[DaoFactory] = None,
        user_dao_factory: Optional[DaoFactory] = None,
        history_loader: Optional[HistoryLoader] = None,
        clock: Optional[ClockFn] = None,
        tz_normalizer: Optional[TzNormalizerFn] = None,
        tz_formatter: Optional[TzFormatterFn] = None,
    ) -> None:
        self.scope: ScopeContext = scope
        self.turn_state: TurnState = turn_state
        self._service_factory = service_factory or _default_service_factory
        self._reminder_dao_factory = reminder_dao_factory or _default_reminder_dao_factory
        self._user_dao_factory = user_dao_factory or _default_user_dao_factory
        self._history_loader = history_loader
        self._clock = clock or (lambda: int(time.time()))
        self._tz_normalizer = tz_normalizer or _default_tz_normalizer
        self._tz_formatter = tz_formatter or _default_tz_formatter

    def _require_class(self, action_class: str) -> Optional[Dict[str, Any]]:
        if action_class not in self.scope.allowed_action_classes:
            return {
                "ok": False,
                "reason": "action_not_allowed",
                "action_class": action_class,
            }
        return None

    def set_user_timezone(self, timezone: str) -> Dict[str, Any]:
        denied = self._require_class(ACTION_CLASS_WRITE_TIMEZONE)
        if denied is not None:
            return denied

        if not self.scope.user_id:
            message = "Timezone update skipped: missing user_id."
            self.turn_state.timezone_messages.append(message)
            return {"ok": False, "reason": "no_user", "message": message}

        normalized, reason = self._tz_normalizer(timezone)
        if normalized is None:
            message = f"Invalid timezone identifier: {timezone} ({reason})."
            self.turn_state.timezone_messages.append(message)
            return {
                "ok": False,
                "reason": "invalid",
                "detail": reason,
                "message": message,
            }

        user_dao = self._user_dao_factory()
        reminder_dao = self._reminder_dao_factory()
        try:
            previous_timezone = user_dao.get_timezone(self.scope.user_id)
            if not user_dao.update_timezone(self.scope.user_id, normalized):
                message = "Timezone persistence failed."
                self.turn_state.timezone_messages.append(message)
                return {"ok": False, "reason": "write_failed", "message": message}

            rebased_count = 0
            rebased_items: List[Dict[str, Any]] = []
            if hasattr(reminder_dao, "rebase_user_reminders"):
                try:
                    rebased_count = int(
                        reminder_dao.rebase_user_reminders(
                            self.scope.user_id, previous_timezone, normalized
                        )
                        or 0
                    )
                except Exception as exc:
                    message = f"Timezone saved to {normalized}, but rebasing active reminders failed: {exc}."
                    self.turn_state.timezone_messages.append(message)
                    self.scope = self.scope.with_timezone(normalized, reference_now_ts=int(self._clock()))
                    self.turn_state.user_timezone = normalized
                    return {
                        "ok": False,
                        "reason": "rebase_failed",
                        "timezone": normalized,
                        "error": str(exc),
                        "message": message,
                    }
            if rebased_count > 0 and hasattr(reminder_dao, "find_reminders_by_user"):
                for doc in reminder_dao.find_reminders_by_user(
                    self.scope.user_id, status="active"
                ):
                    if doc.get("time_kind") == "relative":
                        continue
                    nxt = doc.get("next_trigger_time")
                    if nxt is None:
                        continue
                    rebased_items.append(
                        {
                            "title": str(doc.get("title") or ""),
                            "local_time": self._tz_formatter(int(nxt), normalized),
                        }
                    )
                    if len(rebased_items) >= 10:
                        break
        finally:
            _close_quietly(user_dao)
            _close_quietly(reminder_dao)

        now_ts = int(self._clock())
        self.scope = self.scope.with_timezone(normalized, reference_now_ts=now_ts)
        self.turn_state.user_timezone = normalized
        self.turn_state.mutated = True

        local_time = self._tz_formatter(now_ts, normalized)
        result = {
            "ok": True,
            "timezone": normalized,
            "previous_timezone": previous_timezone,
            "reference_now_ts": now_ts,
            "local_time": local_time,
            "rebased_reminders": rebased_count,
            "rebased_items": rebased_items,
        }
        item_summary = ", ".join(
            f"{it['title']} ({it['local_time']})" for it in rebased_items if it.get("title")
        )
        message = (
            f"Timezone updated to {normalized}; local_time={local_time}; "
            f"rebased_reminders={rebased_count}"
            + (f" [{item_summary}]." if item_summary else ".")
        )
        self.turn_state.timezone_messages.append(message)
        self.turn_state.tool_facts.append(_extract_fact("set_user_timezone", result))
        self.turn_state.operation_records.append(
            {
                "action": "set_user_timezone",
                "timezone": normalized,
                "reference_now_ts": now_ts,
                "ok": True,
            }
        )
        return result

    def delete_all(
        self,
        *,
        expected_ids: Optional[Sequence[str]] = None,
        confirm_all: bool = False,
        reason: str = "user_delete_all",
    ) -> Dict[str, Any]:
        denied = self._require_class(ACTION_CLASS_WRITE_REMINDER)
        if denied is not None:
            return denied

        resolved_expected = _extract_snapshot_ids(self.turn_state, expected_ids)
        if not confirm_all:
            result = {
                "ok": False,
                "needs_confirmation": True,
                "reason": "delete_all_needs_confirmation",
                "expected_ids": sorted(set(resolved_expected)),
                "active_count": len(set(resolved_expected)),
            }
            self.turn_state.tool_facts.append(_extract_fact("delete_all", result))
            return result

        reminder_dao = self._reminder_dao_factory()
        try:
            result = dict(
                reminder_dao.delete_reminders_by_ids_archived(
                    self.scope.user_id,
                    resolved_expected,
                    reason=reason,
                    verify_exact_set=True,
                )
            )
        finally:
            _close_quietly(reminder_dao)

        if result.get("ok") and int(result.get("deleted_count") or 0) > 0:
            self.turn_state.mutated = True
        self.turn_state.tool_facts.append(_extract_fact("delete_all", result))
        self.turn_state.operation_records.append(
            {
                "action": "delete_all",
                "expected_ids": sorted(set(resolved_expected)),
                "ok": bool(result.get("ok")),
                "reason": result.get("reason"),
            }
        )
        return result

    def history_page(
        self,
        *,
        offset: int = 0,
        limit: int = 20,
        keyword: Optional[str] = None,
    ) -> Dict[str, Any]:
        return fetch_history_page(
            self.scope,
            offset=offset,
            limit=limit,
            keyword=keyword,
            history_loader=self._history_loader,
        )

    def execute_action(self, action: str, **params: Any) -> Dict[str, Any]:
        if action not in _ALL_REMINDER_ACTIONS:
            return {"ok": False, "reason": "unsupported_action", "action": action}

        if action == "set_user_timezone":
            return self.set_user_timezone(str(params.get("timezone") or ""))

        if action == "history_page":
            return self.history_page(
                offset=int(params.get("offset", 0)),
                limit=int(params.get("limit", 20)),
                keyword=params.get("keyword"),
            )

        if action == "delete_all":
            return self.delete_all(
                expected_ids=params.get("expected_ids"),
                confirm_all=bool(params.get("confirm_all", False)),
                reason=str(params.get("reason") or "user_delete_all"),
            )

        if action == "delete" and str(params.get("target_id") or "").strip() == "*":
            return self.delete_all(
                expected_ids=params.get("expected_ids"),
                confirm_all=bool(params.get("confirm_all", False)),
                reason=str(params.get("reason") or "user_delete_all"),
            )

        if action in _READ_ACTIONS:
            denied = self._require_class(ACTION_CLASS_READ)
        else:
            denied = self._require_class(ACTION_CLASS_WRITE_REMINDER)
        if denied is not None:
            return denied

        service = self._service_factory(self.scope, self.turn_state)
        try:
            if action == "create":
                result = service.create(
                    title=params.get("title"),
                    time_kind=params.get("time_kind"),
                    relative=params.get("relative"),
                    dtstart=params.get("dtstart"),
                    rrule=params.get("rrule"),
                )
            elif action == "batch":
                operations_arg = params.get("operations")
                if isinstance(operations_arg, str):
                    import json as _json

                    try:
                        operations_arg = _json.loads(operations_arg)
                    except Exception:
                        pass
                result = service.batch(
                    operations=operations_arg,
                    session_state=build_explicit_session_state(self.scope, self.turn_state),
                )
            elif action == "update":
                result = service.update_by_id(
                    target_id=params.get("target_id"),
                    new_title=params.get("new_title"),
                    time_kind=params.get("time_kind"),
                    relative=params.get("relative"),
                    dtstart=params.get("dtstart"),
                    rrule=params.get("rrule"),
                )
            elif action == "delete":
                result = service.delete_by_id(
                    target_id=params.get("target_id"),
                    confirm_all=bool(params.get("confirm_all", False)),
                )
            elif action in ("filter", "list"):
                status_arg = params.get("status")
                if isinstance(status_arg, (list, tuple)):
                    import json as _json

                    status_arg = _json.dumps(list(status_arg), ensure_ascii=False)
                result = service.filter(
                    status=status_arg,
                    reminder_type=params.get("reminder_type"),
                    keyword=params.get("keyword"),
                    trigger_after=params.get("trigger_after"),
                    trigger_before=params.get("trigger_before"),
                )
            elif action == "ask_which":
                result = service.ask_which(
                    intent=params.get("intent"),
                    candidate_ids=params.get("candidate_ids"),
                )
            elif action == "undo_last":
                result = service.undo_last()
            else:
                result = {"ok": False, "reason": "unsupported_action", "action": action}
        finally:
            _close_quietly(service)

        result_dict = dict(result) if isinstance(result, Mapping) else {"ok": False, "raw": result}
        if action in _REMINDER_WRITE_ACTIONS and result_dict.get("ok"):
            self.turn_state.mutated = True

        fact = _extract_fact(action, result_dict)
        self.turn_state.tool_facts.append(fact)
        self.turn_state.operation_records.append(
            {
                "action": action,
                "ok": bool(result_dict.get("ok")),
                "timezone": self.scope.user_timezone,
                "reference_now_ts": self.scope.reference_now_ts,
            }
        )
        display_items = _extract_display_items(result_dict)
        if display_items:
            self.turn_state.displayed_order_snapshot = list(display_items)
        if result_dict.get("message"):
            self.turn_state.reminder_messages.append(str(result_dict["message"]))
        return result_dict


def build_reminder_profile() -> AgentProfile:
    return AgentProfile(
        name="reminder",
        description="Reminder and timezone domain subagent with explicit TurnState and snapshot-bound deletions.",
        system_prompt=REMINDER_SYSTEM_PROMPT,
        model_tier="smart",
        allowed_actions=_ALL_REMINDER_ACTIONS,
        allowed_action_classes=frozenset(
            {
                ACTION_CLASS_READ,
                ACTION_CLASS_WRITE_REMINDER,
                ACTION_CLASS_WRITE_TIMEZONE,
            }
        ),
        execution_target="local",
        budget=BudgetSpec(max_steps=10, tool_timeout_s=30.0, turn_timeout_s=90.0),
        can_reply_user=False,
        can_manage_tasks=False,
    )


def build_reminder_capabilities() -> List[CapabilitySpec]:
    return [
        CapabilitySpec(
            action_id="reminder.manage",
            domain="reminder",
            summary="Create, batch, update, delete, filter, ask_which, or undo_last reminders.",
            contract_doc=(
                "Explicit ScopeContext + TurnState reminder operations. Use target_id from snapshot. "
                "For delete_all / target_id='*', bind exact expected_ids and require confirm_all=true."
            ),
            mutating=True,
            idempotent=False,
            retryable=False,
            resource_class="reminders",
            action_class=ACTION_CLASS_WRITE_REMINDER,
            timeout_s=30.0,
            allowed_sources=frozenset({"user"}),
            args_schema={
                "type": "object",
                "properties": {
                    "action": {"type": "string"},
                    "target_id": {"type": "string"},
                    "expected_ids": {"type": "array", "items": {"type": "string"}},
                    "confirm_all": {"type": "boolean", "default": False},
                },
                "required": ["action"],
            },
        ),
        CapabilitySpec(
            action_id="timezone.set",
            domain="reminder",
            summary="Validate and persist user IANA timezone, rebase active reminders, and refresh ScopeContext.",
            contract_doc=(
                "Call timezone.set BEFORE reminder create/update when both happen in the same turn."
            ),
            mutating=True,
            idempotent=True,
            retryable=True,
            resource_class="user_timezone",
            action_class=ACTION_CLASS_WRITE_TIMEZONE,
            timeout_s=15.0,
            allowed_sources=frozenset({"user"}),
            args_schema={
                "type": "object",
                "properties": {"timezone": {"type": "string"}},
                "required": ["timezone"],
            },
        ),
        build_history_capability(),
    ]


def _remaining_timeout(scope: ScopeContext, default_timeout_s: float) -> float:
    remaining = scope.monotonic_deadline - time.monotonic()
    if remaining <= 0:
        return 0.0
    return min(float(default_timeout_s), remaining)


def make_reminder_runner(
    *,
    service_factory: Optional[ReminderServiceFactory] = None,
    reminder_dao_factory: Optional[DaoFactory] = None,
    user_dao_factory: Optional[DaoFactory] = None,
    history_loader: Optional[HistoryLoader] = None,
    llm_runner: Optional[ReminderLLMRunner] = None,
    clock: Optional[ClockFn] = None,
    tz_normalizer: Optional[TzNormalizerFn] = None,
    tz_formatter: Optional[TzFormatterFn] = None,
    tool_timeout_s: float = 30.0,
) -> Callable[[ScopeContext, TurnState, TaskBrief, asyncio.Event], Awaitable[TaskReport]]:
    profile = build_reminder_profile()

    async def runner(
        scope: ScopeContext,
        turn_state: TurnState,
        brief: TaskBrief,
        abort: asyncio.Event,
    ) -> TaskReport:
        if abort.is_set():
            return TaskReport(
                task_id=brief.task_id,
                profile=profile.name,
                exec_state="cancelled",
                op_outcome="none",
                operation_id=brief.operation_id,
            )

        session = ReminderExecutionSession(
            scope,
            turn_state,
            service_factory=service_factory,
            reminder_dao_factory=reminder_dao_factory,
            user_dao_factory=user_dao_factory,
            history_loader=history_loader,
            clock=clock,
            tz_normalizer=tz_normalizer,
            tz_formatter=tz_formatter,
        )

        if llm_runner is not None:
            return await llm_runner(profile, session, brief, abort)

        inputs = brief.copy_inputs()
        raw_actions = inputs.get("actions")
        if raw_actions is None and inputs.get("action"):
            single = dict(inputs)
            raw_actions = [single]

        if not isinstance(raw_actions, list) or not raw_actions:
            return TaskReport(
                task_id=brief.task_id,
                profile=profile.name,
                exec_state="failed",
                op_outcome="failed",
                errors=[{"reason": "missing_runner_or_action"}],
                operation_id=brief.operation_id,
            )

        facts: List[Dict[str, Any]] = []
        errors: List[Dict[str, Any]] = []
        display_items: List[Dict[str, Any]] = []
        needs_user_input: Optional[str] = None
        any_succeeded = False
        any_unknown = False
        any_mutated = False

        for step in raw_actions:
            if abort.is_set():
                return TaskReport(
                    task_id=brief.task_id,
                    profile=profile.name,
                    exec_state="cancelled",
                    op_outcome=(
                        "outcome_unknown"
                        if any_unknown
                        else ("partial" if any_succeeded else "none")
                    ),
                    facts=facts,
                    errors=errors,
                    mutated=any_mutated,
                    operation_id=brief.operation_id,
                    display_items=display_items,
                )

            if not isinstance(step, Mapping) or not step.get("action"):
                errors.append({"reason": "invalid_action_step"})
                continue

            action_name = str(step["action"])
            params = {k: v for k, v in step.items() if k != "action"}
            is_mutating = action_name in _REMINDER_WRITE_ACTIONS or action_name == "set_user_timezone"
            budget_s = _remaining_timeout(session.scope, tool_timeout_s)
            if budget_s <= 0:
                errors.append({"reason": "timeout", "action": action_name})
                if is_mutating:
                    any_unknown = True
                return TaskReport(
                    task_id=brief.task_id,
                    profile=profile.name,
                    exec_state="timed_out",
                    op_outcome="outcome_unknown" if any_unknown else "failed",
                    facts=facts,
                    errors=errors,
                    mutated=any_mutated,
                    operation_id=brief.operation_id,
                    display_items=display_items,
                )

            try:
                result = await asyncio.wait_for(
                    asyncio.to_thread(session.execute_action, action_name, **params),
                    timeout=budget_s,
                )
            except asyncio.TimeoutError:
                errors.append(
                    {
                        "reason": "timeout",
                        "action": action_name,
                        "outcome": "outcome_unknown" if is_mutating else "failed",
                    }
                )
                if is_mutating:
                    any_unknown = True
                return TaskReport(
                    task_id=brief.task_id,
                    profile=profile.name,
                    exec_state="timed_out",
                    op_outcome="outcome_unknown" if any_unknown else "failed",
                    facts=facts,
                    errors=errors,
                    mutated=any_mutated,
                    operation_id=brief.operation_id,
                    display_items=display_items,
                )
            except Exception as exc:
                errors.append({"reason": "action_error", "action": action_name, "error": str(exc)})
                continue

            facts.append(_extract_fact(action_name, result))
            display_items.extend(_extract_display_items(result))
            if result.get("ok"):
                any_succeeded = True
                if is_mutating:
                    any_mutated = True
            else:
                errors.append(
                    {
                        "reason": str(result.get("reason") or "action_failed"),
                        "action": action_name,
                        "detail": result,
                    }
                )
                if result.get("needs_confirmation"):
                    needs_user_input = str(result.get("reason") or "confirmation_required")

        if any_unknown:
            op_outcome = "outcome_unknown"
        elif any_succeeded and errors:
            op_outcome = "partial"
        elif any_succeeded:
            op_outcome = "succeeded"
        elif errors:
            op_outcome = "failed"
        else:
            op_outcome = "none"

        exec_state = "completed" if any_succeeded or needs_user_input else "failed"
        return TaskReport(
            task_id=brief.task_id,
            profile=profile.name,
            exec_state=exec_state,
            op_outcome=op_outcome,
            facts=facts,
            errors=errors,
            needs_user_input=needs_user_input,
            mutated=any_mutated,
            operation_id=brief.operation_id,
            display_items=display_items,
        )

    return runner
