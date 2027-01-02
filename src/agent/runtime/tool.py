import inspect
import json
from dataclasses import dataclass
from typing import (
    Any,
    Callable,
    Collection,
    Dict,
    FrozenSet,
    List,
    Optional,
    Tuple,
    get_type_hints,
)

from pydantic import TypeAdapter

DEFAULT_INJECTED_PARAMS: FrozenSet[str] = frozenset({"scope", "turn_state"})


def runtime_injected_params(
    func: Callable[..., Any],
    candidates: Collection[str] = DEFAULT_INJECTED_PARAMS,
) -> Tuple[str, ...]:
    sig = inspect.signature(func)
    candidate_set = frozenset(candidates)
    return tuple(name for name in sig.parameters if name in candidate_set)


def build_args_schema(
    func: Callable[..., Any],
    *,
    exclude_params: Optional[Collection[str]] = DEFAULT_INJECTED_PARAMS,
) -> Dict[str, Any]:
    sig = inspect.signature(func)
    try:
        hints = get_type_hints(func)
    except Exception:
        hints = {}

    excluded = frozenset(exclude_params) if exclude_params is not None else frozenset()
    properties: Dict[str, Any] = {}
    required: List[str] = []

    for param_name, param in sig.parameters.items():
        if param_name in excluded:
            continue
        if param.kind in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        ):
            continue
        annotation = hints.get(param_name, param.annotation)
        if annotation is inspect.Parameter.empty:
            prop_schema: Dict[str, Any] = {}
        else:
            try:
                prop_schema = TypeAdapter(annotation).json_schema()
            except Exception:
                prop_schema = {}

        if param.default is inspect.Parameter.empty:
            required.append(param_name)
        else:
            prop_schema = dict(prop_schema)
            prop_schema.setdefault("default", param.default)

        properties[param_name] = prop_schema

    schema: Dict[str, Any] = {
        "type": "object",
        "properties": properties,
    }
    if required:
        schema["required"] = required
    return schema


def _build_parameters_schema(
    func: Callable[..., Any],
    *,
    exclude_params: Optional[Collection[str]] = None,
) -> Dict[str, Any]:
    return build_args_schema(func, exclude_params=exclude_params)


def serialize_tool_result(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        return str(value)


@dataclass
class ToolSpec:
    name: str
    description: str
    entrypoint: Callable[..., Any]
    parameters: Dict[str, Any]
    stop_after_tool_call: bool = False

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self.entrypoint(*args, **kwargs)

    def to_openai_tool(self) -> Dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


def ensure_tool_spec(
    item: Any,
    *,
    exclude_params: Optional[Collection[str]] = None,
) -> ToolSpec:
    if isinstance(item, ToolSpec):
        return item
    if callable(item):
        description = inspect.getdoc(item) or ""
        name = getattr(item, "__name__", item.__class__.__name__)
        return ToolSpec(
            name=name,
            description=description,
            entrypoint=item,
            parameters=_build_parameters_schema(item, exclude_params=exclude_params),
            stop_after_tool_call=False,
        )
    raise TypeError(f"Unsupported tool object: {type(item).__name__}")


def tool(
    func: Optional[Callable[..., Any]] = None,
    *,
    name: Optional[str] = None,
    description: Optional[str] = None,
    stop_after_tool_call: bool = False,
    exclude_params: Optional[Collection[str]] = None,
) -> Any:
    def _wrap(fn: Callable[..., Any]) -> ToolSpec:
        tool_name = name or fn.__name__
        tool_description = (
            description if description is not None else (inspect.getdoc(fn) or "")
        )
        return ToolSpec(
            name=tool_name,
            description=tool_description,
            entrypoint=fn,
            parameters=_build_parameters_schema(fn, exclude_params=exclude_params),
            stop_after_tool_call=stop_after_tool_call,
        )

    if func is not None:
        return _wrap(func)
    return _wrap
