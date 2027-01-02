# -*- coding: utf-8 -*-
"""
Pure helpers for chat-stream events.

Kept in its own module because agent_handler opens a MongoDB connection at
import time, which would make these helpers untestable without a live database.
Nothing here touches I/O.
"""

import logging
from typing import Any, Dict, Tuple

logger = logging.getLogger(__name__)


def handle_stream_error(
    event: Dict[str, Any], context: Dict[str, Any], worker_tag: str = ""
) -> Tuple[bool, bool]:
    """
    Handle an error event from the chat stream.

    Ported from the coke-poke line (2d022e7b). Previously this path only logged,
    so handle_message returned normally and the turn was finalized as SUCCESS
    with no reply messages: the input was marked handled, the user received
    nothing, and nothing retried. Seen live on 2026-08-04 as a DeepSeek
    "Service is too busy" during Phase 2.

    Marking the turn as rollback hands it to the existing rollback path, which
    already bounds itself with MAX_ROLLBACK, so the message is not silently
    consumed.

    Args:
        event: the stream event whose type is "error"
        context: session context; the error is stashed under "stream_error"
        worker_tag: log prefix

    Returns:
        (is_rollback, should_break)
    """
    stream_error = (event.get("data") or {}).get("error")
    logger.error(f"{worker_tag} 流式错误: {stream_error}")
    context["stream_error"] = stream_error
    return True, True
