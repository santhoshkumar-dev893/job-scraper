## What and why

<!-- What does this change, and why is it needed? Link the issue if there is one. -->

## How it was tested

<!-- Commands you ran and what you saw, e.g. `pytest`, `python -m ingest run --dry-run`. Say what was NOT tested. -->

## Before merging

<!-- Anything the merger must do first: SQL migrations, new secrets or variables, config changes. Write "Nothing" if none. -->

## Checklist

- [ ] CI is green
- [ ] Tests added or updated for the change
- [ ] No secrets, keys or personal data in the diff
- [ ] Docs updated (README.md, docs/INGEST.md) if behaviour changed
- [ ] Database changes are in a new `supabase_setup/*.sql` file and safe to run twice
