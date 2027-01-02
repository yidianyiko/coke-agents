from admin_viewer.security import is_sensitive_query, redact_query, sanitize_text


def test_sanitize_text_masks_common_sensitive_values():
    raw = (
        "Call 13812345678 or a@example.com with "
        "https://example.com/cb?token=abc123&order_no=ORD123456789"
    )

    result = sanitize_text(raw)

    assert "13812345678" not in result
    assert "a@example.com" not in result
    assert "abc123" not in result
    assert "ORD123456789" not in result
    assert "138****5678" in result


def test_sanitize_text_masks_external_ids_and_identity_numbers():
    raw = "wxid_abcdef123456 and id 110105199003071234"

    result = sanitize_text(raw)

    assert "wxid_abcdef123456" not in result
    assert "110105199003071234" not in result
    assert "wxid_****3456" in result


def test_sensitive_query_rejects_private_identifiers():
    assert is_sensitive_query("13812345678")
    assert is_sensitive_query("person@example.com")
    assert is_sensitive_query("https://x.test/path?token=secret")
    assert is_sensitive_query("ORD123456789")
    assert is_sensitive_query("wxid_abcdef123456")
    assert not is_sensitive_query("学习计划")


def test_redact_query_never_keeps_sensitive_query_raw():
    assert redact_query("13812345678") == "[REDACTED_QUERY]"
    assert redact_query("学习计划") == "学习计划"
