"""Makes tool answers and the tool list shorter for the AI, without dropping any information.

Every answer stays in the chat and is read again at every later step, so its size is paid many times.
- A list of records becomes a table: the field names once ("columns"), then one row of values per record.
- In a table of 3 or more rows, a value that every row shares is given once ("same_for_all_rows").
- A link to another record, {"id": 7, "name": "Acme"}, becomes [7, "Acme"] (Odoo's own form; the tools accept it back).
A table is used only when it is shorter than the plain list.
"""

from __future__ import annotations

import json
from typing import Any

_SAME_MIN_ROWS = 3
_KEEP_PER_ROW = frozenset({"id"})  # always shown in every row, even when all rows share it
_SEPARATORS = (",", ":")


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=_SEPARATORS, default=str)


def compact(value: Any) -> Any:
    if isinstance(value, dict):
        if len(value) == 2 and "id" in value and "name" in value and not isinstance(value["name"], (dict, list)):
            return [value["id"], value["name"]]
        return {key: compact(item) for key, item in value.items()}
    if isinstance(value, list):
        items = [compact(item) for item in value]
        if len(items) >= 2 and all(isinstance(item, dict) for item in items):
            table = _table(items)
            if len(dumps(table)) < len(dumps(items)):
                return table
        return items
    return value


def expand(value: Any) -> Any:
    """Turns every table back into a list of records (links stay [id, name]). For reading answers back, as tests do."""
    if isinstance(value, dict):
        if set(value) <= {"columns", "rows", "same_for_all_rows"} and {"columns", "rows"} <= set(value):
            same = value.get("same_for_all_rows") or {}
            return [{**dict(zip(value["columns"], map(expand, row))), **same} for row in value["rows"]]
        return {key: expand(item) for key, item in value.items()}
    if isinstance(value, list):
        return [expand(item) for item in value]
    return value


def _table(rows: list[dict]) -> dict:
    columns: list[str] = []
    for row in rows:
        columns.extend(key for key in row if key not in columns)
    same: dict[str, Any] = {}
    if len(rows) >= _SAME_MIN_ROWS:
        for column in columns:
            if column in _KEEP_PER_ROW or not all(column in row for row in rows):
                continue
            first = dumps(rows[0][column])
            if all(dumps(row[column]) == first for row in rows[1:]):
                same[column] = rows[0][column]
    shown = [column for column in columns if column not in same]
    table: dict[str, Any] = {"columns": shown, "rows": [[row.get(column) for column in shown] for row in rows]}
    if same:
        table["same_for_all_rows"] = same
    return table


def slim_schema(schema: Any) -> Any:
    """A tool's input schema without what the AI does not need: per-field titles and the 'or null' of optional fields."""
    if isinstance(schema, list):
        return [slim_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for key, item in schema.items():
        if key == "title" and isinstance(item, str):
            continue
        if key == "default" and item is None:
            continue
        if key == "properties" and isinstance(item, dict):
            out[key] = {name: slim_schema(prop) for name, prop in item.items()}  # a field may be named "title"
            continue
        out[key] = slim_schema(item)
    options = out.get("anyOf")
    if isinstance(options, list):
        kept = [option for option in options if option != {"type": "null"}]
        if len(kept) == 1 and len(kept) < len(options):
            del out["anyOf"]
            out = {**kept[0], **out}
    return out


def slim_tools(mcp: Any) -> None:
    """Applies slim_schema to every registered tool. Arguments are still checked against the full signature.

    A change tool takes exactly the arguments of its preview, which already explains them, so only its
    confirm_token keeps a description.
    """
    for tool in mcp._tool_manager.list_tools():  # the SDK has no public setter for a tool's schema
        schema = slim_schema(tool.parameters)
        properties = schema.get("properties") or {}
        if "confirm_token" in properties:
            for name, prop in properties.items():
                if name != "confirm_token" and isinstance(prop, dict):
                    prop.pop("description", None)
        tool.parameters = schema
