import asyncio
import copy
import datetime
import inspect
import logging
import time
import uuid
from contextlib import suppress
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set

from agent.services.turn_identity import _digest
from agent.runtime.contracts import (
    BudgetSpec,
    OperationOutcome,
    OperationState,
    ScopeContext,
    TaskBrief,
    TaskExecState,
    TaskReport,
    TurnState,
    WaitMode,
)
from agent.runtime.inbox import SessionInbox
from agent.runtime.store import RuntimeStoreProtocol, utc_now

logger = logging.getLogger(__name__)

ACTIVE_TASK_STATES = ("queued", "running", "cancel_requested")
TERMINAL_TASK_STATES = frozenset({"completed", "failed", "cancelled", "timed_out"})


def derive_operation_id(
    logical_turn_key: str,
    source_message_ids: Sequence[str],
    action_id: str,
    target_ids: Sequence[str] = (),
) -> str:
    sorted_sources = sorted(str(item) for item in source_message_ids)
    sorted_targets = sorted(str(item) for item in target_ids)
    material = "|".join(
        [
            str(logical_turn_key or ""),
            ",".join(sorted_sources),
            str(action_id or ""),
            ",".join(sorted_targets),
        ]
    )
    return _digest(material)


def _report_to_dict(report: TaskReport) -> Dict[str, Any]:
    return {
        "task_id": report.task_id,
        "profile": report.profile,
        "exec_state": report.exec_state,
        "op_outcome": report.op_outcome,
        "delivery_state": report.delivery_state,
        "facts": copy.deepcopy(report.facts),
        "artifacts": copy.deepcopy(report.artifacts),
        "errors": copy.deepcopy(report.errors),
        "needs_user_input": report.needs_user_input,
        "mutated": report.mutated,
        "operation_id": report.operation_id,
        "display_items": copy.deepcopy(report.display_items),
    }


def _doc_to_report(doc: Mapping[str, Any]) -> TaskReport:
    report_data = doc.get("report")
    if isinstance(report_data, Mapping):
        return TaskReport(
            task_id=str(report_data.get("task_id", doc["task_id"])),
            profile=str(report_data.get("profile", doc["profile"])),
            exec_state=doc.get("exec_state", report_data.get("exec_state", "running")),
            op_outcome=doc.get("op_outcome", report_data.get("op_outcome", "none")),
            delivery_state=doc.get(
                "delivery_state", report_data.get("delivery_state", "pending")
            ),
            facts=copy.deepcopy(list(report_data.get("facts") or [])),
            artifacts=copy.deepcopy(list(report_data.get("artifacts") or [])),
            errors=copy.deepcopy(list(report_data.get("errors") or [])),
            needs_user_input=report_data.get("needs_user_input"),
            mutated=bool(report_data.get("mutated", doc.get("mutated", False))),
            operation_id=report_data.get("operation_id", doc.get("operation_id")),
            display_items=copy.deepcopy(list(report_data.get("display_items") or [])),
        )
    return TaskReport(
        task_id=str(doc["task_id"]),
        profile=str(doc["profile"]),
        exec_state=doc.get("exec_state", "queued"),
        op_outcome=doc.get("op_outcome", "none"),
        delivery_state=doc.get("delivery_state", "pending"),
        mutated=bool(doc.get("mutated", False)),
        operation_id=doc.get("operation_id"),
    )


def _operation_state_from_report(report: TaskReport) -> OperationState:
    if report.op_outcome in ("succeeded", "partial"):
        return "committed"
    if report.op_outcome == "outcome_unknown":
        return "outcome_unknown"
    if report.exec_state in ("timed_out", "cancelled"):
        return "outcome_unknown"
    return "failed"


def _runner_accepts_turn_state(runner: Callable[..., Any]) -> bool:
    try:
        sig = inspect.signature(runner)
    except (TypeError, ValueError):
        return False
    positional = [
        param
        for param in sig.parameters.values()
        if param.kind
        in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        )
    ]
    return len(positional) >= 4


