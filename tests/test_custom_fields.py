"""Custom fields: add one to a model, place it on the form (shown only when a rule holds), remove both again.

Alex's first case: two dropdowns on the lead, shown only when Service Interested In (a tags field) has
"Premium Support".
"""

from __future__ import annotations

import re
from xml.etree import ElementTree as ET

import pytest

from conftest import FakeOdoo, _f
from odoo_preview_mcp import odoo_client
from odoo_preview_mcp.errors import OdooError, PolicyViolation, ValidationFailed
from test_service_offline import make_service

pytestmark = pytest.mark.usefixtures("no_unlink_ever")

# Odoo's own lead form, and Studio's changes to it, as on the real database: Studio's fields exist on the form only
# once Studio's change (priority 160) is applied.
BASE_FORM = """<form><sheet><group>
<field name="name"/><field name="partner_id"/>
<field name="expected_revenue"/><field name="priority"/>
<field name="tag_ids"><list><field name="name"/></list></field>
</group></sheet></form>"""
STUDIO = """<data>
<xpath expr="//field[@name='partner_id']" position="after"><field name="x_studio_service_interested_in_1" widget="many2many_tags"/></xpath>
<xpath expr="//field[@name='priority']" position="after"><field name="x_studio_city"/><field name="x_studio_vip"/></xpath>
</data>"""


