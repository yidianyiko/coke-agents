from tools.check_naming import violations


def test_rejects_rollout_names(tmp_path):
    module = tmp_path / "test_slice5_wiring.py"
    module.write_text(
        "class PlanBRuntimeService:\n    def load(self, plan_a_store):\n        self.step2_handler = plan_a_store\n"
    )
    findings = " ".join(violations(module))
    for name in (
        "test_slice5_wiring",
        "PlanBRuntimeService",
        "plan_a_store",
        "step2_handler",
    ):
        assert name in findings


def test_protocol_literals_are_not_python_names(tmp_path):
    module = tmp_path / "delivery.py"
    module.write_text('def deliver(payload):\n    return payload["plan_b"]\n')
    assert not list(violations(module))


def test_runtime_service_name():
    from agent.runtime.factory import build_agent_runtime_service
    from agent.runtime.service import AgentRuntimeService

    assert callable(build_agent_runtime_service)
    assert hasattr(AgentRuntimeService, "run_turn")


def test_external_protocol_keys(monkeypatch):
    from unittest.mock import Mock
    from connector.ecloud import ecloud_api
    from framework.tool.text2image import liblib

    post = Mock(return_value=Mock(content=b"{}"))
    monkeypatch.setattr(ecloud_api.requests, "post", post)
    monkeypatch.setattr(ecloud_api, "CONF", {"ecloud": {"wId": {"bot": "account"}}})
    ecloud_api.EcloudApi.get_contact(wc_id="contact", target_user_alias="bot")
    assert post.call_args.kwargs["url"].endswith("/getContact")
    assert post.call_args.kwargs["json"] == {"wId": "account", "wcId": "contact"}
    monkeypatch.setattr(liblib, "make_sign", lambda uri: "test")
    liblib.text2img(generate_params={}, template_uuid="template")
    assert post.call_args.kwargs["json"] == {
        "templateUuid": "template",
        "generateParams": {},
    }
    liblib.get_generation_status(generate_uuid="id")
    assert post.call_args.kwargs["json"] == {"generateUuid": "id"}
