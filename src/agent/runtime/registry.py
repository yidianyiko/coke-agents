from typing import Any, Callable, Dict, List, Optional

from agent.runtime.contracts import (
    AgentProfile,
    CapabilitySpec,
    ScopeContext,
    TurnState,
)


class CapabilityRegistry:
    def __init__(self) -> None:
        self._profiles: Dict[str, AgentProfile] = {}
        self._actions: Dict[str, CapabilitySpec] = {}
        self._handlers: Dict[str, Callable[..., Any]] = {}

    def register_profile(self, profile: AgentProfile) -> None:
        self._profiles[profile.name] = profile

    def register_action(
        self,
        spec: CapabilitySpec,
        handler: Callable[..., Any],
    ) -> None:
        self._actions[spec.action_id] = spec
        self._handlers[spec.action_id] = handler

    def get_profile(self, name: str) -> Optional[AgentProfile]:
        return self._profiles.get(name)

    def list_profiles(self) -> List[AgentProfile]:
        return [self._profiles[name] for name in sorted(self._profiles)]

    def get_action(self, action_id: str) -> Optional[CapabilitySpec]:
        return self._actions.get(action_id)

    def get_handler(self, action_id: str) -> Optional[Callable[..., Any]]:
        return self._handlers.get(action_id)

    def list_actions(self, domain: Optional[str] = None) -> List[CapabilitySpec]:
        items = [self._actions[key] for key in sorted(self._actions)]
        if domain is None:
            return items
        return [spec for spec in items if spec.domain == domain]

    def build_l1_index(self) -> str:
        lines: List[str] = []
        for name in sorted(self._profiles):
            profile = self._profiles[name]
            lines.append(
                f"profile:{profile.name} - {profile.description} "
                f"(tier={profile.model_tier}, target={profile.execution_target})"
            )

        by_domain: Dict[str, List[CapabilitySpec]] = {}
        for action_id in sorted(self._actions):
            spec = self._actions[action_id]
            by_domain.setdefault(spec.domain, []).append(spec)

        for domain in sorted(by_domain):
            specs = by_domain[domain]
            action_ids = ", ".join(spec.action_id for spec in specs)
            classes = ", ".join(sorted({spec.action_class for spec in specs}))
            lines.append(
                f"domain:{domain} - actions: {action_ids} (classes: {classes})"
            )
        return "\n".join(lines)

    def catalog_search(
        self,
        query: str = "",
        *,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        normalized = (query or "").strip().lower()
        tokens = [token for token in normalized.split() if token]
        matches: List[tuple[int, str, CapabilitySpec]] = []

        for action_id in sorted(self._actions):
            spec = self._actions[action_id]
            if not tokens:
                matches.append((0, action_id, spec))
                continue
            haystack = " ".join(
                (
                    spec.action_id,
                    spec.domain,
                    spec.summary,
                    spec.contract_doc,
                    spec.action_class,
                )
            ).lower()
            score = sum(1 for token in tokens if token in haystack)
            if score > 0:
                matches.append((-score, action_id, spec))

        matches.sort(key=lambda item: (item[0], item[1]))
        results: List[Dict[str, Any]] = []
        for _, _, spec in matches[:limit]:
            results.append(
                {
                    "action_id": spec.action_id,
                    "domain": spec.domain,
                    "summary": spec.summary,
                    "action_class": spec.action_class,
                    "mutating": spec.mutating,
                    "idempotent": spec.idempotent,
                    "retryable": spec.retryable,
                    "execution_target": spec.execution_target,
                    "required_entitlement": spec.required_entitlement,
                    "requires_contract_read": spec.requires_contract_read,
                    "version": spec.version,
                }
            )
        return results

    def get_contract(
        self,
        action_id: str,
        turn_state: Optional[TurnState] = None,
    ) -> Dict[str, Any]:
        spec = self._actions.get(action_id)
        if spec is None:
            return {
                "status": "not_found",
                "action_id": action_id,
                "error": f"unknown_action:{action_id}",
            }
        if turn_state is not None:
            turn_state.contracts_read.add(action_id)
        return {
            "status": "ok",
            "action_id": spec.action_id,
            "domain": spec.domain,
            "summary": spec.summary,
            "contract": spec.contract_doc,
            "args_schema": dict(spec.args_schema),
            "mutating": spec.mutating,
            "idempotent": spec.idempotent,
            "retryable": spec.retryable,
            "action_class": spec.action_class,
            "timeout_s": spec.timeout_s,
            "allowed_sources": sorted(spec.allowed_sources),
            "execution_target": spec.execution_target,
            "required_entitlement": spec.required_entitlement,
            "version": spec.version,
        }

    def authorize(
        self,
        scope: ScopeContext,
        action_id: str,
    ) -> Optional[Dict[str, Any]]:
        spec = self._actions.get(action_id)
        if spec is None:
            return {
                "status": "denied",
                "reason": "unknown_action",
                "action_id": action_id,
            }
        if scope.message_source not in spec.allowed_sources:
            return {
                "status": "denied",
                "reason": "source_not_allowed",
                "action_id": action_id,
                "source": scope.message_source,
            }
        if spec.action_class not in scope.allowed_action_classes:
            return {
                "status": "denied",
                "reason": "action_class_not_allowed",
                "action_id": action_id,
                "action_class": spec.action_class,
            }
        if spec.mutating and (
            scope.trust_level != "instruction" or scope.message_source != "user"
        ):
            return {
                "status": "denied",
                "reason": "mutating_requires_instruction",
                "action_id": action_id,
                "trust_level": scope.trust_level,
                "source": scope.message_source,
            }
        if (
            spec.required_entitlement is not None
            and spec.required_entitlement not in scope.entitlements
        ):
            return {
                "status": "denied",
                "reason": "entitlement_required",
                "action_id": action_id,
                "required_entitlement": spec.required_entitlement,
            }
        return None

    def check_and_authorize(
        self,
        scope: ScopeContext,
        turn_state: TurnState,
        action_id: str,
    ) -> Dict[str, Any]:
        denial = self.authorize(scope, action_id)
        if denial is not None:
            return denial
        spec = self._actions[action_id]
        if (
            spec.requires_contract_read
            and action_id not in turn_state.contracts_read
        ):
            turn_state.contracts_read.add(action_id)
            return {
                "status": "blocked_contract_required",
                "action_id": action_id,
                "contract": spec.contract_doc,
                "args_schema": dict(spec.args_schema),
            }
        return {
            "status": "ok",
            "action_id": action_id,
        }

    def get_openai_tools_for_profile(
        self,
        profile: AgentProfile,
    ) -> List[Dict[str, Any]]:
        tools: List[Dict[str, Any]] = []
        for action_id in sorted(profile.allowed_actions):
            spec = self._actions.get(action_id)
            if spec is None:
                continue
            if spec.action_class not in profile.allowed_action_classes:
                continue
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": spec.action_id,
                        "description": spec.summary,
                        "parameters": dict(spec.args_schema),
                    },
                }
            )
        return tools
