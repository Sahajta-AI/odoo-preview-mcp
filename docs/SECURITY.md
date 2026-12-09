# Security model

This server sits between Claude and the company's production Odoo. It is designed so that a confused,
hallucinating or manipulated AI **cannot destroy or corrupt data, cannot see secrets, and cannot change
anything without a preview and an approval** (internal notes aside; see layer 5).

## Layers of protection (outermost first)

1. **Odoo's own permissions.** In company mode each person signs in with *their own* Odoo API key, so every
   call runs as that Odoo user with their access rights and record rules. The server can never do more than
   the person could do in the Odoo UI. Portal/customer accounts are refused.
2. **Hard rules (in code, not configurable).** See "Always blocked" below. No environment variable can loosen them.
3. **Configurable policy, safest by default.** Read-only mode; archive, cancel/reset and outbound e-mail all off;
   optional allow/deny lists of models and methods.
4. **Validation against the live Odoo schema (anti-hallucination).** Every model, field, choice value, record id
   and relational command is checked before anything is sent. Unknown names fail with a suggestion; ids that
   don't exist fail with "look it up first"; empty results are reported as empty, never filled in.
5. **Preview → human approval → signed token.** Each change tool needs a `confirm_token` produced by the matching
   preview. The token is an HMAC over the exact change (who, model, ids, normalised values or button) plus the
   current values the person was shown (including any order lines being edited). It expires after 1 hour
   (`MCP_CONFIRM_TTL_SECONDS`)
   and works **once**: one approval applies one change, so an approved create or e-mail can't be repeated.
   Altering the arguments, or someone editing those records in the meantime, invalidates it. Change tools are annotated `destructiveHint: true`, so MCP
   clients can ask the person before running them.
   Two exceptions. `odoo_add_note` posts an internal note with no preview or token; only the client's own
   question stands before it. `MCP_REQUIRE_PREVIEW=false` drops the token for creates, updates (removing lines too), buttons and dialogs (sending a quotation by e-mail too), file copies and removing followers; keep it `true`.
   The delete tool, messages to followers, adding followers, bank matching, lock dates, bill fixes and custom fields need the token even then.