class FieldsOdoo(FakeOdoo):
    """FakeOdoo plus custom fields, the lead form and form additions, as Odoo 19 handles them."""

    def __post_init__(self) -> None:
        super().__post_init__()
        self.schema["crm.lead"]["x_studio_service_interested_in_1"] = _f("many2many", "Service Interested In", relation="crm.tag")
        self.schema["crm.tag"] = {"name": _f("char", "Name")}
        self.schema["crm.lead"]["x_studio_city"] = _f("char", "City")
        self.schema["crm.lead"]["x_studio_vip"] = _f("boolean", "VIP")
        self.records["crm.tag"] = {10: {"name": "Premium Support"}, 4: {"name": "AI Consultation"}}
        self.records["ir.model"] = {301: {"model": "crm.lead"}}
        self.records["ir.model.fields"] = {}
        self.records["ir.ui.view"] = {
            900: {"name": "crm.lead.form", "model": "crm.lead", "mode": "primary", "priority": 16},
            2944: {"name": "Odoo Studio: crm.lead.form customization", "model": "crm.lead", "mode": "extension",
                   "inherit_id": 900, "priority": 160, "arch_db": STUDIO},
        }
        self.removed: list[tuple[str, list[int]]] = []

    def _matching(self, model, domain):
        def ok(rec, field, op, value):
            have = rec.get(field)
            if op == "=":
                return have == value
            if op == "in":
                return have in value
            if op == "=like":
                return str(have).startswith(value.rstrip("%"))
            if op == "ilike":
                return value.lower() in str(have or "").lower()
            if op == "not like":
                return value not in str(have or "")
            return True
        return [i for i, rec in sorted(self._store(model).items()) if all(ok(rec, *term) for term in domain or [])]

    def _m_search_read(self, model, ids, context, domain=None, fields=None, offset=0, limit=None, order=None, **kw):
        if model in ("ir.model", "ir.model.fields", "ir.ui.view", "ir.actions.server"):
            return [self._row(model, i, fields or []) for i in self._matching(model, domain)][:limit]
        return super()._m_search_read(model, ids, context, domain=domain, fields=fields, offset=offset, limit=limit, order=order, **kw)

    def _m_search_count(self, model, ids, context, domain=None, **kw):
        if model == "ir.ui.view":
            return len(self._matching(model, domain))
        if model == "crm.lead" and domain and str(domain[0][0]).startswith("x_mcp_"):
            return sum(1 for r in self._store(model).values() if r.get(domain[0][0]))
        return super()._m_search_count(model, ids, context, domain=domain, **kw)

    @property
    def form(self) -> str:
        """The form as Odoo builds it: its changes applied from the lowest priority up, then oldest first."""
        arch = BASE_FORM
        changes = sorted((v.get("priority", 16), i) for i, v in self.records["ir.ui.view"].items() if v.get("inherit_id") == 900)
        for _, i in changes:
            for xpath in ET.fromstring(self.records["ir.ui.view"][i]["arch_db"]).findall("xpath"):
                after = xpath.get("expr").split("'")[1]
                if f'<field name="{after}"' not in arch:
                    raise OdooError(f"Element '<xpath expr=\"{xpath.get('expr')}\">' cannot be located in parent view",
                                    kind="validation")
                for added in xpath:
                    rule = added.get("invisible") or ""
                    for used in re.findall(r"[a-z_][a-z0-9_]*", rule):
                        if used.startswith("x_") and f'<field name="{used}"' not in arch:
                            raise OdooError(f"Field '{used}' used in modifier 'invisible' ({rule}) must be present in view",
                                            kind="validation")
                added = "".join(ET.tostring(a, encoding="unicode").strip() for a in xpath)
                arch = re.sub(rf'(<field name="{after}"[^>]*/>)', lambda m: m.group(1) + added, arch, count=1)
        return arch

    def _m_get_views(self, model, ids, context, views=None, options=None):
        return {"views": {"form": {"id": 900, "arch": self.form}}}

    def _m_create(self, model, ids, context, vals_list=None, **kw):
        if model == "ir.model.fields":
            [vals] = vals_list
            assert vals["state"] == "manual" and vals["name"].startswith("x_mcp_")
            meta = _f(vals["ttype"], vals["field_description"])
            if vals["ttype"] == "selection":
                meta["selection"] = [[c[2]["value"], c[2]["name"]] for c in vals["selection_ids"]]
            self.schema["crm.lead"][vals["name"]] = meta
            vals_list = [{**vals, "model": "crm.lead"}]  # Odoo stores the model's name with the field
        if model == "ir.ui.view":
            [vals] = vals_list
            assert ET.fromstring(vals["arch"]).find("xpath").get("expr").endswith("[not(ancestor::field)]")
            [new] = super()._m_create(model, ids, context, vals_list=[{**vals, "arch_db": vals["arch"]}], **kw)
            try:
                self.form  # noqa: B018 - Odoo checks the whole form with the new change before it keeps it
            except OdooError:
                self.records["ir.ui.view"].pop(new)
                raise
            return [new]
        return super()._m_create(model, ids, context, vals_list=vals_list, **kw)

    async def remove_connector_views(self, ids):
        self.removed.append(("ir.ui.view", ids))
        for i in ids:
            self.records["ir.ui.view"].pop(i)

    async def remove_connector_field(self, field_id):
        self.removed.append(("ir.model.fields", [field_id]))
        name = self.records["ir.model.fields"].pop(field_id)["name"]
        self.schema["crm.lead"].pop(name)


def svc_for(fake, **overrides):
    return make_service(fake, **{"mcp_access_mode": "read_write", "mcp_allow_custom_fields": True, **overrides})


@pytest.fixture
def fake() -> FieldsOdoo:
    return FieldsOdoo()


PAID = dict(model="crm.lead", label="Paid leads a month", field_type="selection", options=["Under 50", "50-200", "200+"])
WARM = {"field": "x_studio_service_interested_in_1", "has": "Premium Support"}


async def add_paid(svc):
    token = (await svc.preview_custom_field(**PAID))["confirm_token"]
    return await svc.add_custom_field(**PAID, confirm_token=token)


