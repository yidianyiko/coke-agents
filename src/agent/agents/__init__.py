import logging
from typing import Optional

from agent.model_config import (
    DEEPSEEK_BASE_URL,
    DEEPSEEK_EXTRA_BODY,
    DEEPSEEK_EXTRA_BODY_THINKING,
    DEEPSEEK_MODEL_ID,
)
from agent.schemas.post_analyze_schema import PostAnalyzeResponse
from agent.prompt.agent_instructions_prompt import INSTRUCTIONS_POST_ANALYZE
from agent.runtime import Agent, DeepSeekModel

logger = logging.getLogger(__name__)


def create_deepseek_model(
    model_id: str = DEEPSEEK_MODEL_ID,
    max_tokens: int = 8000,
    thinking: bool = False,
    temperature: Optional[float] = None,
):
    model_options = {}
    if temperature is not None:
        model_options["temperature"] = temperature
    return DeepSeekModel(
        id=model_id,
        base_url=DEEPSEEK_BASE_URL,
        max_retries=2,
        max_tokens=max_tokens,
        extra_body=(DEEPSEEK_EXTRA_BODY_THINKING if thinking else DEEPSEEK_EXTRA_BODY),
        **model_options,
    )


post_analyze_agent = Agent(
    id="post-analyze-agent",
    name="PostAnalyzeAgent",
    model=create_deepseek_model(thinking=True),
    instructions=INSTRUCTIONS_POST_ANALYZE,
    output_schema=PostAnalyzeResponse,
    use_json_mode=True,
    markdown=False,
    num_history_messages=15,
    compress_tool_results=True,
)


__all__ = [
    "create_deepseek_model",
    "post_analyze_agent",
]