6. **Limits per approval.** At most 100 records per create or edit (`MCP_MAX_WRITE_RECORDS`, hard cap 100) and
   20 per button, dialog, message, follower change or delete (`MCP_MAX_ACTION_RECORDS`); 100 line creations/edits
   inside one change, 200 records per read (hard cap 1000), 120 reads and 30 writes per person per minute, one Odoo
   request at a time (Odoo Online's fair-use policy), bounded response sizes and nesting depth.
7. **Last-line guard.** The low-level Odoo client refuses to transmit `unlink` (except through its one delete path,
   which re-checks the allowed records itself), `uninstall`, `sudo` or any `_private` method, or any call to a credentials/system model, whatever the layers above decided. Undoing a bank match (`action_undo_reconciliation`, which would also delete payments linked to the bank line) goes out only through its own path, for one bank line with no payment linked. It also never
   keeps cookies, so one person's Odoo session can never be attached to another person's request.
8. **Audit.** Odoo's chatter/tracking records every change under the person's name. This server writes a JSON
   line for every tool call (user, tool, model, ids, field names, outcome; no values or keys). When a call fails,
   the line keeps the gist of the error message (up to 200 characters) with quoted text replaced by '…', so
   names and values quoted by Odoo do not reach the log.

## Always blocked

**Deleting**, except a few narrow paths, each checked with Odoo again right before it runs. The delete tools (`odoo_preview_delete` → `odoo_delete`) delete only: draft invoices or bills that
never had a number, cancelled quotations, and leads already archived; this is checked with Odoo at the preview and
again at the commit. The other paths: removing lines from quotations, RFQs and draft invoices or bills (below), and
removing a custom field and its form addition made by the connector (below). Undoing a bank match is refused when
any payment is linked to the line, because Odoo would delete it. Nothing else can be deleted. As a button,
`unlink` and any method containing `unlink`, `delete`, `purge`, `uninstall`/`install`, `merge`, `drop`, `remove`,
`import`/`load` is refused. Lines can be removed (`2`) only from quotations, RFQs and draft invoices or bills, with
the parent's state checked at the preview and the commit. Other relational commands that delete indirectly are
refused:

| Field type | Allowed | Refused |
|---|---|---|
| one2many (e.g. order lines) | add a line `[0,0,{…}]`, edit a line of *this* record `[1,id,{…}]` | `2` delete, `3` detach, `4` steal from another record, `5` clear, `6` replace, plain id lists |
| many2many (e.g. tags) | add/remove links `3`,`4`,`5`,`6`, plain id list, create `[0,0,{…}]` | `2` (deletes the linked record), `1` (edits the linked record itself, e.g. a tax shared by every invoice) |

**Secrets and system configuration** (never readable or writable): API keys and their wizards, password/2FA
wizards, devices and login logs, `ir.config_parameter`, mail servers, IAP accounts, payment providers and tokens,
server actions on their own, scheduled actions (`ir.cron`), access rules, record rules, module
install/upgrade/uninstall, import, partner/data merge, logging, sessions and bus.

**E-invoicing certificates and their private keys** (`certificate.*`) are blocked entirely.

**Setup Claude may change, with limits** (each through preview + approval; the preview warns that the change is
standing):
* App settings (`res.config.settings`): a new settings record plus its Save button. Never `module_*` fields
  (installing an app can raise the Odoo bill), company identity (name, GSTIN/VAT, PAN, address, bank, logo,
  e-mail, phone) or security/sign-in settings. `group_*` fields switch a feature for all users and are flagged.
* E-mail templates (`mail.template`): update `subject`, `body_html`, `email_to`, `email_cc`, `partner_to`,
  `use_default_to`, `reply_to`; create new ones with those fields plus `name` and a business `model_id`. No sender,
  attachments or report templates; aliases stay read-only.
* Followers: added or removed with `odoo_preview_followers` → `odoo_change_followers`. Adding needs the e-mail
  switch (followers receive e-mails); the preview names each person.
* Quotations: sent by e-mail in one approval through Odoo's own composer (e-mail switch); the approval covers the
  whole e-mail shown in the preview. The composer stays closed otherwise.
* Automation rules (`base.automation`) without code: triggers that run no code (no on-change, webhook or on-delete
  triggers); actions limited to updating a field with a fixed value (same field rules as a normal write), adding
  followers, creating an activity, and posting a message or e-mail from a template (e-mail and followers need the
  outbound switch). Filters must be literal domains. Python code, webhooks, SMS/WhatsApp and record creation are
  refused; a rule that already contains code can't be edited through Claude. Scheduled actions stay closed.
* Analytic distribution (`analytic_distribution` JSON on lines): existing analytic accounts, percentages above 0
  and up to 100.
* Accounting setup: accounts, taxes (with their lines), fiscal positions and journals can be created. Existing
  ones allow only edits that change no past entry: accounts (name, tags; archive only without journal items), taxes
  (on/off, name, description, invoice label), fiscal positions (name, auto-apply rules, tax and account mappings;
  mapping lines cannot be removed), journals (name, colour, order, dashboard). Codes, types, rates, accounts,
  repartition lines, currencies and bank fields stay closed. Previews say these edits affect only new documents.
* Bank matching rules (`account.reconcile.model`, with their lines): created, edited and archived (archiving needs
  the archive switch). They only decide how future bank lines are matched, never past entries. Previews warn, and
  flag a rule set to Automated, which books matching bank lines with nobody reviewing. Their buttons stay closed.
* Files (`ir.attachment`): never renamed, rewritten or deleted through Claude, and Claude never sends file content.
  They can be: read (`odoo_read_file`: a PDF's text or an image, up to 15 MB, labelled as untrusted data); moved
  (only `res_model`/`res_id` change; from a draft entry, a CRM lead or no record, never a posted entry, another kind
  of record, or a file Odoo keeps in a field) onto a bill, invoice, journal entry, CRM lead, quotation or contact;
  or copied by Odoo itself (the content never passes through Claude) onto a lead, bill, invoice, quotation or
  contact. Previews list each file's from and to.
* Custom fields (`MCP_ALLOW_CUSTOM_FIELDS`, off by default): Claude can add a field to a model whose records it may
  change, named `x_mcp_…` (text, yes/no, number, date, dropdown, or a link to a readable model), and place it on
  that model's form after any field already there (Studio's too), optionally shown only when a rule on a field of
  the form holds. Several fields can be placed together, each right after the one before. Each form addition is
  generated by the connector (one `<field>` after one existing field, named `mcp_connector.<model>.<field>`) and is
  applied after every other change to the form, Studio's included, so it can use their fields. Claude
  never sends screen code, and field and view records stay closed to every other tool. Removal deletes only form
  additions named `mcp_connector.…` and manual fields named `x_mcp_…`; `OdooClient` reads both names in Odoo again
  before it deletes. The preview of a removal says how many records lose a value. Odoo itself also requires the
  user to be an Odoo administrator for these changes.
* Uploads (company connector, `read_write` only): `odoo_upload_link` gives the person a page at
  `/upload/<link>` where they choose files or a folder from their own computer. The link is encrypted with a key
  from `MCP_SECRET`, names the person's connection, and works for 1 hour; nothing is stored for it. Each file
  (at most 4 MB, PDFs, images, Office and a few other types, up to 100 per link) is created in Odoo on no record
  with the person's own Odoo key, tagged with the link's id; the same file twice is kept once. A link stops
  working when the connection ends. The page runs only its own script (a per-page nonce), cannot be framed and
  sends files only to this server. Attaching the files to records is a normal move, with a preview and approval.
* Bank lines (`account.bank.statement.line`), through their own tools only, each with one preview and one approval
  (the methods are never pressed as plain buttons): match a line with open invoices, bills or journal items (all of
  each or part of it; posted items settling the line, never a line in a locked period; a clear warning when an item
  is for another partner), or book it to an account (not a customer or vendor account). A line already matched in
  part takes more, from what is still open on it. A bill or invoice in another currency than the bank's is matched
  on its own: its amount in its currency, what Odoo booked it at, what the bank pays and the difference are shown,
  and the difference goes to the company's exchange gain or loss account (written by Odoo) or to an expense or
  income account the person chooses (never a customer, vendor, bank or off-balance account). Bank lines that are
  themselves in a foreign currency stay closed. Undo a match (cancel switch), refused before the approval and again right before it when any
  payment is linked to the line, because Odoo would delete it. Previews are worked out by the connector from Odoo's
  data; nothing is changed to make them.
* Tax return lock date: only moved forward, up to today, through `odoo_preview_lock_date` (it shows all five lock
  dates and how many entries with taxes it freezes). Odoo's lock date dialog is opened with only that date and is
  checked to change nothing else before it is confirmed. The other lock dates, and moving any lock date back, stay
  closed.
* Correcting a posted vendor bill (cancel switch): reset to draft, add or edit lines, post again and optionally
  match its bank line again, as one planned set of steps under one approval. Refused in a locked period (make a
  credit note) and, for a bill already paid or sent, unless the person was told. Each step is sent once, in order;
  the first failure stops the plan and the answer says where the bill and the bank line are.

**Readable but never writable**: other accounting configuration (report definitions, payment methods, decimal
precision), existing accounting setup (see above), bank details anywhere (any field pointing at a bank account),
bank-sync connections, Odoo's
own AI agents and prompts, e-mail digests and gateway settings, chat guests, public dashboard share links,
countries, all technical `ir.*` models (views, menus, sequences, attachments…), users and
groups (prevents privilege escalation and paid-seat creation), companies, currencies and rates, languages,
mail queue, followers, aliases, mass mailing, SMS, WhatsApp, postal mail, website code and pages,
accounting lock dates (except moving the tax lock date forward, above).

**Fields**: anything named like a password, secret, token, API key, private key, TOTP/OTP, credential, passkey,
signup, PIN, passphrase or hash is stripped from every answer and cannot be searched, sorted, grouped or
written. Fields that point to a blocked model can't be read, searched or grouped on either. `state`, `move_type`,
`payment_state` and `invoice_status` can't be written directly (use the real buttons). One exception: an invoice's
`move_type` (customer invoice, vendor bill, credit note) can be set when the invoice is created, which always
creates it in draft; it can't be changed afterwards. Read-only fields,
binary/file fields, and audit fields (`create_uid`, `write_date`, …) can't be written. `active` (archiving) only
with `MCP_ALLOW_ARCHIVE=true`.

**Methods (buttons)**: only methods that appear as a button on the model's own Odoo screens can be pressed (or
ones an admin lists in `MCP_EXTRA_ALLOWED_METHODS`). Never: payment-provider operations (capture, void, payouts,
transactions), anything touching passwords, keys, modules, impersonation or `sudo`. Off unless enabled:
archive; cancel/close/reset/draft/unlock/refuse/reject/lost; send/mail/SMS/WhatsApp/invite/share/notify.

