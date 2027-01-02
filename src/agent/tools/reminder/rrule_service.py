import datetime
import json
import time
import uuid
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from agent.services.reminder_snapshot import resolve_snapshot_id
from util.log_util import get_logger
from util.rrule_util import (
    RRuleError,
    compute_next_occurrences,
    format_local_dtstart,
    format_occurrences_local,
    format_rrule_label,
    parse_local_dtstart,
    validate_rrule,
)
from util.timezone_util import resolve_tz

logger = get_logger(__name__)

_UNIT_SECONDS = {
    "minute": 60,
    "hour": 3600,
    "day": 86400,
    "week": 604800,
}
_MIN_RELATIVE_SECONDS = 180
_MIN_RELATIVE_MINUTES = 3


def _enrich_doc(doc: Mapping[str, Any], tz: str, now_ts: int) -> Dict[str, Any]:
    out = dict(doc)
    out.pop("_id", None)
    doc_tz = str(out.get("timezone") or tz)
    ts = out.get("next_trigger_time")
    rrule_str = out.get("rrule")
    dtstart = out.get("dtstart")
    if ts is not None:
        out["display_time"] = format_occurrences_local([int(ts)], doc_tz)[0]
    if rrule_str:
        out["rule_label"] = format_rrule_label(str(rrule_str))
        if dtstart:
            try:
                upcoming = compute_next_occurrences(
                    str(dtstart),
                    doc_tz,
                    str(rrule_str),
                    after_ts=now_ts - 1,
                    count=3,
                )
                out["next_occurrences"] = format_occurrences_local(upcoming, doc_tz)
            except RRuleError:
                out["next_occurrences"] = []
    elif ts is not None:
        out["next_occurrences"] = [out["display_time"]]
    return out


