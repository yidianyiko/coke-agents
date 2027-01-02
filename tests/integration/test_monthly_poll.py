"""Use a disposable local Mongo database and replace only external delivery and context."""

import sys
import time
from datetime import datetime
from types import ModuleType
from unittest.mock import AsyncMock, Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from dao.reminder_dao import ReminderDAO


def at(day):
    return int(
        datetime.fromisoformat(day + " 20:00")
        .replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        .timestamp()
    )


@pytest.fixture
def isolated_db(monkeypatch):
    from conf.config import CONF

    cfg = CONF["mongodb"]
    if cfg["mongodb_ip"] not in ("127.0.0.1", "localhost"):
        pytest.skip("Requires loopback MongoDB")
    uri = f"mongodb://127.0.0.1:{int(cfg['mongodb_port'])}/"
    name = "test_monthly_poll_" + uuid4().hex

    def factory():
        return ReminderDAO(mongo_uri=uri, db_name=name)

    monkeypatch.setattr("dao.reminder_dao.ReminderDAO", factory)
    instance = factory()
    try:
        yield instance
    finally:
        instance.client.drop_database(name)
        instance.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rule,dates,with_daily",
    [
        (
            "last",
            ["2026-12-31", "2027-01-31", "2027-02-28", "2027-03-31", "2027-04-30"],
            False,
        ),
        (None, ["2028-01-30", "2028-02-29", "2028-03-30"], False),
        ("last", ["2026-12-31", "2027-01-31"], True),
    ],
)
async def test_poll_deliver_once_and_reschedule(
    isolated_db, monkeypatch, rule, dates, with_daily
):
    sent = []

    async def deliver(**kwargs):
        assert kwargs["message_source"] == "reminder"
        facts = kwargs["metadata"]["facts"]
        sent.append((int(time.time()), [item["title"] for item in facts["items"]]))
        return [{"content": "模拟提醒回复"}], kwargs["context"], None, False

    handler = ModuleType("agent.runner.agent_handler")
    handler.handle_message = deliver
    context = ModuleType("agent.runner.context")
    context.context_prepare = lambda *args: {
        "conversation": {"conversation_info": {"chat_history": []}},
        "relation": {"uid": "test", "cid": "test", "relationship": {}},
    }
    monkeypatch.setitem(sys.modules, handler.__name__, handler)
    monkeypatch.setitem(sys.modules, context.__name__, context)
    import agent.runner.agent_background_handler as bg

    monkeypatch.setattr(bg, "_acquire_reminder_lock", AsyncMock(return_value="test"))
    monkeypatch.setattr(
        bg,
        "_get_reminder_context",
        AsyncMock(return_value=({"c": 1}, {"u": 1}, {"a": 1})),
    )
    monkeypatch.setattr(
        bg.lock_manager, "release_lock_safe", Mock(return_value=(True, ""))
    )
    monkeypatch.setattr(bg.conversation_dao, "update_conversation_info", Mock())
    monkeypatch.setattr(bg.mongo, "replace_one", Mock())
    recurrence = {"enabled": True, "type": "monthly", "interval": 1}
    if rule is not None:
        recurrence["month_day"] = rule
    isolated_db.create_reminder(
        {
            "user_id": "test",
            "conversation_id": "test",
            "reminder_id": "test",
            "title": "核对账单",
            "next_trigger_time": at(dates[0]),
            "timezone": "Asia/Shanghai",
            "recurrence": recurrence,
        }
    )
    if with_daily:
        isolated_db.create_reminder(
            {
                "user_id": "test",
                "conversation_id": "test",
                "reminder_id": "daily",
                "title": "日常提醒",
                "next_trigger_time": at(dates[0]),
                "timezone": "Asia/Shanghai",
                "recurrence": {"enabled": True, "type": "daily", "interval": 1},
            }
        )
    now = at(dates[0])
    monkeypatch.setattr(time, "time", lambda: now)
    for index, day in enumerate(dates[:-1]):
        now = at(day) - 1
        await bg.handle_pending_reminders()
        assert len(sent) == index
        now += 1
        await bg.handle_pending_reminders()
        await bg.handle_pending_reminders()
        assert len(sent) == index + 1
        assert sent[-1][0] == now and "核对账单" in sent[-1][1]
        row = isolated_db.get_reminder_by_id("test")
        assert row["status"] == "active"
        assert row["triggered_count"] == index + 1
        assert row["next_trigger_time"] == at(dates[index + 1])
        assert row["recurrence"]["month_day"] == (rule or 30)
    if with_daily:
        assert "日常提醒" in sent[0][1]
        daily = isolated_db.get_reminder_by_id("daily")
        assert daily["triggered_count"] == 1
        assert daily["next_trigger_time"] == at("2027-01-01")