**Context**: only `active_id(s)` (at most the per-change cap), `active_model` (must be a model the AI may change,
since wizards act on it), `lang`, `tz`, `allowed_company_ids` and `default_<field>` (validated like a field
value). `active_domain` is refused because it would let a wizard act on every matching record. Keys that hide changes from the audit trail
(`tracking_disable`, `mail_notrack`, …) or skip checks (`check_move_validity`, `force_*`, `skip_*`, `bypass_*`)
are refused.

**Sharing with outsiders** (writable only with `MCP_ALLOW_OUTBOUND_MESSAGES=true`): Sign requests (creating one
e-mails the signers), survey invitations, project collaborators (portal sharing), portal share links and
appointment invites. With outbound messages off, calendar and appointment changes are sent with Odoo's
`no_mail_to_attendees` flag, so attendees are not e-mailed invitations.

**Messages**: internal notes are posted as escaped plain text with the internal-note subtype (no e-mail to
anyone). Messages to followers (which e-mail customers) need `MCP_ALLOW_OUTBOUND_MESSAGES=true` and always need
a confirmed preview listing the recipients.

## Threats considered

| Threat | Mitigation |
|---|---|
| AI hallucinates a field, value or record | Schema/id validation; `not_found_ids`; preview shows names behind ids; Odoo-computed totals instead of AI arithmetic |
| AI changes the wrong thing | Preview + approval + token bound to exact arguments and shown values; per-change record cap |
| Prompt injection inside Odoo data or a file (e.g. a lead description saying "archive all leads") | Results and file text are labelled as untrusted data; deleting limited to a few narrow cases; changes need approval of a visible preview (internal notes aside); caps |
| Leaked connector URL | Useless without OAuth sign-in with a valid Odoo login + API key; tokens are short-lived (1 h) |
| Stolen Claude session | Revoke the person's Odoo API key (immediate), or `python -m odoo_preview_mcp.oauth.admin revoke --login …` |
| Malicious OAuth client / phishing | Redirect URIs restricted to Claude's callbacks and loopback; client metadata only fetched from claude.ai/claude.com; PKCE S256; single-use 5-minute codes; refresh-token rotation with replay detection (a reuse within 120 s, e.g. a client retry, gets a fresh pair; later reuse revokes the sign-in); sign-in page cannot be framed |
| Server compromise | Odoo keys encrypted at rest (Fernet, key derived from `MCP_SECRET`); only hashes of tokens stored; container runs as non-root with a read-only filesystem |
| Brute force on sign-in | Per-request and per-IP failure limits; Odoo keys are 160-bit random |
| Runaway agent loops | Per-person rate limits and size caps |

