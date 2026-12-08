# Changelog

All notable changes to this project are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [0.1.2] - 2026-12-08

### Fixed

- Placing a custom field after a field added in Odoo Studio failed with "cannot be located in parent view", after a
  preview that said it was fine. Form additions had priority 99 and Studio's changes have 160, so Odoo applied the
  addition first. Additions now come after every other change to the form, so any field on the form can be used
  as the place or in the "show only when" rule, Studio's and fields placed through Claude included.

### Added

- Several custom fields can be placed together in one approval, each right after the one before.

## [0.1.1] - 2026-12-05

### Fixed

- The README, `SECURITY.md`, `docs/SECURITY.md`, this changelog and the sign-in page now say only what the code
  does. Internal notes have no preview or token. `MCP_REQUIRE_PREVIEW=false` drops the token for ordinary writes, buttons and dialogs.
  Deleting is limited to three kinds of records, lines on draft documents and custom fields the connector added;
  undoing a bank match is refused when a payment is linked. Error text in the audit log can quote what was asked.
- The Odoo version claim is now: tested on Odoo 19; earlier versions ran on Odoo 18 and 20 but have not been
  re-tested.

### Added

- Setup for Codex next to Claude Desktop and Claude Code in the README.
- `AGENTS.md`: how to set up, run the tests, and the safety rules a change must keep.
- `server.json` and publishing to the official MCP Registry as `io.github.Sahajta-AI/odoo-preview-mcp`.
- Dependabot for Python packages and GitHub Actions, and CodeQL code scanning.

## [0.1.0] - 2026-12-05

The first public release. The server was first built for one company's own Odoo and used there every day
before it was made general for any company.

### Safety model

- Claude acts as the signed-in person, with that person's own Odoo API key, access rights and record rules.
- Read-only by default. Change tools appear only with `MCP_ACCESS_MODE=read_write`.
- Changes have a preview and an approval by default. The approval is a signed token for that exact change. It
  works once, expires, and stops working if the records changed after the preview. Internal notes have no preview
  or token, and `MCP_REQUIRE_PREVIEW=false` drops the token for ordinary writes, buttons and dialogs.
- Every model, field, choice value and record id is checked against the live Odoo database before anything is
  sent, with "did you mean…?" hints.
- Deleting is limited to never-numbered draft invoices and bills, cancelled quotations and archived leads
  (checked with Odoo twice), lines on draft documents, and custom fields the connector added.
- Status fields cannot be written directly. Only real Odoo buttons can be pressed. Cancel, reset, archive and
  e-mail buttons are off by default.
- Passwords, API keys, tokens and system settings are never readable. Protected areas (security settings,
  credentials, module installation) are blocked in code, and technical `ir.*` models are read-only.
- Limits per approval, rate limits per person, and one Odoo request at a time for Odoo Online's fair-use policy.

### Features

- Search, read, count, look up by name and totals computed by Odoo, on every installed app.
- Odoo's official accounting reports: P&L, balance sheet, trial balance, ledgers, ageing and the tax report.
- Create and update records (with order lines), press workflow buttons, fill in Odoo dialogs, log notes, change
  followers, and send chatter messages and quotation e-mails (when switched on).
- Bank matching like Odoo's bank screen: in the company currency or another currency, all or part of an item,
  adding to a partly matched line, and undoing a match.
- Move the tax return lock date forward, and correct a posted vendor bill step by step.
- Read files that are already in Odoo (PDF text included), and move files onto the right record.
- Upload links: a private one-hour page where a person uploads files from their computer into Odoo.
- Custom fields: add a field (named `x_mcp_…`), place it on a form with a "show only when" rule, and remove both.
- `odoo_help`: per area of Odoo, what Claude can and cannot do, and the steps a person can take themselves.
- Compact answers (tables, record links) to keep Claude's context small.

### Running it

- Local mode for one person over stdio: `uvx odoo-preview-mcp`.
- Company mode over HTTP with OAuth sign-in per person, on Docker or on Vercel with Redis.
- `odoo-preview-mcp check` tests the connection; `odoo-preview-mcp usage` shows a usage report for the last 1 to 30 days.
- Odoo 19+ through JSON-2, older Odoo through the legacy JSON-RPC API, detected on its own. Tested on Odoo 19.
- About 2,300 offline tests, plus live tests against a throwaway Odoo.

[0.1.2]: https://github.com/Sahajta-AI/odoo-preview-mcp/releases/tag/v0.1.2
[0.1.1]: https://github.com/Sahajta-AI/odoo-preview-mcp/releases/tag/v0.1.1
[0.1.0]: https://github.com/Sahajta-AI/odoo-preview-mcp/releases/tag/v0.1.0
