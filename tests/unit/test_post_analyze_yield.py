# -*- coding: utf-8 -*-
"""后台给前台让路（Duoduo 2cf93320，编排失败三族数据裁定）。

依据快照（原话入册）：**"用户可感的 10 次里整段 6 > 孤立 4"是这次裁定的
全部依据——样本变了，结论要跟着变。**形状：①后台 LLM 并发限 1
②延后启动；不做取消在飞（复杂度陷阱）。信号量只包 LLM 调用，DB 写在
释放之后（收尾写库不需要串行）。
"""

import asyncio

import pytest


@pytest.mark.unit
class TestPostAnalyzeYield:
    @pytest.mark.asyncio
    async def test_background_llm_calls_never_overlap(self, monkeypatch):
        """并发限 1：两个后台任务同时提交，LLM 调用绝不重叠。"""
        import agent.runner.agent_handler as ah

        monkeypatch.setattr(ah, "_POST_ANALYZE_START_DELAY_S", 0.01)
        running = {"now": 0, "max": 0}

        class _FakeWorkflow:
            @staticmethod
            async def run(session_state=None):
                running["now"] += 1
                running["max"] = max(running["max"], running["now"])
                await asyncio.sleep(0.05)
                running["now"] -= 1

        monkeypatch.setattr(ah, "post_analyze_workflow", _FakeWorkflow)

        class _FakeMongo:
            def replace_one(self, *a, **k):
                return None

            def update_one(self, *a, **k):
                return None

        monkeypatch.setattr(ah, "mongo", _FakeMongo())

        await asyncio.gather(
            ah._run_post_analyze_background({}, "", "[T1]"),
            ah._run_post_analyze_background({}, "", "[T2]"),
            ah._run_post_analyze_background({}, "", "[T3]"),
        )
        assert running["max"] == 1

    @pytest.mark.asyncio
    async def test_start_is_delayed(self, monkeypatch):
        """延后启动：用户轮刚结束的几秒别抢跑。"""
        import time

        import agent.runner.agent_handler as ah

        monkeypatch.setattr(ah, "_POST_ANALYZE_START_DELAY_S", 0.2)
        started_at = {}

        class _FakeWorkflow:
            @staticmethod
            async def run(session_state=None):
                started_at["t"] = time.monotonic()

        monkeypatch.setattr(ah, "post_analyze_workflow", _FakeWorkflow)

        class _FakeMongo:
            def replace_one(self, *a, **k):
                return None

            def update_one(self, *a, **k):
                return None

        monkeypatch.setattr(ah, "mongo", _FakeMongo())

        t0 = time.monotonic()
        await ah._run_post_analyze_background({}, "", "[T]")
        assert started_at["t"] - t0 >= 0.19