## Residual risks: read these

* **Claude sees what the person can see.** Anything the employee can read in Odoo (e.g. salaries, if they are
  an HR officer) can be read through Claude and is sent to Anthropic as conversation content. That includes the
  extracted text of uploaded documents (`ir.attachment`, field `index_content`) and bank account numbers. Use
  non-admin accounts, and block sensitive models with `MCP_BLOCKED_MODELS` (e.g.
  `hr.payslip*,hr.contract*,ir.attachment,res.partner.bank`) if needed.
* **Secret detection is by field name.** Odoo's own field-level groups already hide restricted fields, and all
  credential-holding models are blocked; but a custom field holding a secret under an unusual name (e.g. a
  Studio field `x_studio_supplier_portal_login`) would be readable by people who can see it in Odoo. Name such
  fields with `password`/`secret`/`token`, or block the model.
* **Without Redis, run one instance.** Single-use markers are kept in a local file and rate limits in memory, so
  the server runs a single worker. With `MCP_REDIS_URL` set they are shared by every instance.
* **"Always allow" removes the human step.** If a person sets the change tools to *Always allow* in Claude, the
  preview is still enforced but nobody reviews it. Organisation owners should set the change tools to
  **Needs approval** for everyone (Claude: *Organization settings → Connectors → Odoo → tool permissions*),
  and avoid enabling write tools in unattended/agentic modes.
* **Odoo automations still run.** Buttons and edits trigger whatever your Odoo is configured to do (automation
  rules, confirmation e-mails, stock moves). Review your Odoo automations before enabling `read_write`.
* **Allowed actions can still be wrong actions.** Confirming the wrong quotation is possible if the person
  approves it. That's why previews show record names and current values, and why cancel/reset stays off by default.
* **Admins connecting.** An Odoo administrator connecting gives Claude an administrator's *data* access (still
  only the narrow deletes above, and no system models or secrets). Prefer ordinary employee accounts.
