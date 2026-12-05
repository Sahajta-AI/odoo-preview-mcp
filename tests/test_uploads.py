"""Upload links: files from the person's computer into Odoo, then onto their records after one approval."""

from __future__ import annotations

import time

import pytest

from conftest import AUDIT_FIELDS, FakeOdoo, _f
from odoo_preview_mcp import uploads
from odoo_preview_mcp.uploads import MAX_FILE_BYTES, UploadLinks, clean_name
from test_bad_day import make_deployment  # noqa: F401  (a fixture)

PDF = b"%PDF-1.4\n" + b"x" * 2000


@pytest.fixture
def files_in_odoo(monkeypatch: pytest.MonkeyPatch):
    """The fake Odoo keeps files and filters them by [field, '=', value] terms, as Odoo does."""
    schema = {
        **AUDIT_FIELDS,
        "name": _f("char", "Name", required=True),
        "description": _f("text", "Description"),
        "checksum": _f("char", "Checksum", readonly=True),
        "mimetype": _f("char", "Type", readonly=True),
        "file_size": _f("integer", "File Size", readonly=True),
        "res_model": _f("char", "Resource Model"),
        "res_id": _f("many2one_reference", "Resource ID", model_field="res_model"),
        "res_field": _f("char", "Resource Field", readonly=True),
        "datas": _f("binary", "File Content"),
    }
    create, search_read, search_count = FakeOdoo._m_create, FakeOdoo._m_search_read, FakeOdoo._m_search_count

    def matching(self, domain):
        return [i for i, rec in sorted(self._store("ir.attachment").items())
                if all(rec.get(f) == v for f, op, v in domain or [] if op == "=")]

    def created(self, model, ids, context, vals_list=None, **kw):
        if model == "ir.attachment":
            import base64
            import hashlib

            self.schema.setdefault("ir.attachment", schema)
            vals_list = [{**v, "create_uid": self.uid, "res_model": False, "res_id": 0, "res_field": False,
                          "checksum": hashlib.sha1(base64.b64decode(v["datas"])).hexdigest(),
                          "file_size": len(base64.b64decode(v["datas"])), "mimetype": "application/pdf"}
                         for v in vals_list or []]
        return create(self, model, ids, context, vals_list=vals_list, **kw)

    def found(self, model, ids, context, domain=None, fields=None, offset=0, limit=None, order=None, **kw):
        if model != "ir.attachment":
            return search_read(self, model, ids, context, domain=domain, fields=fields, offset=offset, limit=limit, order=order, **kw)
        return [self._row(model, i, fields or []) for i in matching(self, domain)][:limit]

    def counted(self, model, ids, context, domain=None, **kw):
        return len(matching(self, domain)) if model == "ir.attachment" else search_count(self, model, ids, context, domain=domain, **kw)

    monkeypatch.setattr(FakeOdoo, "_m_create", created)
    monkeypatch.setattr(FakeOdoo, "_m_search_read", found)
    monkeypatch.setattr(FakeOdoo, "_m_search_count", counted)
    return schema


def test_files_dropped_on_the_page_reach_odoo_and_move_onto_their_records_after_one_yes(make_deployment, files_in_odoo):  # noqa: F811
    env = make_deployment("redis")
    env.odoo.records.schema["ir.attachment"] = files_in_odoo
    _, tokens = env.sign_in()
    access = tokens["access_token"]
    link = env.call(access, "odoo_upload_link").data
    assert link["max_file_size"] == "4 MB per file" and link["upload_id"]
    path = "/upload/" + link["upload_link"].rsplit("/upload/", 1)[1]

    page = env.client.get(path)
    assert page.status_code == 200 and "Upload files to Odoo" in page.text and "priya@example.com" in page.text
    assert "script-src 'nonce-" in page.headers["content-security-policy"]

    first = env.client.post(path, content=PDF, headers={"X-File-Name": "Proposal%20Acme.pdf"})
    second = env.client.post(path, content=PDF + b"2", headers={"X-File-Name": "folder%2FINV-0042.pdf"})
    again = env.client.post(path, content=PDF, headers={"X-File-Name": "Proposal%20Acme.pdf"})
    assert first.json()["ok"] and second.json()["ok"] and again.json()["note"] == "already uploaded", (first.text, second.text)
    stored = env.odoo.records.records["ir.attachment"]
    assert sorted(row["name"] for row in stored.values()) == ["INV-0042.pdf", "Proposal Acme.pdf"], "no folders, no duplicate"
    assert all(row["description"] == uploads.tag(link["upload_id"]) for row in stored.values())

    listed = env.call(access, "odoo_uploaded_files", upload_id=link["upload_id"]).data
    assert [f["on"] for f in listed["files"]] == ["no record yet", "no record yet"] and "ONE odoo_preview_update" in listed["next_step"]
    proposal, invoice = (f["id"] for f in listed["files"])

    moves = {"model": "ir.attachment", "changes": [
        {"ids": [proposal], "values": {"res_model": "crm.lead", "res_id": 100}},
        {"ids": [invoice], "values": {"res_model": "sale.order", "res_id": 5}},
    ]}
    preview = env.call(access, "odoo_preview_update", **moves).data
    assert [m["to"] for m in preview["moves"]] == ["Big deal", "S00005"]
    done = env.call(access, "odoo_update", **moves, confirm_token=preview["confirm_token"])
    assert not done.is_error, done.text
    assert (stored[proposal]["res_model"], stored[proposal]["res_id"]) == ("crm.lead", 100)
    assert (stored[invoice]["res_model"], stored[invoice]["res_id"]) == ("sale.order", 5)


