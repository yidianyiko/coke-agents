import asyncio
import importlib
import sys
from types import SimpleNamespace

import pytest

DONE = {"type": "done", "data": {}}


@pytest.fixture
def ah(monkeypatch):
    monkeypatch.setenv("env", "test")
    import agent.runner.agent_handler as mod

    importlib.reload(mod)
    return mod


class TestPersistenceBoundary:
    def _persisted(self, monkeypatch, ah):
        rows = []

        def fake_send_via_context(context, **kwargs):
            rows.append(kwargs)
            return {"message": kwargs.get("message")}

        monkeypatch.setattr(ah, "send_message_via_context", fake_send_via_context)
        return rows

    def test_text_race_between_check_and_insert(self, monkeypatch, ah):
        rows = self._persisted(monkeypatch, ah)
        persisted, _ts, stale = ah._send_single_message(
            context={},
            multimodal_response={"type": "text", "content": "迟到的旧回复"},
            expect_output_timestamp=100,
            is_first=True,
            stale_check=lambda: True,
        )
        assert stale is True
        assert persisted == []
        assert rows == []

    def test_voice_chunks_stop_mid_way_and_report_persisted(self, monkeypatch, ah):
        rows = self._persisted(monkeypatch, ah)
        monkeypatch.setattr(
            ah,
            "character_voice",
            lambda content, emotion, platform=None: [
                ("url1", 1000),
                ("url2", 1000),
                ("url3", 1000),
            ],
        )
        answers = iter([False, False, True])

        persisted, _ts, stale = ah._send_single_message(
            context={},
            multimodal_response={"type": "voice", "content": "老长一段语音"},
            expect_output_timestamp=100,
            is_first=True,
            stale_check=lambda: next(answers),
        )

        assert stale is True
        assert len(rows) == 2
        assert len(persisted) == 1
        assert persisted[0]["message"] == "老长一段语音"

    def test_photo_checked_after_upload_before_insert(self, monkeypatch, ah):
        rows = self._persisted(monkeypatch, ah)
        monkeypatch.setattr(ah, "upload_image", lambda photo_id: "http://img")
        context = {"conversation": {"conversation_info": {"photo_history": []}}}

        persisted, _ts, stale = ah._send_single_message(
            context=context,
            multimodal_response={"type": "photo", "content": "「照片1」"},
            expect_output_timestamp=100,
            is_first=True,
            stale_check=lambda: True,
        )

        assert stale is True
        assert persisted == []
        assert rows == []
        assert context["conversation"]["conversation_info"]["photo_history"] == []

    def test_clean_send_unaffected(self, monkeypatch, ah):
        rows = self._persisted(monkeypatch, ah)
        persisted, _ts, stale = ah._send_single_message(
            context={},
            multimodal_response={"type": "text", "content": "正常回复"},
            expect_output_timestamp=100,
            is_first=True,
            stale_check=lambda: False,
        )
        assert stale is False
        assert len(persisted) == 1
        assert len(rows) == 1

    def test_finalize_rollback_records_partial_voice(self, monkeypatch):
        from agent.runner import message_processor as mp

        finalizer = mp.MessageFinalizer.__new__(mp.MessageFinalizer)
        finalizer.worker_tag = "[T]"
        finalizer.conversation_dao = SimpleNamespace(
            update_conversation_info=lambda conversation_id, info: None
        )
        monkeypatch.setattr(mp, "increment_rollback_count", lambda _id: None)

        conversation_info = {"chat_history": []}
        msg_ctx = SimpleNamespace(
            input_messages=[{"_id": "i1", "rollback_count": 0}],
            context={"conversation": {"conversation_info": conversation_info}},
            conversation_id="c1",
        )
        voice_row = {"message": "长语音", "message_type": "voice"}

        should_continue = finalizer.finalize_rollback(msg_ctx, [voice_row])

        assert should_continue is True
        assert voice_row in conversation_info["chat_history"]


class TestStreamEventCleanup:
    @pytest.mark.asyncio
    async def test_generation_error_propagates_with_clean_tasks(self, ah):
        async def broken_stream():
            raise ValueError("provider exploded")
            yield  # pragma: no cover

        event = asyncio.Event()
        with pytest.raises(ValueError):
            await ah._next_stream_event(broken_stream(), event)
        pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        assert pending == []

    @pytest.mark.asyncio
    async def test_outer_cancellation_cleans_generation_task(self, ah):
        closed = []

        async def slow_stream():
            try:
                await asyncio.sleep(10)
                yield DONE
            finally:
                closed.append(True)

        stream = slow_stream()
        event = asyncio.Event()
        outer = asyncio.create_task(ah._next_stream_event(stream, event))
        await asyncio.sleep(0.05)
        outer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await outer

        await stream.aclose()
        assert closed == [True]
        pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        assert pending == []

    @pytest.mark.asyncio
    async def test_interrupt_path_leaves_no_pending_tasks(self, ah):
        async def slow_stream():
            await asyncio.sleep(10)
            yield {"type": "done", "data": {}}

        event = asyncio.Event()
        event.set()
        result = await ah._next_stream_event(slow_stream(), event)
        assert result is ah._STREAM_INTERRUPTED

        stream = slow_stream()
        event2 = asyncio.Event()

        async def fire_soon():
            await asyncio.sleep(0.05)
            event2.set()

        asyncio.create_task(fire_soon())
        result = await ah._next_stream_event(stream, event2)
        assert result is ah._STREAM_INTERRUPTED
        await stream.aclose()
        await asyncio.sleep(0)
        pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        assert pending == []
