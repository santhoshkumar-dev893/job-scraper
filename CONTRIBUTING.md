# Contributing

## Workflow

1. **Branch from `main`.** Never commit to `main` directly. Name branches by purpose, e.g. `fix/llm-timeout` or `feat/tech-role-filter`.
2. **Keep PRs small.** One change per PR is easier to review and to revert.
3. **Test locally** before pushing:
   ```bash
   pip install -r requirements.txt ruff
   ruff check --select E9,F ingest tests
   python -m pytest
   python -m ingest run --dry-run --limit 5
   ```
4. **Open a PR** and fill in the template, especially "Before merging".
5. **CI must be green.** The `CI` workflow runs lint and unit tests on every PR.
6. **Review**, using the steps below.
7. **Squash and merge**, then delete the branch. Do any "Before merging" steps (such as SQL migrations) before or right after merging, as the PR says.

## Reviewing a PR

- Read the description first. If it doesn't say what changed, why, and how it was tested, ask for that.
- Read **Files changed**, ticking each file as **Viewed**. Look for:
  - Logic errors and unhandled failures (errors that are caught and ignored).
  - Secrets or personal data in code, logs or tests.
  - Changes the description doesn't mention.
  - Database changes that aren't in a migration file, or that delete data.
  - Missing tests for new behaviour.
- Check out the branch and run it: `git fetch origin && git checkout <branch>`.
- Leave comments on lines. Use **Request changes** when something must be fixed, and **Approve** when it's ready.
- Don't merge with red CI. If a failure seems unrelated, find out why before merging.

## Releases and rollbacks

`main` is what runs in production (the scheduled workflows run from it). To undo a bad merge, use **Revert** on the merged PR, which opens a new PR that undoes it.
