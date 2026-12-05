# Security policy

## Report a security problem privately

Please do not report a security problem in a public issue, pull request or discussion.

Send an e-mail to **pranamya@sahajta.com** with:

- what the problem is and what an attacker could do with it,
- the steps to repeat it (a small example helps),
- the version or commit you tested.

We will reply within 5 working days. We will tell you what we found, and when we expect a fix. When the fix is
released, we will credit you in the changelog, unless you prefer not to be named.

Please give us a reasonable time to release a fix before you tell other people about the problem.

## What counts

Anything that lets Claude or another person get past a safety guarantee in the README. For example:

- a change applied without a matching preview and approval, other than the exceptions the README lists
  (internal notes, and `MCP_REQUIRE_PREVIEW=false`),
- a record deleted outside the allowed delete paths,
- reading passwords, API keys, tokens or other secrets,
- one person's Odoo access used for another person's request,
- a way around the sign-in, the approval token or the rate limits.

## Supported versions

Only the latest release receives security fixes.

## How the server protects data

The full security model and the threat model are in [docs/SECURITY.md](docs/SECURITY.md).