class TaskManager:
    def __init__(
        self,
        store: RuntimeStoreProtocol,
        *,
        inbox: Optional[SessionInbox] = None,
        task_lease_ttl_s: float = 300.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.store = store
        self.inbox = inbox
        self.task_lease_ttl_s = task_lease_ttl_s
        self._clock = clock
        self._abort_events: Dict[str, asyncio.Event] = {}
        self._bg_tasks: Dict[str, asyncio.Task[Any]] = {}

    def _effective_timeout(
        self,
        scope: ScopeContext,
        budget: BudgetSpec,
    ) -> float:
        timeout_s = float(budget.tool_timeout_s)
        if scope.monotonic_deadline > 0:
            remaining = scope.monotonic_deadline - time.monotonic()
            timeout_s = min(timeout_s, max(0.0, remaining))
        return max(0.001, timeout_s)

    def _record_pending_operation(
        self,
        scope: ScopeContext,
        brief: TaskBrief,
        operation_id: str,
        task_id: str,
        now_ts: float,
    ) -> tuple[bool, Dict[str, Any]]:
        op_doc = {
            "operation_id": operation_id,
            "conversation_id": scope.conversation_id,
            "user_id": scope.user_id,
            "logical_turn_key": scope.logical_turn_key,
            "action_id": brief.profile,
            "target_ids": list(brief.target_ids),
            "state": "pending",
            "created_at": now_ts,
            "updated_at": now_ts,
            "task_id": task_id,
            "result_summary": None,
            "error": None,
        }
        return self.store.insert_operation_if_absent(op_doc)

    def _finalize_operation(
        self,
        operation_id: str,
        state: OperationState,
        *,
        task_id: str,
        report: Optional[TaskReport] = None,
        error: Optional[str] = None,
    ) -> None:
        summary: Optional[Dict[str, Any]] = None
        if report is not None:
            summary = {
                "exec_state": report.exec_state,
                "op_outcome": report.op_outcome,
                "mutated": report.mutated,
                "fact_count": len(report.facts),
            }
        self.store.update_operation_state(
            operation_id,
            state,
            updated_at=self._clock(),
            result_summary=summary,
            error=error,
            task_id=task_id,
        )

    def _build_task_doc(
        self,
        scope: ScopeContext,
        brief: TaskBrief,
        *,
        task_id: str,
        operation_id: str,
        lease_id: str,
        mutating: bool,
        now_ts: float,
        exec_state: TaskExecState = "running",
    ) -> Dict[str, Any]:
        lease_expires_at = utc_now() + datetime.timedelta(
            seconds=self.task_lease_ttl_s
        )
        return {
            "task_id": task_id,
            "profile": brief.profile,
            "goal": brief.goal,
            "conversation_id": scope.conversation_id,
            "user_id": scope.user_id,
            "actor_user_id": scope.actor_user_id,
            "character_id": scope.character_id,
            "platform": scope.platform,
            "chatroom_name": scope.chatroom_name,
            "logical_turn_key": scope.logical_turn_key,
            "wait_mode": brief.wait_mode,
            "operation_id": operation_id,
            "target_ids": list(brief.target_ids),
            "mutating": mutating,
            "lease_id": lease_id,
            "lease_expires_at": lease_expires_at,
            "exec_state": exec_state,
            "op_outcome": "none",
            "delivery_state": "pending",
            "created_at": now_ts,
            "updated_at": now_ts,
            "report": None,
        }

    def _check_turn_limits(
        self,
        scope: ScopeContext,
        budget: BudgetSpec,
    ) -> Optional[TaskReport]:
        turn_key = scope.logical_turn_key or None
        if turn_key is not None:
            all_turn_tasks = self.store.list_tasks(logical_turn_key=turn_key)
            active_turn_tasks = self.store.list_tasks(
                logical_turn_key=turn_key,
                exec_states=ACTIVE_TASK_STATES,
            )
        else:
            all_turn_tasks = self.store.list_tasks(
                conversation_id=scope.conversation_id
            )
            active_turn_tasks = self.store.list_tasks(
                conversation_id=scope.conversation_id,
                exec_states=ACTIVE_TASK_STATES,
            )
        if len(all_turn_tasks) >= budget.max_tasks_per_turn:
            return TaskReport(
                task_id="",
                profile="",
                exec_state="failed",
                op_outcome="none",
                errors=[
                    {
                        "code": "max_tasks_per_turn_exceeded",
                        "message": f"limit={budget.max_tasks_per_turn}",
                    }
                ],
            )
        if len(active_turn_tasks) >= budget.max_concurrent_tasks:
            return TaskReport(
                task_id="",
                profile="",
                exec_state="failed",
                op_outcome="none",
                errors=[
                    {
                        "code": "concurrency_limit_exceeded",
                        "message": f"limit={budget.max_concurrent_tasks}",
                    }
                ],
            )
        return None

    async def _invoke_runner(
        self,
        runner: Callable[..., Any],
        scope: ScopeContext,
        brief: TaskBrief,
        abort: asyncio.Event,
        turn_state: Optional[TurnState],
        timeout_s: float,
    ) -> Any:
        if _runner_accepts_turn_state(runner):
            call_args = (
                scope,
                turn_state if turn_state is not None else TurnState(),
                brief,
                abort,
            )
        else:
            call_args = (scope, brief, abort)

        if inspect.iscoroutinefunction(runner) or inspect.iscoroutinefunction(
            getattr(runner, "__call__", None)
        ):
            return await asyncio.wait_for(runner(*call_args), timeout=timeout_s)

        result = await asyncio.wait_for(
            asyncio.to_thread(runner, *call_args),
            timeout=timeout_s,
        )
        if inspect.isawaitable(result):
            return await asyncio.wait_for(result, timeout=timeout_s)
        return result

    def _normalize_report(
        self,
        raw: Any,
        *,
        task_id: str,
        profile: str,
        operation_id: str,
        mutating: bool,
    ) -> TaskReport:
        if isinstance(raw, TaskReport):
            if raw.operation_id is not None:
                return raw
            return TaskReport(
                task_id=raw.task_id or task_id,
                profile=raw.profile or profile,
                exec_state=raw.exec_state,
                op_outcome=raw.op_outcome,
                delivery_state=raw.delivery_state,
                facts=copy.deepcopy(raw.facts),
                artifacts=copy.deepcopy(raw.artifacts),
                errors=copy.deepcopy(raw.errors),
                needs_user_input=raw.needs_user_input,
                mutated=raw.mutated,
                operation_id=operation_id,
                display_items=copy.deepcopy(raw.display_items),
            )
        if isinstance(raw, Mapping):
            facts = list(raw.get("facts") or [])
            return TaskReport(
                task_id=task_id,
                profile=profile,
                exec_state="completed",
                op_outcome="succeeded" if mutating else "none",
                facts=copy.deepcopy(facts),
                mutated=bool(raw.get("mutated", mutating)),
                operation_id=operation_id,
            )
        return TaskReport(
            task_id=task_id,
            profile=profile,
            exec_state="completed",
            op_outcome="succeeded" if mutating else "none",
            artifacts=[{"value": raw}] if raw is not None else [],
            mutated=mutating,
            operation_id=operation_id,
        )

    def _timeout_or_cancel_report(
        self,
        *,
        task_id: str,
        profile: str,
        operation_id: str,
        mutating: bool,
        exec_state: TaskExecState,
        code: str,
        message: str,
    ) -> TaskReport:
        outcome: OperationOutcome = "outcome_unknown" if mutating else "failed"
        return TaskReport(
            task_id=task_id,
            profile=profile,
            exec_state=exec_state,
            op_outcome=outcome,
            errors=[{"code": code, "message": message}],
            mutated=False,
            operation_id=operation_id,
        )

    def persist_report(
        self,
        task_id: str,
        report: TaskReport,
        *,
        lease_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        updates = {
            "exec_state": report.exec_state,
            "op_outcome": report.op_outcome,
            "delivery_state": report.delivery_state,
            "mutated": report.mutated,
            "updated_at": self._clock(),
            "report": _report_to_dict(report),
        }
        return self.store.update_task(
            task_id,
            updates,
            expected_lease_id=lease_id,
        )

    def _enqueue_task_report(
        self,
        scope: ScopeContext,
        report: TaskReport,
    ) -> None:
        if self.inbox is None:
            return
        try:
            self.inbox.enqueue(
                event_source="task_report",
                conversation_id=scope.conversation_id,
                actor_user_id=scope.actor_user_id,
                character_id=scope.character_id,
                platform=scope.platform,
                chatroom_name=scope.chatroom_name,
                payload={
                    "task_id": report.task_id,
                    "profile": report.profile,
                    "report": report.to_tool_payload(),
                },
            )
        except Exception:
            logger.exception(
                "Failed to enqueue task_report for task_id=%s",
                report.task_id,
            )

    async def _execute_task(
        self,
        *,
        scope: ScopeContext,
        brief: TaskBrief,
        runner: Callable[..., Any],
        task_id: str,
        operation_id: str,
        lease_id: str,
        abort: asyncio.Event,
        turn_state: Optional[TurnState],
        timeout_s: float,
        mutating: bool,
        enqueue_report: bool,
    ) -> TaskReport:
        try:
            raw = await self._invoke_runner(
                runner,
                scope,
                brief,
                abort,
                turn_state,
                timeout_s,
            )
            if abort.is_set():
                report = self._timeout_or_cancel_report(
                    task_id=task_id,
                    profile=brief.profile,
                    operation_id=operation_id,
                    mutating=mutating,
                    exec_state="cancelled",
                    code="task_cancelled",
                    message="task cancelled during execution",
                )
            else:
                report = self._normalize_report(
                    raw,
                    task_id=task_id,
                    profile=brief.profile,
                    operation_id=operation_id,
                    mutating=mutating,
                )
        except asyncio.TimeoutError:
            abort.set()
            report = self._timeout_or_cancel_report(
                task_id=task_id,
                profile=brief.profile,
                operation_id=operation_id,
                mutating=mutating,
                exec_state="timed_out",
                code="task_timeout",
                message=f"exceeded timeout_s={timeout_s}",
            )
        except asyncio.CancelledError:
            abort.set()
            report = self._timeout_or_cancel_report(
                task_id=task_id,
                profile=brief.profile,
                operation_id=operation_id,
                mutating=mutating,
                exec_state="cancelled",
                code="task_cancelled",
                message="task execution cancelled",
            )
            if mutating:
                self._finalize_operation(
                    operation_id,
                    "outcome_unknown",
                    task_id=task_id,
                    report=report,
                    error="task_cancelled",
                )
            self.persist_report(task_id, report, lease_id=lease_id)
            if enqueue_report:
                self._enqueue_task_report(scope, report)
            self._abort_events.pop(task_id, None)
            self._bg_tasks.pop(task_id, None)
            raise
        except Exception as exc:
            report = TaskReport(
                task_id=task_id,
                profile=brief.profile,
                exec_state="failed",
                op_outcome="failed",
                errors=[{"code": type(exc).__name__, "message": str(exc)}],
                mutated=False,
                operation_id=operation_id,
            )

        if mutating:
            op_state = _operation_state_from_report(report)
            error_msg = (
                report.errors[0].get("message") if report.errors else None
            )
            self._finalize_operation(
                operation_id,
                op_state,
                task_id=task_id,
                report=report,
                error=error_msg,
            )

        self.persist_report(task_id, report, lease_id=lease_id)
        if enqueue_report:
            self._enqueue_task_report(scope, report)
        self._abort_events.pop(task_id, None)
        self._bg_tasks.pop(task_id, None)
        return report

    async def spawn(
        self,
        scope: ScopeContext,
        brief: TaskBrief,
        runner: Callable[..., Any],
        wait_mode: WaitMode = "sync",
        budget: Optional[BudgetSpec] = None,
        mutating: bool = False,
        *,
        turn_state: Optional[TurnState] = None,
    ) -> TaskReport:
        if scope.parent_task_id is not None:
            return TaskReport(
                task_id=brief.task_id,
                profile=brief.profile,
                exec_state="failed",
                op_outcome="none",
                errors=[
                    {
                        "code": "nested_task_disallowed",
                        "message": "v1 task manager is single-level only",
                    }
                ],
                operation_id=brief.operation_id or None,
            )

        effective_budget = budget or BudgetSpec()
        limit_rejection = self._check_turn_limits(scope, effective_budget)
        if limit_rejection is not None:
            return TaskReport(
                task_id=brief.task_id,
                profile=brief.profile,
                exec_state=limit_rejection.exec_state,
                op_outcome=limit_rejection.op_outcome,
                errors=limit_rejection.errors,
                operation_id=brief.operation_id or None,
            )

        task_id = brief.task_id or f"task_{uuid.uuid4().hex[:16]}"
        operation_id = brief.operation_id or derive_operation_id(
            scope.logical_turn_key,
            scope.source_message_ids,
            brief.profile,
            brief.target_ids,
        )
        now_ts = self._clock()

        if mutating:
            inserted, existing_op = self._record_pending_operation(
                scope,
                brief,
                operation_id,
                task_id,
                now_ts,
            )
            if not inserted:
                existing_state = str(existing_op.get("state", "outcome_unknown"))
                if existing_state == "committed":
                    return TaskReport(
                        task_id=str(existing_op.get("task_id") or task_id),
                        profile=brief.profile,
                        exec_state="completed",
                        op_outcome="succeeded",
                        errors=[
                            {
                                "code": "duplicate_operation_committed",
                                "message": f"operation_id={operation_id}",
                            }
                        ],
                        mutated=False,
                        operation_id=operation_id,
                    )
                if existing_state in ("pending", "outcome_unknown"):
                    return TaskReport(
                        task_id=str(existing_op.get("task_id") or task_id),
                        profile=brief.profile,
                        exec_state="failed",
                        op_outcome="outcome_unknown",
                        errors=[
                            {
                                "code": "operation_requires_reconciliation",
                                "message": f"operation_id={operation_id} state={existing_state}",
                            }
                        ],
                        mutated=False,
                        operation_id=operation_id,
                    )
                self.store.update_operation_state(
                    operation_id,
                    "pending",
                    updated_at=now_ts,
                    task_id=task_id,
                )

        lease_id = f"lease_{uuid.uuid4().hex[:16]}"
        resolved_brief = TaskBrief(
            task_id=task_id,
            profile=brief.profile,
            goal=brief.goal,
            inputs=brief.copy_inputs(),
            context_tail=brief.context_tail,
            wait_mode=wait_mode,
            operation_id=operation_id,
            target_ids=brief.target_ids,
        )
        task_doc = self._build_task_doc(
            scope,
            resolved_brief,
            task_id=task_id,
            operation_id=operation_id,
            lease_id=lease_id,
            mutating=mutating,
            now_ts=now_ts,
            exec_state="running",
        )
        self.store.insert_task(task_doc)

        abort = asyncio.Event()
        self._abort_events[task_id] = abort
        timeout_s = self._effective_timeout(scope, effective_budget)

        if wait_mode == "async":
            bg_task = asyncio.create_task(
                self._execute_task(
                    scope=scope,
                    brief=resolved_brief,
                    runner=runner,
                    task_id=task_id,
                    operation_id=operation_id,
                    lease_id=lease_id,
                    abort=abort,
                    turn_state=turn_state,
                    timeout_s=timeout_s,
                    mutating=mutating,
                    enqueue_report=True,
                )
            )
            self._bg_tasks[task_id] = bg_task
            return TaskReport(
                task_id=task_id,
                profile=brief.profile,
                exec_state="running",
                op_outcome="none",
                delivery_state="pending",
                operation_id=operation_id,
            )

        return await self._execute_task(
            scope=scope,
            brief=resolved_brief,
            runner=runner,
            task_id=task_id,
            operation_id=operation_id,
            lease_id=lease_id,
            abort=abort,
            turn_state=turn_state,
            timeout_s=timeout_s,
            mutating=mutating,
            enqueue_report=False,
        )

    def cancel(self, task_id: str) -> Optional[TaskReport]:
        doc = self.store.get_task(task_id)
        if doc is None:
            return None
        current_state = str(doc.get("exec_state", ""))
        if current_state in TERMINAL_TASK_STATES:
            return _doc_to_report(doc)
        abort = self._abort_events.get(task_id)
        if abort is not None:
            abort.set()
        updated = self.store.update_task(
            task_id,
            {"exec_state": "cancel_requested", "updated_at": self._clock()},
        )
        if updated is None:
            return None
        return _doc_to_report(updated)

    def status(self, task_id: str) -> Optional[TaskReport]:
        doc = self.store.get_task(task_id)
        if doc is None:
            return None
        return _doc_to_report(doc)

    def recover_orphaned(
        self,
        max_age_s: float = 300.0,
        now_ts: Optional[float] = None,
    ) -> List[TaskReport]:
        current_ts = float(now_ts) if now_ts is not None else self._clock()
        stale_docs = self.store.list_tasks(exec_states=ACTIVE_TASK_STATES)
        recovered: List[TaskReport] = []
        for doc in stale_docs:
            updated_at = float(doc.get("updated_at", doc.get("created_at", 0.0)))
            if (current_ts - updated_at) < max_age_s:
                continue
            task_id = str(doc["task_id"])
            operation_id = doc.get("operation_id")
            mutating = bool(doc.get("mutating", False))
            report = TaskReport(
                task_id=task_id,
                profile=str(doc["profile"]),
                exec_state="timed_out",
                op_outcome="outcome_unknown",
                delivery_state=doc.get("delivery_state", "pending"),
                errors=[
                    {
                        "code": "orphaned_task_recovered",
                        "message": f"stale for {current_ts - updated_at:.1f}s",
                    }
                ],
                mutated=False,
                operation_id=operation_id,
            )
            if mutating and operation_id:
                existing_op = self.store.get_operation(str(operation_id))
                if existing_op is not None and existing_op.get("state") == "pending":
                    self.store.update_operation_state(
                        str(operation_id),
                        "outcome_unknown",
                        updated_at=current_ts,
                        error="orphaned_task_recovered",
                        task_id=task_id,
                    )
            self.store.update_task(
                task_id,
                {
                    "exec_state": report.exec_state,
                    "op_outcome": report.op_outcome,
                    "updated_at": current_ts,
                    "report": _report_to_dict(report),
                },
            )
            self._abort_events.pop(task_id, None)
            self._bg_tasks.pop(task_id, None)
            recovered.append(report)
        return recovered

    async def await_background_tasks(self) -> None:
        while self._bg_tasks:
            pending = list(self._bg_tasks.values())
            for task in pending:
                with suppress(asyncio.CancelledError):
                    await task

    @property
    def active_background_task_ids(self) -> Set[str]:
        return set(self._bg_tasks.keys())
