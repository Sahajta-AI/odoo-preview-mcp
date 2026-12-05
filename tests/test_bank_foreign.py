"""Bank lines in rupees against bills and invoices in another currency, and adding to a partly matched line.

The example: a cloud vendor's bill is $20, booked at ₹1,660.00; the company card paid ₹1,700.50. The difference
(₹40.50) goes to the exchange loss account by default, or to bank charges when the person says so.
"""

from __future__ import annotations

import pytest

from odoo_preview_mcp.errors import PolicyViolation, ValidationFailed
from test_bank_and_locks import BANK, LINE, MOVE, BankOdoo, svc_for

pytestmark = pytest.mark.usefixtures("no_unlink_ever")


@pytest.fixture
def fake() -> BankOdoo:
    fake = BankOdoo()
    fake.records["res.currency"][1] = {"name": "USD"}
    fake.records["res.company"][1].update(expense_currency_exchange_account_id=[80, "Foreign Exchange Loss"],
                                          income_currency_exchange_account_id=[81, "Foreign Exchange Gain"])
    fake.records["account.account"].update({
        80: {"name": "Foreign Exchange Loss", "account_type": "expense", "reconcile": False},
        81: {"name": "Foreign Exchange Gain", "account_type": "income", "reconcile": False},
        25: {"name": "121100 Debtors", "account_type": "asset_receivable", "reconcile": True},
    })
    usd = dict(parent_state="posted", company_id=[1, "Example Co"], currency_id=[1, "USD"], reconciled=False,
               reconciled_lines_ids=[], display_type="payment_term")
    fake.records[MOVE].update({
        560: {"name": "BILL/2026/11/0005", "move_type": "in_invoice", "state": "posted", "partner_id": [398, "Northwind Cloud"],
              "amount_total": 20.0, "amount_residual": 20.0, "payment_state": "not_paid", "currency_id": [1, "USD"],
              "company_id": [1, "Example Co"], "line_ids": [960]},
        470: {"name": "INV/2026/0040", "move_type": "out_invoice", "state": "posted", "partner_id": [399, "Acme Inc"],
              "amount_total": 1000.0, "amount_residual": 1000.0, "payment_state": "not_paid", "currency_id": [1, "USD"],
              "company_id": [1, "Example Co"], "line_ids": [961]},
        369: {"name": "BNK1/2026/0184", "move_type": "entry", "state": "posted", "line_ids": [970, 971]},
    })
    fake.records[LINE].update({
        960: {**usd, "move_id": [560, "BILL/2026/11/0005"], "name": "Northwind Cloud", "account_id": [24, "112110 Creditors"],
              "balance": -1660.0, "amount_currency": -20.0, "amount_residual": -1660.0, "amount_residual_currency": -20.0,
              "partner_id": [398, "Northwind Cloud"]},
        961: {**usd, "move_id": [470, "INV/2026/0040"], "name": "Acme", "account_id": [25, "121100 Debtors"],
              "balance": 85000.0, "amount_currency": 1000.0, "amount_residual": 85000.0, "amount_residual_currency": 1000.0,
              "partner_id": [399, "Acme Inc"]},
        970: {"parent_state": "posted", "company_id": [1, "Example Co"], "currency_id": [20, "INR"], "reconciled": False,
              "reconciled_lines_ids": [], "display_type": "product", "move_id": [369, "BNK1"], "name": "NORTHWIND",
              "account_id": [103, "100201 Bank"], "balance": -1700.5, "statement_line_id": [284, "BNK1"]},
        971: {"parent_state": "posted", "company_id": [1, "Example Co"], "currency_id": [20, "INR"], "reconciled": False,
              "reconciled_lines_ids": [], "display_type": "product", "move_id": [369, "BNK1"], "name": "NORTHWIND",
              "account_id": [104, "100202 Bank Suspense"], "balance": 1700.5, "statement_line_id": [284, "BNK1"]},
    })
    fake.records["res.partner"].update({398: {"name": "Northwind Cloud"}, 399: {"name": "Acme Inc"}})
    fake.records[BANK][284] = {"date": "2026-11-25", "payment_ref": "CARD/NORTHWIND CLOUD", "amount": -1700.5,
                               "partner_id": [398, "Northwind Cloud"], "journal_id": [6, "Bank"], "company_id": [1, "Example Co"],
                               "move_id": [369, "BNK1"], "is_reconciled": False, "payment_ids": [], "line_ids": [970, 971],
                               "currency_id": [20, "INR"], "foreign_currency_id": False, "write_date": "2026-10-15 10:00:00"}
    for row in fake.records[LINE].values():
        row.setdefault("write_date", "2026-10-15 10:00:00")
    return fake


