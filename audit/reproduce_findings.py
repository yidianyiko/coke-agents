# -*- coding: utf-8 -*-
"""Independent audit reproductions (2027-01-01).

Deterministic, no MongoDB, no LLM, no network. Each check prints
CONFIRMED-BUG when the current code exhibits the finding and FIXED
when it no longer does. Run from repo root:

    PYTHONPATH=src python3 audit/reproduce_findings.py
"""
import copy
import sys
import time
from datetime import datetime, timedelta

sys.path.insert(0, "src")
sys.path.insert(0, ".")

RESULTS = []


def report(fid, title, confirmed, detail):
    RESULTS.append((fid, confirmed))
    print(f"[{'CONFIRMED-BUG' if confirmed else 'FIXED'}] {fid} {title}")
    print(f"    {detail}")


# ---------- shared fakes ----------
class FakeDAO:
    def __init__(self):
        self.docs = {}
        self.archived = {}

    def create_reminder(self, d):
        self.docs[d["reminder_id"]] = copy.deepcopy(d)
        return d["reminder_id"]

    def get_reminder_by_id(self, rid):
        d = self.docs.get(rid)
        return copy.deepcopy(d) if d else None

    def update_reminder(self, rid, upd):
        if rid not in self.docs:
            return False
        new = dict(self.docs[rid])
        new.update(upd)
        changed = new != self.docs[rid]
        self.docs[rid] = new
        return changed

    def archive_reminder(self, rid, op, at):
        d = self.docs.pop(rid, None)
        if not d:
            return None
        d = dict(d)
        d["undo_op_id"] = op
        d["undo_kind"] = "delete"
        d["undo_at"] = at
        self.archived[rid] = d
        return d

    def restore_latest_undo(self, user_id, now_ts, window_seconds=600):
        cands = [d for d in self.archived.values()
                 if d["user_id"] == user_id and d["undo_at"] >= now_ts - window_seconds]
        if not cands:
            return None
        d = max(cands, key=lambda x: x["undo_at"])
        restored = {k: v for k, v in d.items()
                    if k not in ("undo_op_id", "undo_kind", "undo_at")}
        self.docs[d["reminder_id"]] = restored
        del self.archived[d["reminder_id"]]
        return restored

    def filter_reminders(self, user_id=None, status_list=None, keyword=None, **k):
        return [copy.deepcopy(d) for d in self.docs.values()
                if d["user_id"] == user_id and (not status_list or d["status"] in status_list)]

    def close(self):
        pass


