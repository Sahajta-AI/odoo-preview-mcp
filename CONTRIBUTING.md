# Contributing

Thank you for helping. This project connects an AI to a company's real accounting and sales data, so safety
comes first in every change.

## Before you start

- For a bug, open an issue with the steps to repeat it.
- For a new feature or a large change, open an issue first. Explain the problem it solves. We agree on the
  approach before you write the code.
- For a security problem, do not open an issue. Follow [SECURITY.md](SECURITY.md).

## Set up

```bash
git clone https://github.com/Sahajta-AI/odoo-preview-mcp && cd odoo-preview-mcp
uv venv && uv pip install -e ".[dev]"
.venv/bin/pytest
```

The offline tests need no Odoo. The live tests (`pytest -m integration`) need a throwaway Odoo with demo data.
See the top of `tests/test_live_odoo.py`. Never run them against a production database.

## Rules for a change

1. **Keep the safety guarantees.** Every path that changes Odoo data must keep its preview and signed
   approval token. Do not add a generic delete, a new delete path, a way to write status fields directly, or a way to read secrets. A change that weakens a guarantee
   in the README will not be merged.
2. **Add tests.** New behaviour needs a test. A bug fix needs a test that fails before the fix.
3. **Run the full test suite** before you open a pull request: `.venv/bin/pytest`. It must pass.
4. **Use made-up data.** Do not put real customer names, amounts, record ids, e-mail addresses, API keys or
   company names in code, tests, docs or issues. Use `example.com` addresses and invented names.
5. **Write plain messages.** Text that people see (refusals, previews, the guide) must be short and clear for a
   non-technical person. Say what happened and what they can do next.
6. **Keep the change small.** One problem per pull request. Do not add options or layers that nobody asked for.

## Pull requests

- Describe the problem, the change, and how you tested it.
- Update `CHANGELOG.md` under an "Unreleased" heading.
- The CI workflow runs the tests on every push and pull request. It must be green before a merge.

## Licence

By contributing, you agree that your contribution is licensed under the
[Apache License 2.0](LICENSE), the licence of this project.
