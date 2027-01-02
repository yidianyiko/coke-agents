import json
from types import SimpleNamespace

from agent.runtime.agent import DeepSeekModel
from agent.runtime.contracts import RenderedSegment, ReplyDirective
from agent.runtime.persona import PersonaRenderer, extract_segments


class _FakeStreamClient:
    def __init__(self, chunks):
        self._chunks = list(chunks)
        self.calls = []
        self.chat = SimpleNamespace(completions=self)

    async def create(self, **kwargs):
        self.calls.append(kwargs)

        async def _gen():
            for text in self._chunks:
                yield SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content=text))]
                )

        return _gen()


def test_extract_segments_parses_text_voice_photo_and_increments():
    text = (
        "[TEXT]First message[/TEXT]"
        "[VOICE emotion=happy]Good news![/VOICE]"
        '[PHOTO]album_42[/PHOTO]'
        "[TEXT]   [/TEXT]"
        "[TEXT]Unfinished"
    )
    first_pass = extract_segments("r1", text, 0)
    assert first_pass == [
        RenderedSegment(
            reply_id="r1",
            segment_id="r1:0",
            message_type="text",
            content="First message",
            emotion=None,
        ),
        RenderedSegment(
            reply_id="r1",
            segment_id="r1:1",
            message_type="voice",
            content="Good news!",
            emotion="happy",
        ),
        RenderedSegment(
            reply_id="r1",
            segment_id="r1:2",
            message_type="photo",
            content="album_42",
            emotion=None,
        ),
    ]
    assert extract_segments("r1", text, 2) == [first_pass[2]]
    assert extract_segments("r1", text, 3) == []


def test_extract_segments_handles_quoted_emotion():
    segs = extract_segments(
        "r2",
        '[VOICE emotion="slightly excited"]Hello there[/VOICE]',
        0,
    )
    assert len(segs) == 1
    assert segs[0].message_type == "voice"
    assert segs[0].emotion == "slightly excited"
    assert segs[0].content == "Hello there"


async def test_persona_renderer_streams_incrementally_with_zero_tools_non_thinking():
    client = _FakeStreamClient(
        [
            "[TEXT]Got ",
            "it![/TEXT]",
            "[VOICE emotion=warm]",
            "Reminder set for 9am.[/VOICE]",
            "[PHOTO]img_1[/PHOTO]",
        ]
    )
    model = DeepSeekModel(
        id="deepseek-v4-flash",
        api_key="test-key",
        base_url="https://api.deepseek.com",
    )
    model._async_client = client
    renderer = PersonaRenderer(
        persona_system_prompt="Persona prompt injected by caller.",
        model=model,
    )
    directive = ReplyDirective(
        reply_id="rep-1",
        intent="confirm_reminder",
        verified_facts=[{"title": "Drink water", "time": "09:00"}],
        must_mention=["09:00"],
        must_not_claim=["already completed"],
        suggested_media="auto",
        tone_hint="brief",
    )

    emitted = [
        seg
        async for seg in renderer.stream_render(
            directive,
            user_message="Remind me to drink water at 9am",
            recent_history=[{"role": "user", "content": "hi"}],
            relation_context="friendly",
            extra_context="timezone=Asia/Shanghai",
        )
    ]

    assert [s.message_type for s in emitted] == ["text", "voice", "photo"]
    assert [s.segment_id for s in emitted] == ["rep-1:0", "rep-1:1", "rep-1:2"]
    assert emitted[0].content == "Got it!"
    assert emitted[1].emotion == "warm"
    assert emitted[1].content == "Reminder set for 9am."
    assert emitted[2].content == "img_1"

    req = client.calls[0]
    assert req["stream"] is True
    assert "tools" not in req
    assert "response_format" not in req
    assert req["extra_body"] == {"thinking": {"type": "disabled"}}
    assert "Persona prompt injected by caller." in req["messages"][0]["content"]
    user_payload = json.loads(req["messages"][1]["content"])
    assert user_payload["directive"]["must_mention"] == ["09:00"]
    assert user_payload["relation_context"] == "friendly"
    assert user_payload["extra_context"] == "timezone=Asia/Shanghai"


async def test_persona_renderer_plain_text_fallback_never_drops_reply():
    client = _FakeStreamClient(["Sure, ", "all set for tomorrow morning."])
    renderer = PersonaRenderer(
        persona_system_prompt="Persona prompt.",
        client=client,
        model_id="deepseek-v4-flash",
    )
    directive = ReplyDirective(reply_id="rep-plain", intent="confirm")

    emitted = [
        seg
        async for seg in renderer.stream_render(
            directive,
            user_message="ok",
            recent_history=[],
        )
    ]

    assert emitted == [
        RenderedSegment(
            reply_id="rep-plain",
            segment_id="rep-plain:0",
            message_type="text",
            content="Sure, all set for tomorrow morning.",
            emotion=None,
        )
    ]


async def test_persona_renderer_unclosed_tag_fallback_strips_stray_markup():
    client = _FakeStreamClient(["[TEXT]Here is your update"])
    renderer = PersonaRenderer(
        persona_system_prompt="Persona prompt.",
        client=client,
        model_id="deepseek-v4-flash",
    )
    directive = ReplyDirective(reply_id="rep-unclosed", intent="update")

    emitted = [
        seg
        async for seg in renderer.stream_render(
            directive,
            user_message="status?",
            recent_history=[],
        )
    ]

    assert len(emitted) == 1
    assert emitted[0].message_type == "text"
    assert emitted[0].content == "Here is your update"


def test_persona_renderer_uses_openrouter_non_thinking_switch():
    model = DeepSeekModel(
        id="deepseek/deepseek-v4-flash",
        api_key="test-key",
        base_url="https://openrouter.ai/api/v1",
    )
    renderer = PersonaRenderer(persona_system_prompt="Persona.", model=model)
    assert renderer.extra_body == {"reasoning": {"enabled": False}}