NORTHWIND = [{"move_id": 560}]


async def test_the_preview_shows_the_bill_in_dollars_what_odoo_booked_what_the_bank_paid_and_the_difference(fake):
    shown = await svc_for(fake).preview_bank_match(284, NORTHWIND, None, None)
    assert shown["other_currency"] == {
        "amount_in_its_currency": "20.00 USD", "booked_in_odoo_at": "1,660.00 INR", "bank_pays": "1,700.50 INR",
        "difference": "40.50 INR (more than booked)",
        "difference_goes_to": "Foreign Exchange Loss (exchange loss, the default)",
        "after": "paid in full: nothing left open in USD",
    }
    [item] = shown["items"]
    assert (item["amount_matched"], item["status_after"]) == ("20.00 USD", "paid")
    assert shown["left_unmatched_on_bank_line"].startswith("nothing")


async def test_by_default_the_bill_is_settled_in_full_and_odoo_books_the_exchange_difference(fake):
    svc = svc_for(fake)
    token = (await svc.preview_bank_match(284, NORTHWIND, None, None))["confirm_token"]
    done = await svc.bank_match(284, NORTHWIND, None, None, token)
    [on_bill] = [row for row in fake.bank_lines(284) if row.get("reconciled_lines_ids") == [960]]
    assert (on_bill["balance"], on_bill["amount_currency"]) == (1700.5, 20.0), "all the rupees paid, all 20 dollars"
    assert fake.records[MOVE][560]["payment_state"] == "paid" and fake.records[LINE][960]["amount_residual_currency"] == 0
    assert fake.calls_to("set_account_bank_statement_line") == [] and fake.records[BANK][284]["is_reconciled"]
    assert "differs_from_preview" not in done


async def test_the_difference_can_go_to_bank_charges_instead(fake):
    svc = svc_for(fake)
    shown = await svc.preview_bank_match(284, NORTHWIND, None, None, difference_account_id=61)
    assert shown["other_currency"]["difference_goes_to"] == "211300 Bank Charges (chosen instead of the exchange loss account)"
    await svc.bank_match(284, NORTHWIND, None, None, shown["confirm_token"], difference_account_id=61)
    [on_bill] = [row for row in fake.bank_lines(284) if row.get("reconciled_lines_ids") == [960]]
    assert (on_bill["balance"], on_bill["amount_currency"]) == (1660.0, 20.0), "the bill closes at what Odoo booked"
    [booked] = fake.calls_to("set_account_bank_statement_line")
    assert booked.kwargs["account_id"] == 61 and fake.records[LINE][booked.kwargs["aml_id"]]["balance"] == 40.5
    assert fake.records[MOVE][560]["payment_state"] == "paid" and fake.exchange_entries == [0.0], "no exchange difference"


async def test_part_of_a_foreign_bill_is_matched_in_its_own_currency(fake):
    shown = await svc_for(fake).preview_bank_match(284, [{"move_id": 560, "amount": 10, "bank_amount": 850}], None, None)
    assert shown["other_currency"]["booked_in_odoo_at"] == "830.00 INR" and shown["other_currency"]["difference"].startswith("20.00")
    assert shown["other_currency"]["after"] == "partly paid: 10.00 USD still open"
    assert shown["left_unmatched_on_bank_line"].startswith("850.50 INR")
    await svc_for(fake).bank_match(284, [{"move_id": 560, "amount": 10, "bank_amount": 850}], None, None, shown["confirm_token"])
    assert fake.records[LINE][960]["amount_residual_currency"] == -10.0 and fake.records[MOVE][560]["payment_state"] == "partial"


async def test_money_coming_in_for_a_dollar_invoice_books_a_gain_when_more_arrives(fake):
    fake.records[BANK][284]["amount"] = 86000.0
    fake.records[LINE][970]["balance"], fake.records[LINE][971]["balance"] = 86000.0, -86000.0
    shown = await svc_for(fake).preview_bank_match(284, [{"move_id": 470}], None, None)
    assert shown["other_currency"]["difference_goes_to"] == "Foreign Exchange Gain (exchange gain, the default)"
    assert shown["other_currency"]["difference"] == "1,000.00 INR (more than booked)"


