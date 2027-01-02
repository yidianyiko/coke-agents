import json
from typing import Any, Dict, FrozenSet, List, Mapping, Optional

from agent.runtime.contracts import ReplyDirective, TurnState
from agent.runtime.registry import CapabilityRegistry

MAIN_PRIMITIVE_NAMES: FrozenSet[str] = frozenset(
    {"catalog", "task", "run_action", "reply", "hold"}
)

_ALLOWED_SUGGESTED_MEDIA: FrozenSet[str] = frozenset(
    {"auto", "text", "voice", "photo"}
)


def build_main_primitive_tools(
    allowed_primitives: Optional[FrozenSet[str]] = None,
) -> List[Dict[str, Any]]:
    tools = [
        {
            "type": "function",
            "function": {
                "name": "catalog",
                "description": (
                    "Discover capabilities or load the contract and schema for a specific action_id."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "Optional search query across domains and actions.",
                        },
                        "action_id": {
                            "type": "string",
                            "description": "Optional exact action_id to load its full L2 contract.",
                        },
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "task",
                "description": (
                    "Manage delegated domain subagent tasks (spawn, cancel, status)."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "op": {
                            "type": "string",
                            "enum": ["spawn", "cancel", "status"],
                            "description": "Task lifecycle operation.",
                        },
                        "profile": {
                            "type": "string",
                            "description": "Target subagent profile name when op=spawn.",
                        },
                        "goal": {
                            "type": "string",
                            "description": "Clear objective for the subagent when op=spawn.",
                        },
                        "target_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Exact snapshot target IDs for mutating operations.",
                        },
                        "task_id": {
                            "type": "string",
                            "description": "Task identifier for cancel or status.",
                        },
                        "wait_mode": {
                            "type": "string",
                            "enum": ["sync", "async"],
                            "description": "Wait inline (sync) or return immediately (async).",
                        },
                    },
                    "required": ["op"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "run_action",
                "description": (
                    "Invoke a registered non-subagent runtime action by action_id."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action_id": {
                            "type": "string",
                            "description": "Registered action identifier.",
                        },
                        "args": {
                            "type": "object",
                            "description": "Arguments matching the action contract schema.",
                        },
                    },
                    "required": ["action_id"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "reply",
                "description": (
                    "Commit the structured ReplyDirective for the persona renderer. Sole user egress."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "intent": {
                            "type": "string",
                            "description": "Concise semantic intent of what to communicate.",
                        },
                        "verified_facts": {
                            "type": "array",
                            "items": {"type": "object"},
                            "description": "Verified facts returned by tools or subagents.",
                        },
                        "must_mention": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Specific facts or items that must appear in the reply.",
                        },
                        "must_not_claim": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Claims the renderer must avoid making.",
                        },
                        "suggested_media": {
                            "type": "string",
                            "enum": ["auto", "text", "voice", "photo"],
                            "description": "Suggested output modality.",
                        },
                        "tone_hint": {
                            "type": "string",
                            "description": "Optional brief tone hint without persona prose.",
                        },
                        "display_items": {
                            "type": "array",
                            "items": {"type": "object"},
                            "description": "Ordered items presented to the user for future reference.",
                        },
                    },
                    "required": ["intent"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "hold",
                "description": (
                    "Suspend the turn and release the session lease until the next persisted event."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "reason": {
                            "type": "string",
                            "description": "Why the turn should hold quietly.",
                        },
                    },
                    "required": ["reason"],
                },
            },
        },
    ]
    if allowed_primitives is None:
        return tools
    return [t for t in tools if t["function"]["name"] in allowed_primitives]


def _copy_dict_list(value: Any, field_name: str) -> List[Dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{field_name} must be a list")
    items: List[Dict[str, Any]] = []
    for item in value:
        if isinstance(item, Mapping):
            items.append(dict(json.loads(json.dumps(dict(item), default=str))))
        elif isinstance(item, str) and item.strip():
            items.append({"fact": item.strip()})
        else:
            raise ValueError(f"{field_name} entries must be objects")
    return items


def _copy_str_list(value: Any, field_name: str) -> List[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{field_name} must be a list")
    return [str(item) for item in value]


def parse_reply_directive(
    reply_id: str,
    args: Mapping[str, Any],
) -> ReplyDirective:
    raw_intent = args.get("intent")
    if not isinstance(raw_intent, str) or not raw_intent.strip():
        raise ValueError("reply.intent must be a non-empty string")

    raw_media = args.get("suggested_media") or "auto"
    suggested_media = str(raw_media)
    if suggested_media not in _ALLOWED_SUGGESTED_MEDIA:
        raise ValueError(f"Invalid suggested_media: {suggested_media}")

    raw_tone = args.get("tone_hint")
    tone_hint: Optional[str] = None
    if raw_tone is not None and str(raw_tone).strip():
        tone_hint = str(raw_tone).strip()

    return ReplyDirective(
        reply_id=reply_id,
        intent=raw_intent.strip(),
        verified_facts=_copy_dict_list(args.get("verified_facts"), "verified_facts"),
        must_mention=_copy_str_list(args.get("must_mention"), "must_mention"),
        must_not_claim=_copy_str_list(args.get("must_not_claim"), "must_not_claim"),
        suggested_media=suggested_media,
        tone_hint=tone_hint,
        display_items=_copy_dict_list(args.get("display_items"), "display_items"),
    )


def is_main_commit_primitive(tool_name: str, args: Mapping[str, Any]) -> bool:
    if tool_name in ("reply", "hold"):
        return True
    if tool_name == "task" and args.get("op") == "spawn":
        return True
    return False


def dispatch_catalog_primitive(
    registry: CapabilityRegistry,
    turn_state: TurnState,
    args: Mapping[str, Any],
) -> Dict[str, Any]:
    action_id = args.get("action_id")
    if action_id is not None and str(action_id).strip():
        return registry.get_contract(str(action_id).strip(), turn_state)
    query = str(args.get("query") or "")
    return {
        "status": "ok",
        "actions": registry.catalog_search(query),
    }
