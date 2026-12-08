"""Custom fields, each step behind one preview and one approval: add a field to a model, place it on the model's
form (optionally shown only when a condition holds), and remove both again.

This is not Studio. The connector writes the field definition and a small form addition itself, from a few plain
choices; Claude never sends screen code, so no form can be edited freely. Only what this connector made can be
removed: fields named x_mcp_* and form additions named mcp_connector.*, which OdooClient checks again in Odoo before
it deletes anything. Switched on by MCP_ALLOW_CUSTOM_FIELDS.

OdooService inherits these methods (service.py).
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from typing import Any
from xml.etree import ElementTree as ET

from .errors import PolicyViolation, ValidationFailed
from .odoo_client import CONNECTOR_FIELD_PREFIX, CONNECTOR_VIEW_PREFIX

FIELD_MODEL = "ir.model.fields"
VIEW_MODEL = "ir.ui.view"
FIELD_TYPES = {
    "char": "short text", "text": "long text", "boolean": "yes/no", "integer": "whole number",
    "float": "decimal number", "date": "date", "datetime": "date and time", "selection": "dropdown",
    "many2one": "link to one record",
}
_MAX_OPTIONS = 50
_X2MANY = ("many2many", "one2many")
_MAX_PLACED = 10
# Studio's changes have priority 160; connector additions come after every change to the form (see _priority).
_CONNECTOR_PRIORITY = 1000


def _slug(text: str, limit: int) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_")[:limit].strip("_")


def _top_fields(node: ET.Element) -> list[ET.Element]:
    """The form's own <field> elements, not those inside a list or form of a one2many/many2many."""
    found = []
    for child in node:
        if child.tag == "field":
            found.append(child)
        else:
            found.extend(_top_fields(child))
    return found


def _same(a: Any, b: Any) -> bool:
    return str(a).strip().lower() == str(b).strip().lower()


