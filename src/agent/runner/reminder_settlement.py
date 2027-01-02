import time
from typing import Any, Callable, Mapping, Optional, Sequence

from bson import ObjectId

_SUCCESS_OUTPUT_STATUSES = frozenset({"accepted", "handled", "delivered"})


def _default_dao() -> Any:
    from dao.reminder_dao import ReminderDAO

    return ReminderDAO()


def _lookup_output_doc(db: Any, output_id: str) -> Optional[Mapping[str, Any]]:
    collection = db["outputmessages"]
    doc = collection.find_one({"_id": output_id})
    if doc is None and ObjectId.is_valid(output_id):
        doc = collection.find_one({"_id": ObjectId(output_id)})
    return doc


def _output_covers_reminder(
    output: Mapping[str, Any], reminder: Mapping[str, Any]
) -> bool:
    if output.get("source") == "reminder":
        covered_ids = (output.get("metadata") or {}).get("required_reminder_ids")
        if covered_ids is not None:
            return reminder["reminder_id"] in covered_ids

    title = str(reminder.get("title") or "").strip()
    return bool(
        title
        and output.get("message_type", "text") == "text"
        and title in str(output.get("message") or "").splitlines()
    )


def _reconcile_dispatch(
    dao: Any,
    db: Any,
    reminder: Mapping[str, Any],
    conversation_id: str,
    complete_fn: Callable[[Mapping[str, Any], str], bool],
) -> bool:
    output_ids = reminder["pending_output_ids"]
    outputs = {
        output_id: _lookup_output_doc(db, output_id) or {} for output_id in output_ids
    }
    if any(doc.get("status") == "pending" for doc in outputs.values()):
        return False

    required_ids = reminder.get("required_output_ids")
    if required_ids is None:
        required_ids = [
            output_id
            for output_id, doc in outputs.items()
            if _output_covers_reminder(doc, reminder)
        ]
    if required_ids and all(
        outputs[output_id].get("status") in _SUCCESS_OUTPUT_STATUSES
        for output_id in required_ids
    ):
        return complete_fn(reminder, conversation_id)

    reason = (
        "reminder_payload_unverified"
        if not required_ids
        and any(
            doc.get("status") in _SUCCESS_OUTPUT_STATUSES for doc in outputs.values()
        )
        else "channel_failed"
    )
    return dao.record_delivery_failure(
        reminder["reminder_id"], reason, pending_output_ids=output_ids
    )["ok"]


def settle_or_await_reminders(
    reminders: Sequence[Mapping[str, Any]],
    resp_messages: Sequence[Mapping[str, Any]],
    conversation_id: str,
    *,
    db: Any = None,
    complete_fn: Callable[[Mapping[str, Any], str], bool],
    dao_factory: Optional[Callable[[], Any]] = None,
) -> str:
    dao = (dao_factory or _default_dao)()
    try:
        target_db = db if db is not None else dao.db
        output_ids = list(
            dict.fromkeys(
                str(message["_id"])
                for message in resp_messages
                if isinstance(message, Mapping) and message.get("_id") is not None
            )
        )
        outputs = {
            output_id: _lookup_output_doc(target_db, output_id) or {}
            for output_id in output_ids
        }

        now_ts = int(time.time())
        dispatches = []
        for reminder in reminders:
            reminder_id = reminder["reminder_id"]
            if not output_ids:
                dao.record_delivery_failure(reminder_id, "outbox_missing")
                continue
            required_ids = (
                output_ids
                if len(reminders) == 1
                else [
                    output_id
                    for output_id, doc in outputs.items()
                    if _output_covers_reminder(doc, reminder)
                ]
            )
            if dao.mark_dispatching(
                reminder_id, output_ids, now_ts=now_ts, required_output_ids=required_ids
            ):
                dispatches.append(
                    {
                        **reminder,
                        "pending_output_ids": output_ids,
                        "required_output_ids": required_ids,
                    }
                )

        for reminder in dispatches:
            _reconcile_dispatch(dao, target_db, reminder, conversation_id, complete_fn)

        if any(
            dao.collection.find_one(
                {
                    "reminder_id": reminder["reminder_id"],
                    "status": "dispatching",
                    "pending_output_ids": output_ids,
                },
                {"_id": 1},
            )
            for reminder in dispatches
        ):
            return "awaiting_receipt"
        return "settled"
    finally:
        dao.close()


def settle_reminders_for_outputmessage(
    output_id: Any,
    receipt_state: str,
    *,
    db: Any = None,
    complete_fn: Optional[Callable[[Mapping[str, Any], str], bool]] = None,
    dao_factory: Optional[Callable[[], Any]] = None,
) -> int:
    """Reconcile a callback against the stored outbox state."""
    del receipt_state
    if output_id is None:
        return 0
    if complete_fn is None:
        from agent.runner.agent_background_handler import _handle_reminder_completion

        complete_fn = _handle_reminder_completion

    dao = (dao_factory or _default_dao)()
    try:
        target_db = db if db is not None else dao.db
        candidates = dao.collection.find(
            {"status": "dispatching", "pending_output_ids": str(output_id)}
        )
        return sum(
            _reconcile_dispatch(
                dao,
                target_db,
                reminder,
                reminder.get("conversation_id", ""),
                complete_fn,
            )
            for reminder in candidates
        )
    finally:
        dao.close()