async def test_a_dropdown_is_previewed_then_added_as_an_x_mcp_field(fake):
    svc = svc_for(fake)
    shown = await svc.preview_custom_field(**PAID)
    assert shown["field"] == {"label": "Paid leads a month", "technical_name": "x_mcp_paid_leads_a_month",
                              "type": "selection (dropdown)", "options": ["Under 50", "50-200", "200+"]}
    assert fake.calls_to("create") == [], "a preview creates nothing"
    done = await svc.add_custom_field(**PAID, confirm_token=shown["confirm_token"])
    assert done["done"].startswith("Added the field 'Paid leads a month' (x_mcp_paid_leads_a_month)")
    [create] = fake.calls_to("create")
    vals = create.kwargs["vals_list"][0]
    assert (vals["model_id"], vals["ttype"], vals["state"]) == (301, "selection", "manual")
    assert [c[2]["name"] for c in vals["selection_ids"]] == ["Under 50", "50-200", "200+"]


async def test_the_field_shows_on_the_form_only_for_premium_support_leads(fake):
    svc = svc_for(fake)
    await add_paid(svc)
    shown = await svc.preview_place_field("crm.lead", "x_mcp_paid_leads_a_month", "x_studio_service_interested_in_1", WARM)
    assert shown["preview"] == ("Place 'Paid leads a month' on the crm.lead form, after Service Interested In, "
                                "Service Interested In has 'Premium Support'.")
    done = await svc.place_field("crm.lead", "x_mcp_paid_leads_a_month", "x_studio_service_interested_in_1", WARM,
                                 shown["confirm_token"])
    assert done["done"].startswith("'Paid leads a month' is on the crm.lead form")
    view = [c for c in fake.calls_to("create") if c.model == "ir.ui.view"][0].kwargs["vals_list"][0]
    assert (view["name"], view["inherit_id"], view["mode"]) == ("mcp_connector.crm.lead.x_mcp_paid_leads_a_month", 900, "extension")
    field = ET.fromstring(view["arch"]).find("xpath/field")
    assert field.attrib == {"name": "x_mcp_paid_leads_a_month", "invisible": "10 not in x_studio_service_interested_in_1"}


@pytest.mark.parametrize(("show_when", "hide"), [
    (None, None),
    ({"field": "x_studio_service_interested_in_1", "has": 4}, "4 not in x_studio_service_interested_in_1"),
    ({"field": "partner_id", "is_set": True}, "not partner_id"),
    ({"field": "expected_revenue", "is": 1000}, "expected_revenue != 1000"),
    ({"field": "priority", "is": "High"}, 'priority != "2"'),
    ({"field": "partner_id", "is": "Acme Corp"}, "partner_id != 1"),
    ({"field": "x_studio_vip", "is": True}, "not x_studio_vip"),
    # Odoo's expression reader does not decode \u escapes: accented text must stay as it is
    ({"field": "x_studio_city", "is": "Café Bengaluru"}, 'x_studio_city != "Café Bengaluru"'),
])
async def test_rules_become_the_forms_hide_condition(fake, show_when, hide):
    svc = svc_for(fake)
    await add_paid(svc)
    shown = await svc.preview_place_field("crm.lead", "x_mcp_paid_leads_a_month", "name", show_when)
    await svc.place_field("crm.lead", "x_mcp_paid_leads_a_month", "name", show_when, shown["confirm_token"])
    view = [c for c in fake.calls_to("create") if c.model == "ir.ui.view"][0].kwargs["vals_list"][0]
    assert ET.fromstring(view["arch"]).find("xpath/field").get("invisible") == hide


@pytest.mark.parametrize(("args", "match"), [
    (("crm.lead", "name", "partner_id", None), "added through Claude"),
    (("crm.lead", "x_mcp_paid_leads_a_month", "nowhere", None), "On the form: Opportunity"),
    (("crm.lead", "x_mcp_paid_leads_a_month", "name", {"field": "type", "is": "lead"}), "not on the form"),
    (("crm.lead", "x_mcp_paid_leads_a_month", "name", {"field": "x_studio_service_interested_in_1", "is": "x"}), 'use "has"'),
    (("crm.lead", "x_mcp_paid_leads_a_month", "name", {"field": "x_studio_service_interested_in_1", "has": "Nope"}), "no Service"),
])
async def test_placements_that_cannot_work_are_refused(fake, args, match):
    svc = svc_for(fake)
    await add_paid(svc)
    with pytest.raises(ValidationFailed, match=match):
        await svc.preview_place_field(*args)
    assert not [c for c in fake.calls_to("create") if c.model == "ir.ui.view"]