class CustomFieldTools:
    """Mixed into OdooService (which provides _op, _change, _approve, _send, _fields, _run_steps, ...)."""

    def _custom_fields_on(self) -> None:
        self._require_read_write()
        if not self.settings.mcp_allow_custom_fields:
            raise PolicyViolation(
                "adding custom fields is switched off for Claude on this connection (MCP_ALLOW_CUSTOM_FIELDS). Add them "
                f"in Odoo Studio, or ask {self.settings.mcp_admin_contact.strip() or 'your Odoo admin'}"
            )

    def _model_for_fields(self, model: Any) -> str:
        if not isinstance(model, str):
            raise ValidationFailed("model must be a technical model name such as crm.lead")
        reason = self.policy.model_write_block_reason(model)
        if reason:
            raise PolicyViolation(f"no custom fields on {model}: {reason}")
        return model

    # ================================================================== adding a field

    async def _field_plan(self, model: Any, label: Any, field_type: Any, options: Any, relation: Any, help_text: Any) -> dict:
        self._custom_fields_on()
        model = self._model_for_fields(model)
        fields = await self.validator.fields_of(model, refresh=True)
        if not isinstance(label, str) or not label.strip() or len(label.strip()) > 60:
            raise ValidationFailed("label must be the field's name as people will see it, 1 to 60 characters")
        label = label.strip()
        slug = _slug(label, 40)
        if not slug:
            raise ValidationFailed("label needs at least one letter or digit")
        name = f"{CONNECTOR_FIELD_PREFIX}{slug}"
        if name in fields:
            raise ValidationFailed(f"{model} already has a field {name}; choose another label")
        if field_type not in FIELD_TYPES:
            raise ValidationFailed(f"field_type must be one of: {', '.join(f'{k} ({v})' for k, v in FIELD_TYPES.items())}")
        values: dict[str, Any] = {"name": name, "field_description": label, "ttype": field_type, "state": "manual"}
        shown: dict[str, Any] = {"label": label, "technical_name": name, "type": f"{field_type} ({FIELD_TYPES[field_type]})"}
        if field_type == "selection":
            if not isinstance(options, list) or not 1 <= len(options) <= _MAX_OPTIONS:
                raise ValidationFailed(f"a dropdown needs options: a list of 1 to {_MAX_OPTIONS} choices, e.g. [\"Under 50\", \"50-200\"]")
            choices = []
            for option in options:
                if not isinstance(option, str) or not option.strip() or len(option.strip()) > 80:
                    raise ValidationFailed("each option must be a short text (up to 80 characters)")
                key = _slug(option, 60) or f"option_{len(choices) + 1}"
                if any(key == k for k, _ in choices):
                    raise ValidationFailed(f"two options would be stored the same way ('{option}'); make them differ")
                choices.append((key, option.strip()))
            values["selection_ids"] = [[0, 0, {"value": k, "name": n, "sequence": i}] for i, (k, n) in enumerate(choices, 1)]
            shown["options"] = [n for _, n in choices]
        elif options is not None:
            raise ValidationFailed("options are only for a dropdown (field_type selection)")
        if field_type == "many2one":
            if not isinstance(relation, str) or self.policy.model_read_block_reason(relation):
                raise ValidationFailed("relation must be the model the field links to, such as res.partner, and readable here")
            await self.validator.fields_of(relation)  # it must exist
            values["relation"] = relation
            shown["links_to"] = relation
        elif relation is not None:
            raise ValidationFailed("relation is only for a link to one record (field_type many2one)")
        if help_text is not None:
            if not isinstance(help_text, str) or len(help_text) > 300:
                raise ValidationFailed("help must be a short text (up to 300 characters)")
            values["help"] = help_text.strip()
            shown["help"] = values["help"]
        same_label = sorted(n for n, m in fields.items() if _same(m.get("string"), label))
        warnings = [f"{model} already has a field labelled '{label}' ({', '.join(same_label)}): two fields with one "
                    "name are easy to mix up"] if same_label else []
        rows = await self.client.call("ir.model", "search_read", domain=[["model", "=", model]], fields=["id"], limit=1)
        if not rows:
            raise ValidationFailed(f"Odoo has no model {model}")
        values["model_id"] = rows[0]["id"]
        payload = {"op": "custom_field", "who": self.user_key, "model": model, "values": values}
        return {"model": model, "values": values, "shown": shown, "warnings": warnings, "payload": payload}

    async def preview_custom_field(self, model, label, field_type, options=None, relation=None, help_text=None) -> dict:
        async with self._op("odoo_preview_custom_field", "read", model=FIELD_MODEL):
            plan = await self._field_plan(model, label, field_type, options, relation, help_text)
            result: dict[str, Any] = {
                "preview": f"Add the field '{plan['shown']['label']}' to {plan['model']}. It is empty on every record "
                           "until someone fills it in, and does not show on any screen until it is placed on a form "
                           "(odoo_preview_place_field).",
                "field": plan["shown"],
                "undo": "odoo_preview_remove_custom_field removes it again (with what was filled in).",
                "confirm_token": self.shared.signer.issue(plan["payload"]),
                "next_step": "Show the person the field. Only if they approve, call odoo_add_custom_field with the same "
                             f"arguments plus this confirm_token (valid {self.shared.signer.valid_for}).",
            }
            if plan["warnings"]:
                result["warnings"] = plan["warnings"]
            return result

    async def add_custom_field(self, model, label, field_type, options=None, relation=None, help_text=None,
                               confirm_token=None) -> dict:
        async with self._change("odoo_add_custom_field", model=model if isinstance(model, str) else FIELD_MODEL,
                                method="add_custom_field") as attempt:
            plan = await self._field_plan(model, label, field_type, options, relation, help_text)
            token = self._approve(confirm_token, plan["payload"], always=True)
            await self._send(attempt, token, lambda: self.client.call(FIELD_MODEL, "create", vals_list=[plan["values"]]),
                             check=lambda: self._field_now(plan["model"], plan["values"]["name"]))
            self.validator.schema.forget(plan["model"])
            fields = await self._in_time(self.validator.fields_of(plan["model"], refresh=True), attempt)
            name = plan["values"]["name"]
            return {
                "done": f"Added the field '{plan['shown']['label']}' ({name}) to {plan['model']}."
                        if name in fields else "Odoo accepted the field, but it does not show in the model yet; check in Odoo.",
                "field": plan["shown"],
                "next_step": "To show it on the form: odoo_preview_place_field.",
            }

    # ================================================================== placing it on the form

    async def _form(self, model: str) -> tuple[int, str, ET.Element]:
        views = await self.client.call(model, "get_views", views=[[False, "form"]])
        form = ((views or {}).get("views") or {}).get("form") or {}
        if not form.get("arch") or not form.get("id"):
            raise ValidationFailed(f"{model} has no form screen to place a field on")
        return form["id"], form["arch"], ET.fromstring(form["arch"])

    async def _condition(self, model: str, fields: dict, top: list[str], show_when: Any) -> tuple[str, str]:
        """The form's 'hide when' expression for a 'show only when' rule, and the rule in plain words."""
        if not isinstance(show_when, dict) or "field" not in show_when or len(show_when) != 2:
            raise ValidationFailed('show_when must look like {"field": <field>, "is": <value>}, {"field": ..., "has": '
                                   '<value>} (for a tags field), or {"field": ..., "is_set": true}')
        name = show_when["field"]
        meta = fields.get(name) if isinstance(name, str) else None
        if meta is None:
            raise ValidationFailed(f"show_when: {model} has no field {name!r}")
        if name not in top:
            raise ValidationFailed(f"show_when: {meta.get('string')} ({name}) is not on the form, and a rule can only use "
                                   "fields that are on it")
        label, ftype = meta.get("string") or name, meta.get("type")
        if "is_set" in show_when:
            if not isinstance(show_when["is_set"], bool):
                raise ValidationFailed("show_when is_set must be true or false")
            return (f"not {name}", f"{label} is filled in") if show_when["is_set"] else (name, f"{label} is empty")
        key = "has" if "has" in show_when else "is" if "is" in show_when else None
        if key is None:
            raise ValidationFailed('show_when needs "is", "has" or "is_set"')
        value = show_when[key]
        if (key == "has") != (ftype in _X2MANY):
            raise ValidationFailed(f"show_when: use \"has\" for a tags (many2many) field and \"is\" for others; "
                                   f"{label} is a {ftype} field")
        if ftype in (*_X2MANY, "many2one"):
            record = await self._record_named(meta["relation"], value, label)
            return ((f"{record[0]} not in {name}", f"{label} has '{record[1]}'") if key == "has"
                    else (f"{name} != {record[0]}", f"{label} is '{record[1]}'"))
        if ftype == "selection":
            match = [k for k, v in meta.get("selection") or [] if _same(k, value) or _same(v, value)]
            if len(match) != 1:
                raise ValidationFailed(f"show_when: {value!r} is not one of {label}'s choices: "
                                       f"{', '.join(str(v) for _, v in meta.get('selection') or [])}")
            shown = dict(meta.get("selection") or [])[match[0]]
            return f"{name} != {json.dumps(match[0], ensure_ascii=False)}", f"{label} is '{shown}'"
        if ftype == "boolean":
            if not isinstance(value, bool):
                raise ValidationFailed(f"show_when: {label} is yes/no; give true or false")
            return (f"not {name}", f"{label} is ticked") if value else (name, f"{label} is not ticked")
        if ftype in ("char", "text") and isinstance(value, str):
            if not 0 < len(value) <= 200 or any(unicodedata.category(ch)[0] == "C" for ch in value):
                raise ValidationFailed("show_when: the text must be 1 to 200 characters, on one line")
            # ensure_ascii=False: Odoo's expression reader does not decode \u escapes, so "Café" must stay as it is
            return f"{name} != {json.dumps(value, ensure_ascii=False)}", f"{label} is '{value}'"
        if ftype in ("integer", "float", "monetary") and isinstance(value, (int, float)) and not isinstance(value, bool):
            if not math.isfinite(value):
                raise ValidationFailed("show_when: the number must be an ordinary number")
            return f"{name} != {value}", f"{label} is {value}"
        raise ValidationFailed(f"show_when: {label} ({ftype}) cannot be used with {value!r}")

    async def _record_named(self, relation: str, value: Any, label: str) -> tuple[int, str]:
        self.policy.check_read(relation)
        if isinstance(value, int) and not isinstance(value, bool):
            rows = await self.client.call(relation, "read", ids=[value], fields=["display_name"])
            if rows:
                return rows[0]["id"], rows[0]["display_name"]
        elif isinstance(value, str) and value.strip():
            found = await self.client.call(relation, "name_search", name=value.strip(), operator="=ilike", limit=3) or []
            if len(found) == 1:
                return found[0][0], found[0][1]
            if len(found) > 1:
                raise ValidationFailed(f"show_when: several {label} values are called {value!r}; give the id")
        raise ValidationFailed(f"show_when: no {label} value {value!r} ({relation}); give its exact name or id")

    async def _place_plan(self, model: Any, field: Any, after_field: Any, show_when: Any) -> dict:
        self._custom_fields_on()
        model = self._model_for_fields(model)
        fields = await self.validator.fields_of(model, refresh=True)
        names = [field] if isinstance(field, str) else field
        if (not isinstance(names, list) or not 0 < len(names) <= _MAX_PLACED
                or len(set(map(str, names))) != len(names)):
            raise ValidationFailed(f"field must be one custom field, or a list of 1 to {_MAX_PLACED} different ones to place "
                                   "together in that order")
        for name in names:
            if not isinstance(name, str) or not name.startswith(CONNECTOR_FIELD_PREFIX) or name not in fields:
                raise ValidationFailed(f"field must be a custom field added through Claude (its name starts with "
                                       f"{CONNECTOR_FIELD_PREFIX}) that exists on {model}; {name!r} is not")
        # The form as Odoo shows it: Studio's changes and earlier connector additions included. The new additions
        # are applied after every other change to this form (see _priority), so they see exactly this form.
        form_id, arch, root = await self._form(model)
        everywhere = [f.get("name") for f in root.iter("field")]
        top = [f.get("name") for f in _top_fields(root)]
        for name in names:
            if name in everywhere:
                raise ValidationFailed(f"{fields[name].get('string')} is already on the {model} form")
        if not isinstance(after_field, str) or after_field not in top:
            listed = ", ".join(f"{fields.get(n, {}).get('string') or n} ({n})" for n in dict.fromkeys(top) if n)
            raise ValidationFailed(f"after_field must be a field on the form to place it after. On the form: {listed}")
        if top.count(after_field) != 1:
            raise ValidationFailed(f"{after_field} appears {top.count(after_field)} times on the form; choose a field "
                                   "that appears once")
        where = f"after {fields[after_field].get('string') or after_field}"
        hide, rule = (None, "always shown")
        if show_when is not None:
            if isinstance(show_when, dict) and show_when.get("field") in names:
                raise ValidationFailed("show_when: a rule cannot use a field placed in the same step; place that field "
                                       "first, then place the others with the rule")
            hide, rule = await self._condition(model, fields, top, show_when)
        views = []
        for name in names:
            view = f"{CONNECTOR_VIEW_PREFIX}{model}.{name}"
            if await self.client.call(VIEW_MODEL, "search_count", domain=[["name", "=", view]]):
                raise ValidationFailed(f"a form addition {view} already exists")
            views.append(view)
        values = []
        for index, (name, view) in enumerate(zip(names, views, strict=True)):
            anchor = after_field if index == 0 else names[index - 1]  # each field right after the one before it
            data = ET.Element("data")
            # the form's own field, not one with the same name inside a sub-list
            xpath = ET.SubElement(data, "xpath", {"expr": f"//field[@name='{anchor}'][not(ancestor::field)]", "position": "after"})
            ET.SubElement(xpath, "field", {"name": name, **({"invisible": hide} if hide else {})})
            values.append({"name": view, "model": model, "inherit_id": form_id, "mode": "extension",
                           "arch": ET.tostring(data, encoding="unicode")})
        # The approval covers what the person sees (fields, place, rule); the priority is worked out again when placing.
        payload = {"op": "place_field", "who": self.user_key, "values": values}
        labels = [fields[n].get("string") or n for n in names]
        return {"model": model, "fields": names, "form_id": form_id, "label": "', '".join(labels), "where": where,
                "rule": rule, "values": values, "payload": payload}

    async def _priority(self, form_id: int) -> int:
        """A priority after every other change to this form, Studio's included, so a new addition can use their fields.

        Odoo applies the changes to a form from the lowest priority up (then oldest first). Studio's changes have
        priority 160; with less, Odoo applied the addition first and could not find a field Studio added.
        """
        rows = await self.client.call(VIEW_MODEL, "search_read", domain=[["inherit_id", "=", form_id]],
                                      fields=["priority"], context={"active_test": False}) or []
        return max([_CONNECTOR_PRIORITY - 1, *(int(r.get("priority") or 0) for r in rows)]) + 1

    async def preview_place_field(self, model, field, after_field, show_when=None) -> dict:
        async with self._op("odoo_preview_place_field", "read", model=VIEW_MODEL):
            plan = await self._place_plan(model, field, after_field, show_when)
            several = len(plan["fields"]) > 1
            return {
                "preview": (f"Place '{plan['label']}' on the {plan['model']} form, {plan['where']}"
                            f"{', in this order' if several else ''}, {plan['rule']}."),
                "where": plan["where"],
                "shown": plan["rule"] if plan["rule"] == "always shown" else f"only when {plan['rule']}",
                "how": (f"{'Small form additions' if several else 'A small form addition'} named "
                        f"{', '.join(v['name'] for v in plan['values'])}, made by the connector, on the main {plan['model']} "
                        "form (the one Odoo opens by default). They are applied after Studio's changes, so fields added "
                        "in Studio can be used. The form itself is not edited, and removing an addition puts it back "
                        "as it was."),
                "later": ("If someone moves the field placed after in Studio, these fields move with it. Studio cannot "
                          "remove that field, or place something next to a field placed here, while these stay: Odoo "
                          "refuses that Studio change and the form keeps working."),
                "confirm_token": self.shared.signer.issue(plan["payload"]),
                "next_step": "Show the person where the field goes and when it shows. Only if they approve, call "
                             "odoo_place_field with the same arguments plus this confirm_token "
                             f"(valid {self.shared.signer.valid_for}).",
            }

    async def place_field(self, model, field, after_field, show_when=None, confirm_token=None) -> dict:
        names = [field] if isinstance(field, str) else field if isinstance(field, list) else None
        async with self._change("odoo_place_field", model=model if isinstance(model, str) else VIEW_MODEL,
                                fields=[n for n in names if isinstance(n, str)] if names else None,
                                method="place_field") as attempt:
            plan = await self._place_plan(model, field, after_field, show_when)
            token = self._approve(confirm_token, plan["payload"], always=True)
            first = await self._priority(plan["form_id"])
            steps = []
            for index, values in enumerate(plan["values"]):
                vals = {**values, "priority": first + index}  # later fields after earlier ones
                steps.append((f"place {plan['fields'][index]}",
                              lambda vals=vals: self.client.call(VIEW_MODEL, "create", vals_list=[vals])))
            names_now = [v["name"] for v in plan["values"]]
            await self._run_steps(attempt, token, steps, lambda: self._views_now(names_now))
            _, _, root = await self._in_time(self._form(plan["model"]), attempt)
            shown = {f.get("name") for f in root.iter("field")}
            placed = all(n in shown for n in plan["fields"])
            return {
                "done": (f"'{plan['label']}' {'are' if len(plan['fields']) > 1 else 'is'} on the {plan['model']} form, "
                         f"{plan['where']}, {plan['rule']}."
                         if placed else "Odoo accepted the form addition, but the field does not show on the form; check in Odoo."),
                "check": "Open a record in Odoo (reload the page) to see it.",
            }

    # ================================================================== removing it again

    async def _remove_plan(self, model: Any, field: Any) -> dict:
        self._custom_fields_on()
        model = self._model_for_fields(model)
        if not isinstance(field, str) or not field.startswith(CONNECTOR_FIELD_PREFIX):
            raise PolicyViolation(f"only custom fields added through Claude (named {CONNECTOR_FIELD_PREFIX}...) can be "
                                  "removed here; remove others in Odoo Studio")
        rows = await self.client.call(FIELD_MODEL, "search_read", domain=[["model", "=", model], ["name", "=", field]],
                                      fields=["field_description", "state", "ttype"], limit=1)
        if not rows:
            raise ValidationFailed(f"{model} has no field {field}")
        row = rows[0]
        if row.get("state") != "manual":
            raise PolicyViolation(f"{field} is not a custom field; it cannot be removed")
        views = await self.client.call(VIEW_MODEL, "search_read", domain=[["name", "=like", f"{CONNECTOR_VIEW_PREFIX}%"],
                                       ["model", "=", model]], fields=["name", "arch_db"], limit=50) or []
        mine = [v for v in views if v.get("name") == f"{CONNECTOR_VIEW_PREFIX}{model}.{field}"]
        uses = re.compile(rf"\b{re.escape(field)}\b")
        # another field placed right after this one, or shown by a rule on it, would break: Odoo would stop half-way
        leaning = [v["name"].rsplit(".", 1)[-1] for v in views if v not in mine and uses.search(str(v.get("arch_db") or ""))]
        if leaning:
            raise PolicyViolation(f"{', '.join(leaning)} is placed right after this field or shown by a rule on it; remove "
                                  "that first")
        others = await self.client.call(VIEW_MODEL, "search_read", domain=[["arch_db", "ilike", field],
                                        ["name", "not like", CONNECTOR_VIEW_PREFIX]], fields=["name", "arch_db"], limit=20) or []
        others = [v for v in others if uses.search(str(v.get("arch_db") or ""))]
        if others:
            raise PolicyViolation(f"{field} is also used on screens not made through Claude ({', '.join(v['name'] for v in others)}); "
                                  "take it off those in Odoo Studio first")
        steps = await self.client.call("ir.actions.server", "search_read", domain=[["update_field_id", "=", row["id"]]],
                                       fields=["name"], limit=5) or []
        if steps:
            raise PolicyViolation(f"automation step(s) set this field ({', '.join(s['name'] for s in steps)}); Odoo would "
                                  "delete them with it. Remove or change them in Odoo first")
        filled_domain = [[field, "=", True]] if row.get("ttype") == "boolean" else [[field, "!=", False]]
        filled = await self.client.call(model, "search_count", domain=filled_domain, context={"active_test": False})
        payload = {"op": "remove_field", "who": self.user_key, "model": model, "field_id": row["id"],
                   "views": sorted(v["id"] for v in mine), "filled": filled}
        return {"model": model, "field": field, "label": row.get("field_description") or field, "field_id": row["id"],
                "views": mine, "filled": filled, "payload": payload}

    async def preview_remove_custom_field(self, model, field) -> dict:
        async with self._op("odoo_preview_remove_custom_field", "read", model=FIELD_MODEL):
            plan = await self._remove_plan(model, field)
            removed = [f"the form addition {v['name']}" for v in plan["views"]] + [f"the field '{plan['label']}' ({plan['field']})"]
            result: dict[str, Any] = {
                "preview": f"Remove '{plan['label']}' from {plan['model']}: {'; '.join(removed)}.",
                "removes": removed,
                "data_lost": (f"{plan['filled']} record(s) have a value in this field; it is deleted with the field and "
                              "cannot be brought back" if plan["filled"] else "No record has a value in this field."),
                "confirm_token": self.shared.signer.issue(plan["payload"]),
                "next_step": "Show the person what is removed and what data is lost. Only if they approve, call "
                             "odoo_remove_custom_field with the same arguments plus this confirm_token "
                             f"(valid {self.shared.signer.valid_for}).",
            }
            if plan["filled"]:
                result["warning"] = f"PERMANENT: the values on {plan['filled']} record(s) are deleted for good."
            return result

    async def remove_custom_field(self, model, field, confirm_token=None) -> dict:
        async with self._change("odoo_remove_custom_field", model=model if isinstance(model, str) else FIELD_MODEL,
                                fields=[field] if isinstance(field, str) else None, method="remove_custom_field") as attempt:
            plan = await self._remove_plan(model, field)
            token = self._approve(confirm_token, plan["payload"], always=True)
            steps = []
            if plan["views"]:
                ids = [v["id"] for v in plan["views"]]
                steps.append(("remove it from the form", lambda: self.client.remove_connector_views(ids)))
            steps.append(("remove the field", lambda: self.client.remove_connector_field(plan["field_id"])))
            done = await self._run_steps(attempt, token, steps, lambda: self._field_now(plan["model"], plan["field"]))
            answer = {"done": f"Removed '{plan['label']}' from {plan['model']}: " + "; ".join(done) + "."}
            try:
                answer["now"] = await self._in_time(self._field_now(plan["model"], plan["field"]), attempt)
            except Exception:  # removed already: a failed read must not turn this into an error
                answer["note"] = "Removed; could not read the model's fields back."
            return answer

    async def _views_now(self, names: list[str]) -> str:
        found = await self.client.call(VIEW_MODEL, "search_read", domain=[["name", "in", names]], fields=["name"]) or []
        there = {r.get("name") for r in found}
        return " ".join(f"The form addition {n} {'exists' if n in there else 'does not exist'} in Odoo now." for n in names)

    async def _field_now(self, model: str, field: str) -> str:
        self.validator.schema.forget(model)
        fields = await self.validator.fields_of(model, refresh=True)
        return f"The field {field} {'still exists' if field in fields else 'is gone'} on {model} now."