class RRuleReminderService:
    def __init__(
        self,
        *,
        user_id: str,
        character_id: str,
        conversation_id: str,
        base_timestamp: Optional[int] = None,
        session_state: Optional[dict] = None,
        dao: Any = None,
    ) -> None:
        from dao.reminder_dao import ReminderDAO

        self.user_id = str(user_id or "")
        self.character_id = str(character_id or "")
        self.conversation_id = str(conversation_id or "")
        self.base_timestamp = int(base_timestamp or time.time())
        self.session_state = session_state or {}
        self.timezone = str(
            (self.session_state.get("user") or {}).get("timezone") or "Asia/Shanghai"
        )
        self.dao = dao if dao is not None else ReminderDAO()

    def _undo_op_id(self) -> str:
        return f"op_{uuid.uuid4().hex[:12]}"

    def _resolve_target_from_snapshot(
        self, target_id: Optional[str]
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        conv_info = (
            (self.session_state or {})
            .get("conversation", {})
            .get("conversation_info", {})
        )
        snapshot = conv_info.get("reminder_snapshot")
        if not isinstance(snapshot, dict):
            return None, {
                "ok": False,
                "reason": "snapshot_unavailable",
                "error": "No active reminder snapshot available for this turn.",
            }
        full_id = resolve_snapshot_id(snapshot, target_id)
        if full_id is None:
            return None, {
                "ok": False,
                "reason": "id_not_in_snapshot",
                "needs_confirmation": True,
                "error": f"target_id {target_id!r} is not in the current active reminder snapshot.",
            }
        doc = self.dao.get_reminder_by_id(full_id)
        if not doc or doc.get("status") != "active":
            return None, {
                "ok": False,
                "reason": "target_gone",
                "error": "Reminder is no longer active.",
            }
        return doc, None

    def _compute_schedule(
        self,
        *,
        time_kind: Optional[str],
        relative: Optional[Mapping[str, Any]],
        dtstart: Optional[str],
        rrule: Optional[str],
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        kind = str(time_kind or "").strip().lower()
        if not kind:
            if rrule:
                kind = "recurring"
            elif relative:
                kind = "relative"
            elif dtstart:
                kind = "local_once"
            else:
                kind = "inbox"

        zone = resolve_tz(self.timezone)
        if kind == "inbox":
            return {
                "time_kind": "inbox",
                "dtstart": None,
                "rrule": None,
                "next_trigger_time": None,
                "list_id": "inbox",
                "next_occurrences": [],
            }, None

        if kind == "relative":
            if not isinstance(relative, Mapping):
                return None, {
                    "ok": False,
                    "reason": "missing_relative",
                    "error": "time_kind='relative' requires relative={amount, unit}.",
                }
            try:
                amount = float(relative["amount"])
            except Exception:
                return None, {
                    "ok": False,
                    "reason": "invalid_relative",
                    "error": f"Invalid relative amount: {relative!r}",
                }
            unit = str(relative.get("unit") or "").strip().lower()
            if unit not in _UNIT_SECONDS or amount <= 0:
                return None, {
                    "ok": False,
                    "reason": "invalid_relative",
                    "min_minutes": _MIN_RELATIVE_MINUTES,
                    "error": f"Unsupported relative spec: {relative!r}. Use minute/hour/day/week with positive amount (minimum 3 minutes).",
                }
            delta_seconds = int(round(amount * _UNIT_SECONDS[unit]))
            if delta_seconds < _MIN_RELATIVE_SECONDS:
                return None, {
                    "ok": False,
                    "reason": "duration_too_short",
                    "min_minutes": _MIN_RELATIVE_MINUTES,
                    "error": "Minimum reminder delay is 3 minutes (180 seconds). Do not create or silently round it; tell the user the minimum is 3 minutes and ask if they want to adjust.",
                }
            target_ts = int(self.base_timestamp + delta_seconds)
            return {
                "time_kind": "relative",
                "dtstart": None,
                "rrule": None,
                "next_trigger_time": target_ts,
                "list_id": "default",
                "next_occurrences": format_occurrences_local([target_ts], self.timezone),
            }, None

        if kind == "local_once":
            if not dtstart:
                return None, {
                    "ok": False,
                    "reason": "missing_dtstart",
                    "error": "time_kind='local_once' requires local dtstart YYYY-MM-DDTHH:MM:SS.",
                }
            try:
                start_naive = parse_local_dtstart(dtstart)
            except RRuleError as exc:
                return None, {"ok": False, "reason": exc.code, "error": exc.message}
            norm_dtstart = format_local_dtstart(start_naive)
            target_ts = int(start_naive.replace(tzinfo=zone).timestamp())
            roundtrip_naive = datetime.datetime.fromtimestamp(target_ts, zone).replace(tzinfo=None)
            dst_adjusted = roundtrip_naive != start_naive
            if target_ts < self.base_timestamp:
                now_local = format_occurrences_local([self.base_timestamp], self.timezone)[0]
                received_local = format_occurrences_local([target_ts], self.timezone)[0]
                return None, {
                    "ok": False,
                    "reason": "time_in_past",
                    "received_dtstart": norm_dtstart,
                    "received_local_time": received_local,
                    "current_local_time": now_local,
                    "timezone": self.timezone,
                    "error": (
                        f"dtstart {norm_dtstart} ({received_local}) is in the past; "
                        f"current local time is {now_local}. Check the year/date/time and pass a future local dtstart."
                    ),
                }
            if target_ts < self.base_timestamp + _MIN_RELATIVE_SECONDS:
                now_local = format_occurrences_local([self.base_timestamp], self.timezone)[0]
                received_local = format_occurrences_local([target_ts], self.timezone)[0]
                return None, {
                    "ok": False,
                    "reason": "duration_too_short",
                    "min_minutes": _MIN_RELATIVE_MINUTES,
                    "received_dtstart": norm_dtstart,
                    "received_local_time": received_local,
                    "current_local_time": now_local,
                    "delta_seconds": int(target_ts - self.base_timestamp),
                    "error": (
                        f"Minimum reminder delay is 3 minutes (180 seconds); "
                        f"got {norm_dtstart} ({received_local}) vs current {now_local}. "
                        "Do not create or silently round it; tell the user the minimum is 3 minutes and ask if they want to adjust."
                    ),
                }
            sched_out: Dict[str, Any] = {
                "time_kind": "local_once",
                "dtstart": norm_dtstart,
                "rrule": None,
                "next_trigger_time": target_ts,
                "list_id": "default",
                "next_occurrences": format_occurrences_local([target_ts], self.timezone),
            }
            if dst_adjusted:
                sched_out["dst_adjusted"] = True
                sched_out["effective_local_time"] = sched_out["next_occurrences"][0]
            return sched_out, None

        if kind == "recurring":
            if not rrule:
                return None, {
                    "ok": False,
                    "reason": "missing_rrule",
                    "error": "time_kind='recurring' requires an RFC 5545 rrule string.",
                }
            try:
                assumed_from: Optional[str] = None
                effective_rrule = str(rrule)
                raw_upper = effective_rrule.strip().upper()
                if (
                    raw_upper in ("FREQ=MONTHLY", "RRULE:FREQ=MONTHLY")
                    and dtstart
                ):
                    start_naive = parse_local_dtstart(dtstart)
                    effective_rrule = f"FREQ=MONTHLY;BYMONTHDAY={start_naive.day}"
                    assumed_from = f"monthly_day={start_naive.day}"
                norm_rrule, rrule_parts = validate_rrule(effective_rrule)
                if dtstart:
                    start_naive = parse_local_dtstart(dtstart)
                else:
                    return None, {
                        "ok": False,
                        "reason": "missing_dtstart",
                        "error": "time_kind='recurring' requires local dtstart YYYY-MM-DDTHH:MM:SS anchoring the wall-clock start.",
                    }
                norm_dtstart = format_local_dtstart(start_naive)
                start_ts = int(start_naive.replace(tzinfo=zone).timestamp())
                dst_adjusted = (
                    datetime.datetime.fromtimestamp(start_ts, zone).replace(tzinfo=None)
                    != start_naive
                )
                preview_count = 6 if ("COUNT" in rrule_parts or "UNTIL" in rrule_parts) else 3
                upcoming = compute_next_occurrences(
                    norm_dtstart,
                    self.timezone,
                    norm_rrule,
                    after_ts=self.base_timestamp - 1,
                    count=preview_count,
                )
            except RRuleError as exc:
                return None, {"ok": False, "reason": exc.code, "error": exc.message}
            if not upcoming:
                return None, {
                    "ok": False,
                    "reason": "no_future_occurrence",
                    "error": "The given dtstart and rrule produce no future occurrence.",
                }
            rec_out: Dict[str, Any] = {
                "time_kind": "recurring",
                "dtstart": norm_dtstart,
                "rrule": norm_rrule,
                "next_trigger_time": upcoming[0],
                "list_id": "default",
                "next_occurrences": format_occurrences_local(upcoming, self.timezone),
            }
            if assumed_from:
                rec_out["assumed_from"] = assumed_from
            if dst_adjusted:
                rec_out["dst_adjusted"] = True
                rec_out["effective_local_time"] = rec_out["next_occurrences"][0]
            return rec_out, None

        return None, {
            "ok": False,
            "reason": "invalid_time_kind",
            "error": f"Unsupported time_kind: {time_kind!r}. Use relative/local_once/recurring/inbox.",
        }

    def create(
        self,
        *,
        title: Optional[str] = None,
        time_kind: Optional[str] = None,
        relative: Optional[Mapping[str, Any]] = None,
        dtstart: Optional[str] = None,
        rrule: Optional[str] = None,
        **_: Any,
    ) -> Dict[str, Any]:
        clean_title = str(title or "").strip()
        if not clean_title:
            return {"ok": False, "reason": "missing_title", "error": "title is required."}

        sched, err = self._compute_schedule(
            time_kind=time_kind,
            relative=relative,
            dtstart=dtstart,
            rrule=rrule,
        )
        if err is not None:
            return err
        assert sched is not None

        now_ts = int(time.time())
        doc: Dict[str, Any] = {
            "reminder_id": str(uuid.uuid4()),
            "user_id": self.user_id,
            "character_id": self.character_id,
            "conversation_id": self.conversation_id,
            "title": clean_title,
            "timezone": self.timezone,
            "time_kind": sched["time_kind"],
            "dtstart": sched["dtstart"],
            "rrule": sched["rrule"],
            "next_trigger_time": sched["next_trigger_time"],
            "list_id": sched["list_id"],
            "status": "active",
            "triggered_count": 0,
            "created_at": now_ts,
            "updated_at": now_ts,
        }
        try:
            self.dao.create_reminder(doc)
        except Exception as exc:
            logger.error(f"Failed to create reminder: {exc}")
            return {"ok": False, "reason": "db_write_failed", "error": str(exc)}

        create_res: Dict[str, Any] = {
            "ok": True,
            "status": "created",
            "reminder_id": doc["reminder_id"],
            "title": clean_title,
            "time_kind": doc["time_kind"],
            "timezone": doc["timezone"],
            "dtstart": doc["dtstart"],
            "rrule": doc["rrule"],
            "rule_label": format_rrule_label(doc["rrule"]),
            "next_trigger_time": doc["next_trigger_time"],
            "next_occurrences": sched["next_occurrences"],
        }
        if doc["time_kind"] == "inbox":
            create_res["untimed"] = True
            create_res["will_trigger"] = False
            create_res["note"] = "Untimed inbox task saved without a trigger time; it will NOT fire automatically."
        if sched.get("assumed_from"):
            create_res["assumed_from"] = sched["assumed_from"]
        if sched.get("dst_adjusted"):
            create_res["dst_adjusted"] = True
            create_res["effective_local_time"] = sched.get("effective_local_time")
        return create_res

    def update_by_id(
        self,
        *,
        target_id: Optional[str],
        new_title: Optional[str] = None,
        time_kind: Optional[str] = None,
        relative: Optional[Mapping[str, Any]] = None,
        dtstart: Optional[str] = None,
        rrule: Optional[str] = None,
        **_: Any,
    ) -> Dict[str, Any]:
        doc, err = self._resolve_target_from_snapshot(target_id)
        if err is not None:
            return err
        assert doc is not None

        updates: Dict[str, Any] = {}
        if new_title and str(new_title).strip():
            updates["title"] = str(new_title).strip()

        changing_time = any(x is not None for x in (time_kind, relative, dtstart, rrule))
        next_occurrences: List[str] = []
        if changing_time:
            eff_rrule = rrule if rrule is not None else doc.get("rrule")
            if eff_rrule == "":
                eff_rrule = None
            eff_dtstart = dtstart if dtstart is not None else doc.get("dtstart")
            eff_kind = time_kind
            if eff_kind is None:
                if eff_rrule:
                    eff_kind = "recurring"
                elif relative is not None:
                    eff_kind = "relative"
                elif eff_dtstart:
                    eff_kind = "local_once"
                else:
                    eff_kind = doc.get("time_kind")
            sched, sched_err = self._compute_schedule(
                time_kind=eff_kind,
                relative=relative,
                dtstart=eff_dtstart,
                rrule=eff_rrule,
            )
            if sched_err is not None:
                return sched_err
            assert sched is not None
            updates.update(
                {
                    "time_kind": sched["time_kind"],
                    "dtstart": sched["dtstart"],
                    "rrule": sched["rrule"],
                    "next_trigger_time": sched["next_trigger_time"],
                    "list_id": sched["list_id"],
                }
            )
            next_occurrences = sched["next_occurrences"]

        if not updates:
            return {
                "ok": False,
                "reason": "no_changes",
                "error": "No fields to update were provided.",
            }

        updates["updated_at"] = int(time.time())
        try:
            ok = self.dao.update_reminder(doc["reminder_id"], updates)
        except Exception as exc:
            logger.error(f"Failed to update reminder: {exc}")
            return {"ok": False, "reason": "db_write_failed", "error": str(exc)}
        if not ok:
            return {"ok": False, "reason": "update_failed", "error": "Reminder update did not modify document."}

        merged = {**doc, **updates}
        enriched = _enrich_doc(merged, self.timezone, self.base_timestamp)
        return {
            "ok": True,
            "status": "updated",
            "reminder_id": doc["reminder_id"],
            "title": merged["title"],
            "time_kind": merged.get("time_kind"),
            "timezone": merged.get("timezone"),
            "dtstart": merged.get("dtstart"),
            "rrule": merged.get("rrule"),
            "rule_label": format_rrule_label(merged.get("rrule")),
            "next_trigger_time": merged.get("next_trigger_time"),
            "next_occurrences": next_occurrences or enriched.get("next_occurrences") or [],
        }

    def delete_by_id(self, *, target_id: Optional[str], **_: Any) -> Dict[str, Any]:
        doc, err = self._resolve_target_from_snapshot(target_id)
        if err is not None:
            return err
        assert doc is not None
        try:
            archived = self.dao.archive_reminder(
                doc["reminder_id"], self._undo_op_id(), self.base_timestamp
            )
        except Exception as exc:
            logger.error(f"Failed to delete reminder: {exc}")
            return {"ok": False, "reason": "db_write_failed", "error": str(exc)}
        if archived is None:
            return {"ok": False, "reason": "target_gone", "error": "Reminder is no longer active."}
        return {
            "ok": True,
            "status": "deleted",
            "deleted_count": 1,
            "reminder_id": doc["reminder_id"],
            "title": doc.get("title"),
        }

    def _parse_filter_bound(
        self, value: Any, *, end_of_day: bool = False
    ) -> Optional[int]:
        if value is None or value == "":
            return None
        if isinstance(value, (int, float)):
            return int(value)
        text = str(value).strip()
        if not text:
            return None
        if text.isdigit():
            return int(text)
        from util.time_util import str2timestamp

        if len(text) == 10 and text[4] == "-" and text[7] == "-":
            suffix = " 23:59:59" if end_of_day else " 00:00:00"
            return str2timestamp(text + suffix, tz=self.timezone)
        return str2timestamp(text, tz=self.timezone)

    def filter(
        self,
        *,
        status: Optional[Any] = None,
        reminder_type: Optional[str] = None,
        keyword: Optional[str] = None,
        trigger_after: Optional[Any] = None,
        trigger_before: Optional[Any] = None,
        **_: Any,
    ) -> Dict[str, Any]:
        status_list: Optional[List[str]] = None
        if isinstance(status, (list, tuple)):
            status_list = [str(s) for s in status]
        elif isinstance(status, str) and status.strip():
            try:
                parsed = json.loads(status)
                status_list = [str(s) for s in parsed] if isinstance(parsed, list) else [str(parsed)]
            except json.JSONDecodeError:
                status_list = [status.strip()]
        after_ts = self._parse_filter_bound(trigger_after, end_of_day=False)
        before_ts = self._parse_filter_bound(trigger_before, end_of_day=True)
        eff_type = str(reminder_type).strip().lower() if reminder_type else None
        try:
            docs = self.dao.filter_reminders(
                user_id=self.user_id,
                status_list=status_list,
                reminder_type=eff_type,
                keyword=keyword,
                trigger_after=after_ts,
                trigger_before=before_ts,
            )
        except Exception as exc:
            logger.error(f"Failed to filter reminders: {exc}")
            return {"ok": False, "reason": "db_read_failed", "error": str(exc)}
        reminders = [_enrich_doc(d, self.timezone, self.base_timestamp) for d in docs]
        return {
            "ok": True,
            "status": "success",
            "reminders": reminders,
            "count": len(reminders),
            "timezone": self.timezone,
        }

    def batch(self, *, operations: Any, **_: Any) -> Dict[str, Any]:
        if isinstance(operations, str):
            try:
                ops_list = json.loads(operations)
            except json.JSONDecodeError as exc:
                return {"ok": False, "reason": "invalid_operations", "error": str(exc)}
        elif isinstance(operations, (list, tuple)):
            ops_list = list(operations)
        else:
            return {"ok": False, "reason": "invalid_operations", "error": "operations must be a list."}

        results: List[Dict[str, Any]] = []
        succeeded = 0
        failed = 0
        for op in ops_list:
            if not isinstance(op, Mapping):
                results.append({"ok": False, "error": "operation must be an object"})
                failed += 1
                continue
            action = str(op.get("action") or "")
            if action == "create":
                res = self.create(**op)
            elif action == "update":
                res = self.update_by_id(**op)
            elif action == "delete":
                res = self.delete_by_id(**op)
            else:
                res = {"ok": False, "reason": "unsupported_action", "error": f"Unknown action: {action}"}
            res.setdefault("action", action)
            results.append(res)
            if res.get("ok"):
                succeeded += 1
            else:
                failed += 1

        return {
            "ok": succeeded > 0 or (len(ops_list) == 0),
            "status": "success" if failed == 0 else ("partial" if succeeded > 0 else "failed"),
            "total": len(ops_list),
            "succeeded": succeeded,
            "failed": failed,
            "results": results,
        }

    def ask_which(
        self,
        *,
        intent: Optional[str] = None,
        candidate_ids: Optional[Sequence[str]] = None,
        **_: Any,
    ) -> Dict[str, Any]:
        candidates: List[Dict[str, Any]] = []
        for cid in candidate_ids or ():
            doc, err = self._resolve_target_from_snapshot(cid)
            if err is None and doc is not None:
                candidates.append(_enrich_doc(doc, self.timezone, self.base_timestamp))
        return {
            "ok": True,
            "status": "needs_clarification",
            "needs_confirmation": True,
            "intent": intent,
            "candidates": candidates,
        }

    def undo_last(self) -> Dict[str, Any]:
        try:
            restored = self.dao.restore_latest_undo(self.user_id, self.base_timestamp)
        except Exception as exc:
            logger.error(f"Failed to undo reminder: {exc}")
            return {"ok": False, "reason": "db_write_failed", "error": str(exc)}
        if not restored:
            return {"ok": False, "reason": "nothing_to_undo", "error": "No recent operation available to undo."}
        reanchored = False
        trigger_time_passed = False
        nxt = restored.get("next_trigger_time")
        if nxt is not None and int(nxt) <= int(self.base_timestamp):
            if restored.get("rrule") and restored.get("dtstart"):
                try:
                    upcoming = compute_next_occurrences(
                        str(restored["dtstart"]),
                        restored.get("timezone") or self.timezone,
                        str(restored["rrule"]),
                        after_ts=int(self.base_timestamp) - 1,
                        count=1,
                    )
                except RRuleError:
                    upcoming = []
                if upcoming:
                    self.dao.update_reminder(
                        str(restored["reminder_id"]),
                        {"next_trigger_time": upcoming[0], "updated_at": int(time.time())},
                    )
                    restored = dict(restored)
                    restored["next_trigger_time"] = upcoming[0]
                    reanchored = True
            else:
                trigger_time_passed = True
        enriched = _enrich_doc(restored, self.timezone, self.base_timestamp)
        out: Dict[str, Any] = {
            "ok": True,
            "status": "undone",
            "reminder": enriched,
            "restored_reminders": [enriched],
        }
        if reanchored:
            out["reanchored"] = True
        if trigger_time_passed:
            out["trigger_time_passed"] = True
        return out

    def close(self) -> None:
        close_fn = getattr(self.dao, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                pass
