"""Shorter answers and a shorter tool list, with no information lost (they are read again at every step of a chat)."""

from __future__ import annotations

import json

import pytest

from conftest import FakeOdoo, _f, build_settings
from odoo_preview_mcp.compact import compact, dumps, expand, slim_schema
from odoo_preview_mcp.server import create_stdio_server
from test_service_offline import make_service

pytestmark = pytest.mark.usefixtures("no_unlink_ever")

BILLS = [
    {"id": 7, "name": "BILL/1", "partner_id": {"id": 39, "name": "Ravi Kumar"}, "amount_total": 100.0,
     "currency_id": {"id": 20, "name": "INR"}, "user_id": None},
    {"id": 8, "name": "BILL/2", "partner_id": {"id": 40, "name": "Northwind Cloud"}, "amount_total": 250.5,
     "currency_id": {"id": 20, "name": "INR"}, "user_id": None},
    {"id": 9, "name": "BILL/3", "partner_id": {"id": 39, "name": "Ravi Kumar"}, "amount_total": 75.0,
     "currency_id": {"id": 20, "name": "INR"}, "user_id": None},
]


def test_a_list_of_records_becomes_a_shorter_table_that_reads_back_the_same():
    payload = {"total_matching": 3, "records": BILLS}
    small = compact(payload)
    table = small["records"]
    assert table["columns"] == ["id", "name", "partner_id", "amount_total"]
    assert table["rows"][1] == [8, "BILL/2", [40, "Northwind Cloud"], 250.5]
    assert table["same_for_all_rows"] == {"currency_id": [20, "INR"], "user_id": None}
    assert len(dumps(small)) < 0.75 * len(json.dumps(payload))
    back = expand(small)["records"]
    assert [row["amount_total"] for row in back] == [100.0, 250.5, 75.0]
    assert all(row["currency_id"] == [20, "INR"] for row in back), "shared values reach every row again"


def test_ids_stay_in_every_row_and_short_lists_keep_their_shared_values():
    same_id = [{"id": 5, "name": "A", "expected_revenue": 1}, {"id": 5, "name": "B", "expected_revenue": 1}]
    table = compact(same_id)
    assert "same_for_all_rows" not in table, "with two rows a shared value is not worth a separate entry"
    assert [row[0] for row in table["rows"]] == [5, 5]


def test_a_table_is_used_only_when_it_is_shorter():
    one = [{"id": 1, "name": "Acme", "note": "x"}]
    assert compact(one) == [{"id": 1, "name": "Acme", "note": "x"}]
    mixed = [{"a": 1}, 2, "three"]
    assert compact(mixed) == mixed


def test_links_become_id_name_pairs_but_other_small_objects_do_not():
    assert compact({"partner_id": {"id": 3, "name": "Acme"}}) == {"partner_id": [3, "Acme"]}
    assert compact({"on": {"id": 3, "name": "Acme", "link": "u"}}) == {"on": {"id": 3, "name": "Acme", "link": "u"}}
    assert compact({"id": 3}) == {"id": 3}


def test_the_schema_loses_titles_and_or_null_but_keeps_field_names_and_meaning():
    schema = {
        "title": "args",
        "type": "object",
        "required": ["model"],
        "properties": {
            "model": {"title": "Model", "type": "string", "description": "Model."},
            "title": {"title": "Title", "anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
            "ids": {"anyOf": [{"type": "array", "items": {"type": "integer"}}, {"type": "null"}], "default": None},
            "either": {"anyOf": [{"type": "string"}, {"type": "integer"}]},
            "flag": {"type": "boolean", "default": False},
        },
    }
    slim = slim_schema(schema)
    assert slim["required"] == ["model"] and "title" not in slim
    props = slim["properties"]
    assert set(props) == {"model", "title", "ids", "either", "flag"}, "a field named 'title' stays"
    assert props["model"] == {"type": "string", "description": "Model."}
    assert props["title"] == {"type": "string"}
    assert props["ids"] == {"type": "array", "items": {"type": "integer"}}
    assert props["either"] == {"anyOf": [{"type": "string"}, {"type": "integer"}]}
    assert props["flag"] == {"type": "boolean", "default": False}


async def test_the_served_tool_list_is_slim_and_change_tools_explain_only_their_token():
    settings = build_settings(mcp_access_mode="read_write", mcp_secret="s" * 32)
    tools = {tool.name: tool for tool in await create_stdio_server(settings).list_tools()}
    for tool in tools.values():
        text = json.dumps(tool.input_schema, separators=(",", ":"))
        assert all("title" not in prop for prop in tool.input_schema["properties"].values()), tool.name
        assert '{"type":"null"}' not in text and '"default":null' not in text, tool.name
    update = tools["odoo_update"].input_schema["properties"]
    assert "description" in update["confirm_token"]
    assert all("description" not in prop for name, prop in update.items() if name != "confirm_token")
    preview = tools["odoo_preview_update"].input_schema["properties"]
    assert "description" in preview["values"], "the preview keeps the explanations"
    assert set(update) == set(preview) | {"confirm_token"}


async def test_money_fields_come_with_their_currency():
    fake = FakeOdoo()
    fake.schema["sale.order"]["currency_id"] = _f("many2one", "Currency", relation="res.currency")
    fake.schema["sale.order"]["amount_total"]["currency_field"] = "currency_id"
    svc = make_service(fake)
    await svc.search("sale.order", None, ["name", "amount_total"], None, None, None, False)
    assert fake.calls_to("search_read")[-1].kwargs["fields"] == ["name", "amount_total", "currency_id"]
    await svc.search("sale.order", None, ["name"], None, None, None, False)
    assert fake.calls_to("search_read")[-1].kwargs["fields"] == ["name"], "no money field, no currency"


async def test_search_answers_say_how_record_links_are_built():
    out = await make_service(FakeOdoo()).search("res.partner", None, ["name"], None, None, None, False)
    assert "Record links: https://odoo.example.com/odoo/res.partner/<id>" in out["notes"]


async def test_describe_model_puts_useful_fields_first_and_lists_the_rest_by_name():
    fake = FakeOdoo()
    svc = make_service(fake)
    out = await svc.describe_model("sale.order", None, 2)
    first = [f["name"] for f in out["fields"]]
    assert first == ["date_order", "name"], "required fields come first"
    assert "partner_id" in out["other_fields"] and "date_order" not in out["other_fields"]
    assert all("help" not in f for f in out["fields"])
    every = [f["name"] for f in (await svc.describe_model("sale.order", None, None))["fields"]]
    assert every.index("amount_total") > every.index("note"), "read-only fields after editable ones"
