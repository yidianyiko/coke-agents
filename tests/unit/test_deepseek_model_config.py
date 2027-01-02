from agent.model_config import deepseek_extra_body


def test_official_deepseek_uses_thinking_switch():
    assert deepseek_extra_body("https://api.deepseek.com", thinking=False) == {
        "thinking": {"type": "disabled"}
    }
    assert deepseek_extra_body("https://api.deepseek.com", thinking=True) == {
        "thinking": {"type": "enabled"}
    }


def test_openrouter_uses_reasoning_switch():
    assert deepseek_extra_body("https://openrouter.ai/api/v1", thinking=False) == {
        "reasoning": {"enabled": False}
    }
    assert deepseek_extra_body("https://openrouter.ai/api/v1", thinking=True) == {
        "reasoning": {"enabled": True}
    }