@pytest.mark.parametrize(("items", "extra", "error", "match"), [
    ([{"move_id": 560}, {"move_id": 371}], {}, PolicyViolation, "matched on its own"),
    ([{"move_id": 560, "amount": 25}], {}, ValidationFailed, "more than its open amount"),
    ([{"move_id": 560, "bank_amount": 5000}], {}, ValidationFailed, "more than what is left"),
    ([{"move_id": 560, "bank_amount": 850}], {"difference_account_id": 61}, ValidationFailed, "all that is left"),
    (NORTHWIND, {"difference_account_id": 24}, PolicyViolation, "cannot take the difference"),
    (NORTHWIND, {"difference_account_id": 103}, ValidationFailed, "bank journal's own account"),
])
async def test_foreign_matches_that_do_not_add_up_are_refused(fake, items, extra, error, match):
    with pytest.raises(error, match=match):
        await svc_for(fake).preview_bank_match(284, items, None, None, **extra)
    assert fake.calls_to("set_line_bank_statement_line") == []


async def test_rupee_items_take_no_bank_amount_or_difference_account(fake):
    with pytest.raises(PolicyViolation, match="give amount, not bank_amount"):
        await svc_for(fake).preview_bank_match(158, [{"move_id": 371, "bank_amount": 100}], None, None)
    with pytest.raises(ValidationFailed, match="only used with an item in another currency"):
        await svc_for(fake).preview_bank_match(158, [{"move_id": 371}], None, None, difference_account_id=61)


async def test_one_payment_for_two_bills_can_be_matched_in_two_goes(fake):
    svc = svc_for(fake)
    first = await svc.preview_bank_match(158, [{"move_id": 371}], None, None)
    await svc.bank_match(158, [{"move_id": 371}], None, None, first["confirm_token"])
    second = await svc.preview_bank_match(158, [{"move_id": 367}], None, None)
    assert "944.00 INR of it still open" in second["preview"]
    assert second["items"][0]["amount_matched"] == "944.00 INR" and second["items"][0]["status_after"].startswith("partly paid")
    await svc.bank_match(158, [{"move_id": 367}], None, None, second["confirm_token"])
    assert fake.records[MOVE][371]["payment_state"] == "paid" and fake.records[MOVE][367]["amount_residual"] == 236.0
    assert fake.records[BANK][158]["is_reconciled"]


async def test_what_is_left_of_a_partly_matched_line_can_be_booked_to_an_account(fake):
    svc = svc_for(fake)
    first = await svc.preview_bank_match(158, [{"move_id": 371}], None, None)
    await svc.bank_match(158, [{"move_id": 371}], None, None, first["confirm_token"])
    rest = await svc.preview_bank_match(158, None, 61, None)
    assert rest["booking"]["amount"] == "944.00 INR" and "what is left of bank line" in rest["preview"]


async def test_undoing_a_foreign_match_puts_the_bill_back_open_in_dollars(fake):
    svc = svc_for(fake)
    token = (await svc.preview_bank_match(284, NORTHWIND, None, None))["confirm_token"]
    await svc.bank_match(284, NORTHWIND, None, None, token)
    shown = await svc.preview_bank_unmatch(284)
    [back] = shown["goes_back"]
    assert back["amount_back_to_open"] == "20.00 USD" and back["status_after"] == "not paid"
    assert "exchange difference" in back["exchange_difference"]
    await svc.bank_unmatch(284, shown["confirm_token"])
    assert fake.records[LINE][960]["amount_residual_currency"] == -20.0


async def test_the_rest_of_a_foreign_bill_can_be_added_to_the_line_that_paid_its_first_part(fake):
    """Found on the test copy: the bill then has two lines on the bank line; only the new one is this match's."""
    svc = svc_for(fake)
    part = [{"move_id": 560, "amount": 10, "bank_amount": 850}]
    await svc.bank_match(284, part, None, None, (await svc.preview_bank_match(284, part, None, None))["confirm_token"])
    rest = await svc.preview_bank_match(284, NORTHWIND, None, None)
    assert rest["other_currency"]["bank_pays"] == "850.50 INR" and rest["other_currency"]["amount_in_its_currency"] == "10.00 USD"
    done = await svc.bank_match(284, NORTHWIND, None, None, rest["confirm_token"])
    assert "differs_from_preview" not in done
    on_bill = sorted((row["balance"], row["amount_currency"]) for row in fake.bank_lines(284) if row.get("reconciled_lines_ids") == [960])
    assert on_bill == [(850.0, 10.0), (850.5, 10.0)] and fake.records[MOVE][560]["payment_state"] == "paid"
