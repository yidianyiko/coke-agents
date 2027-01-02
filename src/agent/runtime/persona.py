import json
import re
from typing import Any, AsyncIterator, Dict, List, Optional

from agent.runtime.agent import DeepSeekModel
from agent.runtime.contracts import RenderedSegment, ReplyDirective, SegmentType

_SEGMENT_TAG_RE = re.compile(
    r"\[(TEXT|VOICE|PHOTO)(?:\s+emotion\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\]]+?)))?\s*\](.*?)\[/\1\]",
    re.DOTALL | re.IGNORECASE,
)

_STRAY_TAG_RE = re.compile(
    r"\[/?(?:TEXT|VOICE|PHOTO)(?:\s+emotion\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\]]+?))?\s*\]",
    re.IGNORECASE,
)

_FORMAT_INSTRUCTIONS = (
    "Output only tagged message segments matching these exact forms:\n"
    "[TEXT]message text[/TEXT]\n"
    "[VOICE emotion=neutral]spoken text[/VOICE]\n"
    "[PHOTO]photo_id[/PHOTO]\n"
    "Always reply in the same language as the user's message (when the user writes in Chinese, reply in natural, colloquial Chinese). "
    "Follow verified_facts, must_mention, must_not_claim, suggested_media, and tone_hint strictly. "
    "Never invent facts or expose internal identifiers, tool names, or system errors."
)


def _default_non_thinking_extra_body(base_url: Optional[str]) -> Dict[str, Any]:
    if base_url and "openrouter.ai" in base_url.lower():
        return {"reasoning": {"enabled": False}}
    return {"thinking": {"type": "disabled"}}


def extract_segments(
    reply_id: str,
    text: str,
    already_emitted: int = 0,
) -> List[RenderedSegment]:
    if not text:
        return []

    segments: List[RenderedSegment] = []
    for match in _SEGMENT_TAG_RE.finditer(text):
        raw_type = match.group(1).lower()
        message_type: SegmentType = raw_type
        emotion_raw = match.group(2) or match.group(3) or match.group(4)
        emotion = emotion_raw.strip() if emotion_raw and emotion_raw.strip() else None
        content = match.group(5).strip()
        if not content:
            continue
        segment_index = len(segments)
        segments.append(
            RenderedSegment(
                reply_id=reply_id,
                segment_id=f"{reply_id}:{segment_index}",
                message_type=message_type,
                content=content,
                emotion=emotion,
            )
        )

    if already_emitted >= len(segments):
        return []
    return segments[already_emitted:]


def _fallback_plain_text_segment(
    reply_id: str,
    accumulated_text: str,
) -> Optional[RenderedSegment]:
    cleaned = _STRAY_TAG_RE.sub("", accumulated_text).strip()
    if not cleaned:
        return None
    return RenderedSegment(
        reply_id=reply_id,
        segment_id=f"{reply_id}:0",
        message_type="text",
        content=cleaned,
        emotion=None,
    )


class PersonaRenderer:
    def __init__(
        self,
        *,
        persona_system_prompt: str,
        model: Optional[DeepSeekModel] = None,
        client: Optional[Any] = None,
        model_id: Optional[str] = None,
        max_tokens: int = 2048,
        temperature: Optional[float] = None,
        extra_body: Optional[Dict[str, Any]] = None,
    ) -> None:
        if model is None and client is None:
            raise ValueError("Either model or client must be provided")
        self.persona_system_prompt = persona_system_prompt
        self.model = model
        self._client = client
        self.model_id = model_id or (model.id if model is not None else "")
        self.max_tokens = max_tokens
        self.temperature = (
            temperature
            if temperature is not None
            else (model.temperature if model is not None else None)
        )
        base_url = model.base_url if model is not None else None
        self.extra_body = (
            dict(extra_body)
            if extra_body is not None
            else _default_non_thinking_extra_body(base_url)
        )

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        assert self.model is not None
        return self.model.get_async_client()

    def _build_messages(
        self,
        *,
        directive: ReplyDirective,
        user_message: str,
        recent_history: List[Dict[str, Any]],
        relation_context: str = "",
        extra_context: str = "",
    ) -> List[Dict[str, Any]]:
        system_parts = [part for part in (self.persona_system_prompt, _FORMAT_INSTRUCTIONS) if part]
        payload: Dict[str, Any] = {
            "directive": directive.to_prompt_payload(),
            "user_message": user_message,
            "recent_history": recent_history,
        }
        if relation_context:
            payload["relation_context"] = relation_context
        if extra_context:
            payload["extra_context"] = extra_context
        return [
            {"role": "system", "content": "\n\n".join(system_parts)},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False, default=str)},
        ]

    async def stream_render(
        self,
        directive: ReplyDirective,
        user_message: str,
        recent_history: List[Dict[str, Any]],
        relation_context: str = "",
        extra_context: str = "",
    ) -> AsyncIterator[RenderedSegment]:
        client = self._get_client()
        messages = self._build_messages(
            directive=directive,
            user_message=user_message,
            recent_history=recent_history,
            relation_context=relation_context,
            extra_context=extra_context,
        )
        kwargs: Dict[str, Any] = {
            "model": self.model_id,
            "messages": messages,
            "max_tokens": self.max_tokens,
            "extra_body": dict(self.extra_body),
            "stream": True,
        }
        if self.temperature is not None:
            kwargs["temperature"] = self.temperature

        stream_resp = await client.chat.completions.create(**kwargs)
        accumulated_text = ""
        emitted_count = 0

        async for event in stream_resp:
            choices = getattr(event, "choices", None) or []
            if not choices:
                continue
            delta = getattr(choices[0], "delta", None)
            chunk = getattr(delta, "content", None) if delta is not None else None
            if not chunk:
                continue
            accumulated_text += chunk
            new_segments = extract_segments(
                directive.reply_id,
                accumulated_text,
                emitted_count,
            )
            for segment in new_segments:
                emitted_count += 1
                yield segment

        if emitted_count == 0 and accumulated_text.strip():
            fallback = _fallback_plain_text_segment(
                directive.reply_id,
                accumulated_text,
            )
            if fallback is not None:
                yield fallback
