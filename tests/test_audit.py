"""The audit line keeps the gist of an error, not the values Odoo quotes in it (issue #6)."""

import json

from odoo_preview_mcp.audit import AuditLog


def audit_line(tmp_path, **fields):
    path = tmp_path / "audit.jsonl"
    AuditLog(str(path)).record(user="alice@example.com", uid=7, tool="odoo_update", outcome="error", **fields)
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    return json.loads(lines[0]), lines[0]


def test_quoted_values_in_an_error_do_not_reach_the_audit_line(tmp_path):
    error = (
        "ValidationError: The value 'ACME Holdings Ltd' is not valid for field \"Customer\" "
        "(IBAN 'DE89370400440532013000')"
    )
    entry, raw = audit_line(tmp_path, model="res.partner", ids=[42], detail=error)
    assert "ACME Holdings" not in raw
    assert "DE89370400440532013000" not in raw
    assert "Customer" not in raw
    assert entry["detail"].startswith("ValidationError: The value '…' is not valid for field '…'")


def test_the_detail_is_bounded_and_on_one_line(tmp_path):
    entry, _ = audit_line(tmp_path, detail="line one\nline two " + "x" * 1000)
    assert "\n" not in entry["detail"]
    assert len(entry["detail"]) <= 200


def test_no_detail_means_no_detail_key(tmp_path):
    entry, _ = audit_line(tmp_path)
    assert "detail" not in entry