async def test_a_field_already_on_the_form_is_not_placed_twice(fake):
    svc = svc_for(fake)
    await add_paid(svc)
    shown = await svc.preview_place_field("crm.lead", "x_mcp_paid_leads_a_month", "name", None)
    await svc.place_field("crm.lead", "x_mcp_paid_leads_a_month", "name", None, shown["confirm_token"])
    with pytest.raises(ValidationFailed, match="already on the crm.lead form"):
        await svc.preview_place_field("crm.lead", "x_mcp_paid_leads_a_month", "partner_id", None)


async def test_removing_takes_the_form_addition_then_the_field_and_says_what_data_goes(fake):
    svc = svc_for(fake)
    await add_paid(svc)
    placed = await svc.preview_place_field("crm.lead", "x_mcp_paid_leads_a_month", "name", WARM)
    await svc.place_field("crm.lead", "x_mcp_paid_leads_a_month", "name", WARM, placed["confirm_token"])
    fake.records["crm.lead"][100]["x_mcp_paid_leads_a_month"] = "under_50"
    [field_id] = list(fake.records["ir.model.fields"])
    [view_id] = [i for i, v in fake.records["ir.ui.view"].items() if v["name"].startswith("mcp_connector.")]
    shown = await svc.preview_remove_custom_field("crm.lead", "x_mcp_paid_leads_a_month")
    assert shown["removes"] == ["the form addition mcp_connector.crm.lead.x_mcp_paid_leads_a_month",
                                "the field 'Paid leads a month' (x_mcp_paid_leads_a_month)"]
    assert shown["warning"].startswith("PERMANENT: the values on 1 record(s)")
    await svc.remove_custom_field("crm.lead", "x_mcp_paid_leads_a_month", shown["confirm_token"])
    assert fake.removed == [("ir.ui.view", [view_id]), ("ir.model.fields", [field_id])]


@pytest.mark.parametrize(("overrides", "match"), [
    ({"mcp_allow_custom_fields": False}, "switched off"),
    ({"mcp_access_mode": "read_only"}, "read-only"),
])
async def test_the_tools_need_their_switch_and_changes_on(fake, overrides, match):
    with pytest.raises(PolicyViolation, match=match):
        await svc_for(fake, **overrides).preview_custom_field(**PAID)


@pytest.mark.parametrize(("model", "field"), [("res.users", "x_mcp_a"), ("ir.ui.view", "x_mcp_a")])
async def test_no_custom_fields_on_system_or_security_models(fake, model, field):
    with pytest.raises(PolicyViolation, match="no custom fields"):
        await svc_for(fake).preview_custom_field(model=model, label="A", field_type="char")


async def test_only_fields_added_through_claude_can_be_removed(fake):
    with pytest.raises(PolicyViolation, match="only custom fields added through Claude"):
        await svc_for(fake).preview_remove_custom_field("crm.lead", "x_studio_service_interested_in_1")


@pytest.mark.parametrize(("method", "rows"), [
    ("remove_connector_field", [{"id": 5, "name": "x_studio_service", "state": "manual"}]),
    ("remove_connector_field", [{"id": 5, "name": "x_mcp_a", "state": "base"}]),
    ("remove_connector_views", [{"id": 5, "name": "crm.lead.form"}]),
])
async def test_the_client_checks_names_in_odoo_before_it_deletes(monkeypatch, method, rows):
    client = odoo_client.OdooClient.__new__(odoo_client.OdooClient)
    sent = []

    async def call(model, m, **kw):
        return rows

    async def send(model, m, **kw):
        sent.append((model, m))

    monkeypatch.setattr(client, "call", call, raising=False)
    monkeypatch.setattr(client, "_send", send, raising=False)
    with pytest.raises(OdooError, match="did not make"):
        await getattr(client, method)(5 if method == "remove_connector_field" else [5])
    assert sent == []


