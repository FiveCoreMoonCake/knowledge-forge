"""ToolResult envelope, strict payload-limit pagination, and idempotency (spec 1.2 #2 & #10, 5.0)."""

from __future__ import annotations

import base64
import copy
import json
from typing import Any

from knowledge_forge.core import jsonio
from knowledge_forge.core.errors import KBError

DEFAULT_MAX_CHARS = 8_000
EXEMPT_MAX_CHARS = 12_000
EXEMPT_TOOLS = {"kb_inspect_chunks", "kb_get_batch"}


def max_chars_for_tool(tool_name: str) -> int:
    return EXEMPT_MAX_CHARS if tool_name in EXEMPT_TOOLS else DEFAULT_MAX_CHARS


def encode_cursor(state: dict[str, Any]) -> str:
    raw = json.dumps(state, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: str | None) -> dict[str, Any]:
    if not cursor:
        return {}
    try:
        pad = "=" * ((4 - len(cursor) % 4) % 4)
        raw = base64.urlsafe_b64decode((cursor + pad).encode("ascii"))
        obj = json.loads(raw.decode("utf-8"))
        if not isinstance(obj, dict):
            raise ValueError("cursor not dict")
        return obj
    except Exception:
        raise KBError("INVALID_INPUT", f"无效的分页游标 cursor: {cursor!r}")


def serialize_envelope(env: dict[str, Any]) -> str:
    return jsonio.dumps(env)


def _truncate_str_fields(item: Any, budget: int) -> Any:
    if isinstance(item, str):
        return item[: max(32, budget)] + "…" if len(item) > budget else item
    if isinstance(item, dict):
        out = {}
        per = max(48, budget // max(1, len(item)))
        for k, v in item.items():
            out[k] = _truncate_str_fields(v, per)
        return out
    if isinstance(item, list):
        return [_truncate_str_fields(x, max(32, budget // max(1, len(item)))) for x in item[:10]]
    return item


def paginate_list_in_envelope(
    tool_name: str,
    base_data: dict[str, Any],
    list_key: str,
    full_items: list[Any],
    *,
    cursor: str | None = None,
    content_trust: bool = False,
    extra_cursor_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Pack ``full_items[offset:]`` into ``base_data[list_key]`` strictly within tool char limit."""
    limit = max_chars_for_tool(tool_name)
    cstate = decode_cursor(cursor)
    offset = int(cstate.get("offset", 0))
    if offset < 0 or offset > len(full_items):
        offset = min(max(0, offset), len(full_items))

    selected: list[Any] = []
    idx = offset
    while idx < len(full_items):
        cand_items = selected + [full_items[idx]]
        has_more = (idx + 1) < len(full_items)
        cand_data = {**base_data, list_key: cand_items}
        env: dict[str, Any] = {"ok": True, "data": cand_data}
        if content_trust:
            env["content_trust"] = "untrusted_source"
        if has_more or True:
            # Reserve room for truncated + next_cursor even if it turns out to be the boundary item
            probe_env = {
                **env,
                "truncated": True,
                "next_cursor": encode_cursor({**(extra_cursor_state or {}), "offset": idx + 1}),
            }
        if len(serialize_envelope(probe_env if has_more else env)) <= limit:
            selected.append(full_items[idx])
            idx += 1
            # Re-verify if adding truncated fields when stopping at next iteration would overflow
            if len(selected) > 1:
                stop_probe = {
                    "ok": True,
                    "data": {**base_data, list_key: selected},
                    "truncated": True,
                    "next_cursor": encode_cursor({**(extra_cursor_state or {}), "offset": idx}),
                }
                if content_trust:
                    stop_probe["content_trust"] = "untrusted_source"
                if idx < len(full_items) and len(serialize_envelope(stop_probe)) > limit:
                    selected.pop()
                    idx -= 1
                    break
        else:
            if not selected:
                # Single item alone exceeds limit -> shrink string fields deterministically so forward progress holds
                shrunk = _truncate_str_fields(copy.deepcopy(full_items[idx]), limit // 2)
                selected.append(shrunk)
                idx += 1
            break

    final_data = {**base_data, list_key: selected}
    out_env: dict[str, Any] = {"ok": True, "data": final_data}
    if content_trust:
        out_env["content_trust"] = "untrusted_source"
    if idx < len(full_items):
        out_env["truncated"] = True
        out_env["next_cursor"] = encode_cursor({**(extra_cursor_state or {}), "offset": idx})

    # Final hard guard: never exceed limit
    while len(serialize_envelope(out_env)) > limit and final_data[list_key]:
        if len(final_data[list_key]) > 1:
            final_data[list_key].pop()
            idx -= 1
            out_env["truncated"] = True
            out_env["next_cursor"] = encode_cursor({**(extra_cursor_state or {}), "offset": idx})
        else:
            final_data[list_key][0] = _truncate_str_fields(final_data[list_key][0], limit // 4)
            break
    return out_env


def make_ok(
    tool_name: str,
    data: Any,
    *,
    content_trust: bool = False,
) -> dict[str, Any]:
    limit = max_chars_for_tool(tool_name)
    env: dict[str, Any] = {"ok": True, "data": data}
    if content_trust:
        env["content_trust"] = "untrusted_source"
    raw = serialize_envelope(env)
    if len(raw) <= limit:
        return env
    # Deterministic safeguard if any non-list dict unexpectedly grows large
    shrunk = _truncate_str_fields(copy.deepcopy(data), limit // 2)
    env2: dict[str, Any] = {"ok": True, "data": shrunk, "truncated": True, "next_cursor": encode_cursor({"offset": 1})}
    if content_trust:
        env2["content_trust"] = "untrusted_source"
    return env2


def make_error(err: KBError, tool_name: str = "") -> dict[str, Any]:
    limit = max_chars_for_tool(tool_name)
    env: dict[str, Any] = {"ok": False, "error": err.to_error()}
    if err.data is not None:
        env["data"] = err.data
    if len(serialize_envelope(env)) > limit and err.data is not None:
        env["data"] = _truncate_str_fields(copy.deepcopy(err.data), limit // 3)
    return env
