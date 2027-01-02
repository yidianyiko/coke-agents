# -*- coding: utf-8 -*-
"""**她一开口，打字速度模拟就该让路**（Duoduo 2026-08-17 18:33 裁定）。

她 18:13 实撞：
```
18:13:02 上一轮写下「我先跟你确认下砍哪五条」，排到 18:13:12 才显示
18:13:03 她答「对」 → 18:13:08 代码删了 5 条
18:13:12 那句"我先确认下"才冒出来 —— 说的是已经做完的事
```
**打字速度模拟是为了像人，不是为了让话过期。**

**为什么不是"丢掉过期的话"**（我原本提的判据被否，理由值得记）：
```
错位显示 → 她困惑，但结果她也看得见，可以问   —— 可恢复
丢掉     → ★ 她永远不知道少了什么              —— 不可恢复，而且无声
```
而且"过期"和"被顶掉"在发送口分不开——分开它们要判"这句话还算不算数"，
**那是语义判断，不该长在发送口**。所以：**不丢，改时点。**
"""

import time

import pytest


class _FakeMongo:
    def __init__(self):
        self.calls = []
        self.result = 0

    def update_many(self, collection, query, update):
        self.calls.append((collection, query, update))
        return self.result


def _processor(mongo):
    from agent.runner.message_processor import MessageAcquirer

    processor = MessageAcquirer.__new__(MessageAcquirer)
    processor.mongo = mongo
    processor.worker_tag = "[W0]"
    return processor


_TOP = {"from_user": "user-1", "to_user": "bot-1"}


@pytest.mark.unit
class TestReleasingWhatIsStillQueued:
    def test_only_this_conversation_and_only_future_dated(self):
        mongo = _FakeMongo()
        _processor(mongo)._release_queued_outputs(_TOP)
        collection, query, update = mongo.calls[0]
        assert collection == "outputmessages"
        assert query["from_user"] == "bot-1" and query["to_user"] == "user-1"
        assert query["status"] == "pending"
        assert "$gt" in query["expect_output_timestamp"]
        assert set(update.keys()) == {"$set"}
        assert "expect_output_timestamp" in update["$set"]

    def test_nothing_is_dropped(self):
        """★ 判据的要害：**只改时点，不删不改内容**。"""
        mongo = _FakeMongo()
        _processor(mongo)._release_queued_outputs(_TOP)
        _, query, update = mongo.calls[0]
        assert "status" not in update["$set"]
        assert "message" not in update["$set"]

    def test_released_time_is_not_in_the_future(self):
        mongo = _FakeMongo()
        _processor(mongo)._release_queued_outputs(_TOP)
        _, _, update = mongo.calls[0]
        assert update["$set"]["expect_output_timestamp"] <= int(time.time())

    def test_failure_never_blocks_the_turn(self):
        """放行失败不许挡住这一轮——**这条路是顺手做的，不是本职**。"""

        class _Boom:
            def update_many(self, *a, **k):
                raise RuntimeError("boom")

        _processor(_Boom())._release_queued_outputs(_TOP)


@pytest.mark.unit
def test_it_runs_at_acquisition():
    """结构钉：必须挂在"拿到这一轮"那一刻——挂晚了，压着的话照样过期。"""
    from tests.support.source_text import source_without_comments

    from agent.runner.message_processor import MessageAcquirer

    source = source_without_comments(MessageAcquirer._try_acquire_message)
    assert "_release_queued_outputs" in source