async def test_a_field_another_addition_hangs_off_cannot_be_removed_first(fake):
    svc = svc_for(fake)
    await add_paid(svc)
    big = dict(model="crm.lead", label="Biggest problem", field_type="selection", options=["Slow follow-up", "Other"])
    await svc.add_custom_field(**big, confirm_token=(await svc.preview_custom_field(**big))["confirm_token"])
    for field, after in (("x_mcp_paid_leads_a_month", "name"), ("x_mcp_biggest_problem", "x_mcp_paid_leads_a_month")):
        shown = await svc.preview_place_field("crm.lead", field, after, WARM)
        await svc.place_field("crm.lead", field, after, WARM, shown["confirm_token"])
    with pytest.raises(PolicyViolation, match="x_mcp_biggest_problem is placed right after this field"):
        await svc.preview_remove_custom_field("crm.lead", "x_mcp_paid_leads_a_month")
    assert (await svc.preview_remove_custom_field("crm.lead", "x_mcp_biggest_problem"))["confirm_token"]


async def test_a_field_used_on_other_screens_is_not_removed_half_way(fake):
    svc = svc_for(fake)
    await add_paid(svc)
    fake.records["ir.ui.view"][950] = {"name": "studio_customization.lead_list", "model": "crm.lead",
                                       "arch_db": '<field name="x_mcp_paid_leads_a_month"/>'}
    with pytest.raises(PolicyViolation, match="studio_customization.lead_list"):
        await svc.preview_remove_custom_field("crm.lead", "x_mcp_paid_leads_a_month")


@pytest.mark.parametrize(("show_when", "match"), [
    ({"field": "x_studio_city", "is": "two\nlines"}, "on one line"),
    ({"field": "x_studio_city", "is": "x" * 201}, "1 to 200 characters"),
    ({"field": "expected_revenue", "is": float("inf")}, "ordinary number"),
    ({"field": "priority", "is": "Urgent"}, "not one of Priority's choices"),
])
async def test_rule_values_that_odoo_could_not_read_are_refused(fake, show_when, match):
    svc = svc_for(fake)
    await add_paid(svc)
    with pytest.raises(ValidationFailed, match=match):
        await svc.preview_place_field("crm.lead", "x_mcp_paid_leads_a_month", "name", show_when)


async def test_two_placements_approved_one_after_the_other_both_go_through(fake):
    svc = svc_for(fake)
    await add_paid(svc)
    big = dict(model="crm.lead", label="Biggest problem", field_type="selection", options=["Other"])
    await svc.add_custom_field(**big, confirm_token=(await svc.preview_custom_field(**big))["confirm_token"])
    first = await svc.preview_place_field("crm.lead", "x_mcp_paid_leads_a_month", "name", WARM)
    second = await svc.preview_place_field("crm.lead", "x_mcp_biggest_problem", "partner_id", WARM)
    await svc.place_field("crm.lead", "x_mcp_paid_leads_a_month", "name", WARM, first["confirm_token"])
    done = await svc.place_field("crm.lead", "x_mcp_biggest_problem", "partner_id", WARM, second["confirm_token"])
    assert done["done"].startswith("'Biggest problem' is on the crm.lead form")


async def test_a_field_another_fields_rule_uses_cannot_be_removed_first(fake):
    svc = svc_for(fake)
    await add_paid(svc)
    big = dict(model="crm.lead", label="Biggest problem", field_type="selection", options=["Other"])
    await svc.add_custom_field(**big, confirm_token=(await svc.preview_custom_field(**big))["confirm_token"])
    paid = await svc.preview_place_field("crm.lead", "x_mcp_paid_leads_a_month", "name", None)
    await svc.place_field("crm.lead", "x_mcp_paid_leads_a_month", "name", None, paid["confirm_token"])
    rule = {"field": "x_mcp_paid_leads_a_month", "is": "Under 50"}
    shown = await svc.preview_place_field("crm.lead", "x_mcp_biggest_problem", "partner_id", rule)
    await svc.place_field("crm.lead", "x_mcp_biggest_problem", "partner_id", rule, shown["confirm_token"])
    with pytest.raises(PolicyViolation, match="x_mcp_biggest_problem is placed right after this field or shown by a rule on it"):
        await svc.preview_remove_custom_field("crm.lead", "x_mcp_paid_leads_a_month")