@pytest.fixture
def dispatch(isolated_db,monkeypatch):
    from types import SimpleNamespace
    from bson import ObjectId
    from agent.utils import message_util
    from connector.ecloud import ecloud_output as output

    dao = isolated_db
    db = dao.db
    conv = ObjectId()
    db.conversations.insert_one({"_id":conv,"conversation_info":{"chat_history":[]}})
    state = SimpleNamespace(db=db, now=at("2028-02-29"), mode="normal", generated=0, api=Mock(return_value={"code":"1000"}))
    monkeypatch.setattr(time,"time",lambda: state.now)
    def add(i="a",rule=None):
        dao.create_reminder({"user_id":"u","character_id":"c","conversation_id":str(conv),"reminder_id":i,"title":"对账","next_trigger_time":state.now,"timezone":"Asia/Shanghai","recurrence":rule or {"enabled":False}})
    state.add=add
    state.row=dao.get_reminder_by_id
    state.history=lambda: db.conversations.find_one({"_id":conv})["conversation_info"]["chat_history"]
    mongo=Mock(db=db)
    mongo.find_one=lambda name,q: db[name].find_one(q)
    mongo.insert_one=lambda name,data: str(db[name].insert_one(data).inserted_id)
    mongo.get_collection=lambda name:db[name]
    monkeypatch.setattr(message_util,"MongoDBBase",lambda:mongo)
    monkeypatch.setattr(output,"MongoDBBase",lambda:mongo)
    monkeypatch.setattr(output,"save_outputmessage",lambda m: db.outputmessages.replace_one({"_id":m["_id"]},m))
    monkeypatch.setattr(output,"CONF",{"ecloud":{"wId":{"bot":"wid"}}})
    users=Mock()
    users.get_user_by_id.side_effect=lambda uid: {"name":"bot"} if uid=="c" else {"platforms":{"wechat":{"account":"account"}}}
    monkeypatch.setattr(output,"UserDAO",lambda:users)
    monkeypatch.setattr(output.EcloudApi,"send_text",state.api)
    state.send=output.output_handler
    async def generate(**kwargs):
        state.generated+=1
        ctx=kwargs["context"]
        ctx["message_source"]=kwargs["message_source"]
        ctx["system_message_metadata"]=kwargs["metadata"]
        messages=[]
        if state.mode!="empty":
            messages.append(message_util.send_message_via_context(ctx,"对账"))
        if state.mode=="multi":
            messages.append(message_util.send_message_via_context(ctx,"第二段"))
        if state.mode=="crash":
            raise InterruptedError()
        return messages,ctx,False,state.mode=="blocked"
    handler=ModuleType("agent.runner.agent_handler")
    handler.handle_message=generate
    ctx=ModuleType("agent.runner.context")
    ctx.context_prepare=lambda *args: {"user":{"_id":"u"},"character":{"_id":"c"},"conversation":{"platform":"wechat","chatroom_name":None,"conversation_info":{"chat_history":[]}},"relation":{"uid":"u","cid":"c","relationship":{}}}
    monkeypatch.setitem(sys.modules,handler.__name__,handler)
    monkeypatch.setitem(sys.modules,ctx.__name__,ctx)
    import agent.runner.agent_background_handler as bg
    async def get_context(*args):
        if state.mode=="missing":
            return None,None,None
        return ({"c":1},{"u":1},{"a":1})
    monkeypatch.setattr(bg,"_get_reminder_context", get_context)
    monkeypatch.setattr(bg,"_acquire_reminder_lock", AsyncMock(return_value="ok"))
    monkeypatch.setattr(bg.lock_manager,"release_lock_safe",Mock(return_value=(True,"")))
    monkeypatch.setattr(bg.conversation_dao,"update_conversation_info",Mock())
    monkeypatch.setattr(bg.mongo,"replace_one",Mock())
    state.poll=bg.handle_pending_reminders
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize("size",[1,2])
@pytest.mark.parametrize("mode",["missing","empty","blocked","crash"])
async def test_no_delivery_does_not_complete(dispatch,size,mode):
    d=dispatch
    d.mode=mode
    for i in range(size):
        d.add(str(i))
    await d.poll()
    await d.poll()
    for i in range(size):
        row=d.row(str(i))
        assert row["triggered_count"]==0 and row["status"]!="completed"
        assert row["delivery"]["outcome"]=={"missing":"missing_context","empty":"empty_generation","blocked":"content_blocked","crash":"generation_error"}[mode]
    assert d.generated <=1
    assert not d.history()
    assert d.db.outputmessages.count_documents({"status":"pending"})==0
    if mode=="blocked":
        d.now+=3600
        await d.poll()
        assert d.generated==1


@pytest.mark.asyncio
async def test_annual_series_only_advance_after_all_receipts(dispatch):
    d=dispatch
    d.mode="multi"
    d.add(rule={"enabled":True,"type":"yearly","interval":1})
    for i,day in enumerate(["2029-02-28","2030-02-28","2031-02-28","2032-02-29"]):
        await d.poll()
        await d.send()
        await d.poll()
        assert d.row("a")["triggered_count"]==i
        await d.send()
        await d.poll()
        await d.poll()
        row=d.row("a")
        assert row["triggered_count"]==i+1
        assert row["next_trigger_time"]==at(day)
        assert row["recurrence"]["year_day"]=={"month":2,"date":29}
        assert len(d.history())==2*(i+1)
        d.now=at(day)
    assert d.api.call_count==8


@pytest.mark.asyncio
@pytest.mark.parametrize("failure",["reject","timeout"])
async def test_business_rejection_or_unknown_does_not_count_as_sent(dispatch,failure):
    d=dispatch
    d.add()
    d.add("b",{"enabled":True,"type":"daily","interval":1})
    if failure=="reject":
        d.api.return_value={"code":"1001"}
    else:
        d.api.side_effect=TimeoutError()
    await d.poll()
    await d.send()
    await d.poll()
    await d.poll()
    assert d.db.outputmessages.find_one()["status"]==("failed" if failure=="reject" else "unknown")
    assert d.row("a")["status"]!="completed"
    assert d.row("b")["next_trigger_time"]==at("2028-03-01")
    assert not d.history()
    assert d.api.call_count==1
    assert all(d.row(key)["triggered_count"]==0 for key in ["a","b"])