def test_the_page_refuses_big_files_other_types_and_bad_links(make_deployment, files_in_odoo):  # noqa: F811
    env = make_deployment("redis")
    env.odoo.records.schema["ir.attachment"] = files_in_odoo
    _, tokens = env.sign_in()
    link = env.call(tokens["access_token"], "odoo_upload_link").data["upload_link"]
    path = "/upload/" + link.rsplit("/upload/", 1)[1]

    big = env.client.post(path, content=b"x" * (MAX_FILE_BYTES + 1), headers={"X-File-Name": "deck.pdf"})
    assert big.status_code == 413 and "over 4 MB. Attach it in Odoo yourself" in big.json()["error"]
    exe = env.client.post(path, content=b"MZ", headers={"X-File-Name": "setup.exe"})
    assert exe.status_code == 415
    empty = env.client.post(path, content=b"", headers={"X-File-Name": "blank.pdf"})
    assert empty.status_code == 400
    forged = env.client.post(path[:-6] + "AAAAAA", content=PDF, headers={"X-File-Name": "a.pdf"})
    assert forged.status_code == 400 and "expired" in forged.json()["error"]
    assert env.client.get(path[:-6] + "AAAAAA").status_code == 400
    assert "ir.attachment" not in env.odoo.records.records or not env.odoo.records.records["ir.attachment"]


def test_a_link_stops_working_when_the_connection_ends(make_deployment, files_in_odoo):  # noqa: F811
    env = make_deployment("redis")
    env.odoo.records.schema["ir.attachment"] = files_in_odoo
    _, tokens = env.sign_in()
    link = env.call(tokens["access_token"], "odoo_upload_link").data["upload_link"]
    path = "/upload/" + link.rsplit("/upload/", 1)[1]
    [grant] = env.grants()
    env.oauths[-1].store.revoke_grant(grant.grant_id, "test", time.time())
    answer = env.client.post(path, content=PDF, headers={"X-File-Name": "a.pdf"})
    assert answer.status_code == 401 and "Reconnect" in answer.json()["error"]


def test_read_only_connectors_have_no_uploads(make_deployment):  # noqa: F811
    env = make_deployment("redis", mcp_access_mode="read_only")
    assert env.client.get("/upload/anything").status_code == 404


def test_links_expire_after_an_hour_and_cannot_be_forged():
    now = [1_000_000.0]
    links = UploadLinks(secret="s" * 40, public_url="https://x.example", credentials_for_grant=None, make_client=None,
                        record=None, clock=lambda: now[0])
    link = links.new_link("grant-1", "priya@example.com")
    token = link["upload_link"].rsplit("/", 1)[1]
    assert links._open(token)["g"] == "grant-1"
    assert links._open(token[:-4] + "abcd") is None
    other = UploadLinks(secret="t" * 40, public_url="https://x.example", credentials_for_grant=None, make_client=None,
                        record=None, clock=lambda: now[0])
    assert other._open(token) is None, "another server secret cannot read it"
    now[0] += uploads.LINK_SECONDS + 1
    assert links._open(token) is None


@pytest.mark.parametrize(
    ("raw", "clean"),
    [("Proposal Acme.pdf", "Proposal Acme.pdf"), ("clients/2026/INV-1.pdf", "INV-1.pdf"), ("..\\..\\x.pdf", "x.pdf"),
     ("bad\x00name.pdf", "badname.pdf"), ("   ", None), ("..", None)],
)
def test_file_names_lose_folders_and_control_characters(raw, clean):
    assert clean_name(raw) == clean