async def test_a_field_an_automation_step_sets_is_not_removed(fake):
    svc = svc_for(fake)
    await add_paid(svc)
    [field_id] = list(fake.records["ir.model.fields"])
    fake.records["ir.actions.server"] = {77: {"name": "Mark paid leads", "update_field_id": field_id}}
    with pytest.raises(PolicyViolation, match="Mark paid leads"):
        await svc.preview_remove_custom_field("crm.lead", "x_mcp_paid_leads_a_month")


# ---------------------------------------------------------------- placing after Studio's changes

BIG = dict(model="crm.lead", label="Biggest problem", field_type="selection", options=["Slow follow-up", "Other"])
BOTH = ["x_mcp_paid_leads_a_month", "x_mcp_biggest_problem"]


async def add_both(svc):
    await add_paid(svc)
    await svc.add_custom_field(**BIG, confirm_token=(await svc.preview_custom_field(**BIG))["confirm_token"])


def top_order(fake) -> list[str]:
    return re.findall(r'<field name="([a-z_0-9]+)"', fake.form.split("<list>")[0])


def placed_views(fake) -> list[dict]:
    return [v for _, v in sorted(fake.records["ir.ui.view"].items()) if v["name"].startswith("mcp_connector.")]


async def test_two_fields_go_right_after_a_studio_field_in_order_shown_for_warm_chain(fake):
    """The case that failed: Odoo applied the addition before Studio's change and could not find the Studio field."""
    svc = svc_for(fake)
    await add_both(svc)
    shown = await svc.preview_place_field("crm.lead", BOTH, "x_studio_service_interested_in_1", WARM)
    assert shown["preview"] == ("Place 'Paid leads a month', 'Biggest problem' on the crm.lead form, after Service "
                                "Interested In, in this order, Service Interested In has 'Premium Support'.")
    assert "after Studio's changes" in shown["how"]
    done = await svc.place_field("crm.lead", BOTH, "x_studio_service_interested_in_1", WARM, shown["confirm_token"])
    assert done["done"].startswith("'Paid leads a month', 'Biggest problem' are on the crm.lead form")
    order = top_order(fake)
    i = order.index("x_studio_service_interested_in_1")
    assert order[i:i + 3] == ["x_studio_service_interested_in_1", *BOTH]
    first, second = placed_views(fake)
    assert first["priority"] > 160 and second["priority"] == first["priority"] + 1
    assert "@name='x_mcp_paid_leads_a_month'" in second["arch_db"], "the second goes right after the first"
    for view in (first, second):
        assert ET.fromstring(view["arch_db"]).find("xpath/field").get("invisible") == "10 not in x_studio_service_interested_in_1"


async def test_an_mcp_field_can_go_after_and_depend_on_another_mcp_field(fake):
    svc = svc_for(fake)
    await add_both(svc)
    first = await svc.preview_place_field("crm.lead", "x_mcp_paid_leads_a_month", "x_studio_city", {"field": "x_studio_vip", "is": True})
    await svc.place_field("crm.lead", "x_mcp_paid_leads_a_month", "x_studio_city", {"field": "x_studio_vip", "is": True},
                          first["confirm_token"])
    rule = {"field": "x_mcp_paid_leads_a_month", "is": "200+"}
    second = await svc.preview_place_field("crm.lead", "x_mcp_biggest_problem", "x_mcp_paid_leads_a_month", rule)
    await svc.place_field("crm.lead", "x_mcp_biggest_problem", "x_mcp_paid_leads_a_month", rule, second["confirm_token"])
    order = top_order(fake)
    assert order[order.index("x_studio_city") + 1:order.index("x_studio_city") + 3] == BOTH