def main():
    from util.rrule_util import compute_next_occurrences, format_occurrences_local, validate_rrule, RRuleError
    from util.timezone_util import resolve_tz, normalize_timezone
    from util.time_util import str2timestamp
    from agent.tools.reminder.rrule_service import RRuleReminderService
    from agent.services.reminder_snapshot import build_snapshot
    from agent.services.fact_envelope import facts_from_reminder_result, validate_facts
    from agent.workflows.post_analyze_workflow import PostAnalyzeWorkflow

    tz = "Asia/Shanghai"
    zone = resolve_tz(tz)
    base = int(datetime(2027, 1, 15, 9, 0, tzinfo=zone).timestamp())

    # F7 monthly-31 skips short months silently
    occ = compute_next_occurrences(
        "2027-01-31T09:00:00", tz, "FREQ=MONTHLY;BYMONTHDAY=31",
        after_ts=int(datetime(2027, 1, 31, 9, tzinfo=zone).timestamp()), count=3)
    shown = format_occurrences_local(occ, tz)
    report("F7", "monthly BYMONTHDAY=31 skips Feb/Apr/...",
           shown[0].startswith("2027-03-31"), f"next after 2027-01-31 = {shown}")

    # F9 DST gap: nonexistent wall time silently shifts
    ny = resolve_tz("America/New_York")
    ts = int(datetime(2027, 3, 14, 2, 30).replace(tzinfo=ny).timestamp())
    shown = format_occurrences_local([ts], "America/New_York")
    report("F9", "DST-gap 02:30 becomes 03:30",
           shown[0].startswith("2027-03-14 03:30"), f"2027-03-14 02:30 NY -> {shown}")

    # F9b invalid tz silently falls back to Asia/Shanghai; UTC+5:30 unusable
    fallback = str(resolve_tz("Bogus/Zone"))
    norm_in, reason_in = normalize_timezone("UTC+5:30")
    report("F9b", "invalid tz -> Shanghai; UTC+5:30 rejected",
           fallback == "Asia/Shanghai" and norm_in is None,
           f"resolve(Bogus)={fallback}; normalize(UTC+5:30)=({norm_in},{reason_in})")

    # service + fake dao
    dao = FakeDAO()
    docs = [
        {"reminder_id": "aaaaaaaa-1111", "user_id": "u1", "status": "active",
         "title": "每天喝水", "next_trigger_time": base + 3600, "timezone": tz,
         "time_kind": "recurring", "dtstart": "2027-01-15T10:00:00", "rrule": "FREQ=DAILY"},
        {"reminder_id": "bbbbbbbb-2222", "user_id": "u1", "status": "active",
         "title": "开会", "next_trigger_time": base + 7200, "timezone": tz,
         "time_kind": "local_once", "dtstart": "2027-01-15T11:00:00", "rrule": None},
    ]
    for d in docs:
        dao.docs[d["reminder_id"]] = copy.deepcopy(d)
    snap = build_snapshot(docs, "turn1", tz)
    state = {"user": {"timezone": tz},
             "conversation": {"conversation_info": {"reminder_snapshot": snap}}}
    svc = RRuleReminderService(user_id="u1", character_id="c1", conversation_id="conv1",
                               base_timestamp=base, session_state=state, dao=dao)

    # F1 fact-envelope contract mismatch on the real service shapes
    res_u = svc.update_by_id(target_id="aaaaaaaa", new_title="每天多喝水")
    f_u = facts_from_reminder_result("update", res_u)
    res_d = svc.delete_by_id(target_id="bbbbbbbb")
    f_d = facts_from_reminder_result("delete", res_d)
    svc.undo_last()
    broken = (
        res_u.get("ok") and f_u and f_u["status"] == "empty" and f_u["counts"]["affected"] == 0
    ) or (
        res_d.get("ok") and f_d and validate_facts(f_d)
    )
    report("F1", "DB update/delete succeed but facts say empty/no-items",
           bool(broken),
           f"update ok=True -> facts status={f_u and f_u['status']} affected={f_u and f_u['counts']}; "
           f"delete violations={validate_facts(f_d) if f_d else None}")

    # F10/F14 service-level rejections reached via LLM-shaped calls
    res_m = svc.create(title="每月交房租", time_kind="recurring",
                       dtstart="2027-02-15T20:00:00", rrule="FREQ=MONTHLY")
    report("F10", "monthly without day rejected at service (prompt says default to today)",
           res_m.get("reason") == "missing_month_day", f"create -> {res_m}")
    res_s = svc.create(title="一分钟后叫我", time_kind="relative",
                       relative={"amount": 1, "unit": "minute"})
    report("F14", "1-minute reminder refused (minimum 3 minutes)",
           res_s.get("reason") == "duration_too_short", f"create -> {res_s}")

    # F11 inbox create reports success with no trigger time
    res_i = svc.create(title="买牛奶", time_kind="inbox")
    report("F11", "inbox create ok=True with next_trigger_time=None (never fires)",
           bool(res_i.get("ok")) and res_i.get("next_trigger_time") is None,
           f"create -> status={res_i.get('status')} next={res_i.get('next_trigger_time')}")

    # F3 future-time parsing: prompt's primary format unparseable; quiet hour accepted in CN format
    iso = str2timestamp("2027-01-02 01:00", tz=tz)
    wf = PostAnalyzeWorkflow.__new__(PostAnalyzeWorkflow)
    now_local = datetime.now(zone)
    quiet = (now_local + timedelta(days=1)).replace(hour=1, minute=0, second=0, microsecond=0)
    st = {"user": {"timezone": tz}, "message_source": "user",
          "conversation": {"conversation_info": {"future": {}}}}
    wf._handle_future_response(
        {"FutureResponse": {"FutureResponseTime": quiet.strftime("%Y年%m月%d日%H时%M分"),
                            "FutureResponseAction": "叫他起床"}}, st)
    fut = st["conversation"]["conversation_info"]["future"]
    report("F3", "ISO future time -> None (zombie); CN-format 01:00 quiet hour accepted",
           iso is None and fut.get("timestamp") is not None and fut.get("timestamp") > int(time.time()),
           f"str2timestamp('2027-01-02 01:00')={iso}; future={fut}")

    # F8 snapshot-unavailable masquerades as empty
    from agent.runtime.factory import _format_snapshot_summary

    class Scope:
        user_id = "u1"; logical_turn_key = "k"; user_timezone = tz

    class TS:
        reminder_snapshot = {}

    class BadDAO:
        def find_reminders_by_user(self, *a, **k): raise RuntimeError("mongo down")
        def close(self): pass

    class EmptyDAO:
        def find_reminders_by_user(self, *a, **k): return []
        def close(self): pass

    class Sess:
        def __init__(self, d): self.scope = Scope(); self.turn_state = TS(); self._d = d
        def _reminder_dao_factory(self): return self._d

    bad_text = _format_snapshot_summary(Sess(BadDAO()))
    empty_text = _format_snapshot_summary(Sess(EmptyDAO()))
    report("F8", "DAO failure snapshot text identical to genuine empty",
           bad_text == empty_text, f"both -> {bad_text!r}")

    # F4 gate burst: only first aggregated message is presented as the order number
    from agent.runner.access_gate import AccessGate

    gate = object.__new__(AccessGate)
    gate.config = {"enabled": True, "platforms": {"wechat": True}}

    class FakeOrders:
        def find_available_order(self, no):
            return {"order_no": "ORDER123", "expire_time": datetime(2099, 1, 1)} if no == "ORDER123" else None
        def bind_to_user(self, no, uid): return True

    class FakeUsers:
        def update_access(self, *a): pass

    gate.order_dao = FakeOrders()
    gate.user_dao = FakeUsers()
    user = {"_id": "u1"}
    burst_first = gate.check("wechat", user, "你好，在吗", "admin")
    burst_second = gate.check("wechat", user, "ORDER123", "admin")
    sentence = gate.check("wechat", user, "我的订单号是ORDER123", "admin")
    report("F4", "gate sees only burst[0]; order in burst[1] or in a sentence denied",
           burst_first is not None and burst_first[0] == "gate_denied"
           and burst_second is not None and burst_second[0] == "gate_success"
           and sentence is not None and sentence[0] == "gate_denied",
           f"burst[0]={burst_first}; burst[1]={burst_second and burst_second[0]}; sentence={sentence}")

    print("\n--- summary ---")
    for fid, confirmed in RESULTS:
        print(f"{fid}: {'CONFIRMED-BUG' if confirmed else 'FIXED'}")
    n = sum(1 for _, c in RESULTS if c)
    print(f"{n}/{len(RESULTS)} findings confirmed present")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