async def test_additions_come_after_every_other_change_to_the_form(fake):
    fake.records["ir.ui.view"][3000] = {"name": "some_module.crm_lead_form", "model": "crm.lead", "mode": "extension",
                                        "inherit_id": 900, "priority": 5000, "arch_db": "<data/>"}
    svc = svc_for(fake)
    await add_paid(svc)
    shown = await svc.preview_place_field("crm.lead", "x_mcp_paid_leads_a_month", "name", None)
    await svc.place_field("crm.lead", "x_mcp_paid_leads_a_month", "name", None, shown["confirm_token"])
    assert placed_views(fake)[0]["priority"] == 5001


async def test_a_form_change_after_the_preview_does_not_make_the_placing_fail(fake):
    svc = svc_for(fake)
    await add_paid(svc)
    shown = await svc.preview_place_field("crm.lead", "x_mcp_paid_leads_a_month", "x_studio_city", None)
    fake.records["ir.ui.view"][3001] = {"name": "Studio again", "model": "crm.lead", "mode": "extension",
                                        "inherit_id": 900, "priority": 2000, "arch_db": "<data/>"}
    done = await svc.place_field("crm.lead", "x_mcp_paid_leads_a_month", "x_studio_city", None, shown["confirm_token"])
    assert done["done"].startswith("'Paid leads a month' is on the crm.lead form")
    assert placed_views(fake)[0]["priority"] == 2001


async def test_studio_moving_the_field_before_takes_the_placed_fields_along(fake):
    svc = svc_for(fake)
    await add_both(svc)
    shown = await svc.preview_place_field("crm.lead", BOTH, "x_studio_service_interested_in_1", WARM)
    await svc.place_field("crm.lead", BOTH, "x_studio_service_interested_in_1", WARM, shown["confirm_token"])
    # someone moves Service Interested In below Priority in Studio, and adds a field there
    fake.records["ir.ui.view"][2944]["arch_db"] = STUDIO.replace("@name='partner_id'", "@name='priority'")
    order = top_order(fake)
    i = order.index("x_studio_service_interested_in_1")
    assert i > order.index("priority") and order[i + 1:i + 3] == BOTH


@pytest.mark.parametrize(("field", "show_when", "match"), [
    ([], None, "list of 1 to 10"),
    (["x_mcp_paid_leads_a_month", "x_mcp_paid_leads_a_month"], None, "list of 1 to 10 different"),
    ([f"x_mcp_{i}" for i in range(11)], None, "list of 1 to 10"),
    (["x_mcp_paid_leads_a_month", "x_studio_city"], None, "'x_studio_city' is not"),
    (BOTH, {"field": "x_mcp_paid_leads_a_month", "is": "200+"}, "cannot use a field placed in the same step"),
])
async def test_groups_that_cannot_be_placed_are_refused(fake, field, show_when, match):
    svc = svc_for(fake)
    await add_both(svc)
    with pytest.raises(ValidationFailed, match=match):
        await svc.preview_place_field("crm.lead", field, "name", show_when)
    assert not placed_views(fake)


async def test_a_group_member_placed_after_another_cannot_be_removed_before_it(fake):
    svc = svc_for(fake)
    await add_both(svc)
    shown = await svc.preview_place_field("crm.lead", BOTH, "name", None)
    await svc.place_field("crm.lead", BOTH, "name", None, shown["confirm_token"])
    with pytest.raises(PolicyViolation, match="x_mcp_biggest_problem is placed right after this field"):
        await svc.preview_remove_custom_field("crm.lead", "x_mcp_paid_leads_a_month")
    shown = await svc.preview_remove_custom_field("crm.lead", "x_mcp_biggest_problem")
    await svc.remove_custom_field("crm.lead", "x_mcp_biggest_problem", shown["confirm_token"])
    assert "x_mcp_paid_leads_a_month" in top_order(fake), "the form still builds"
