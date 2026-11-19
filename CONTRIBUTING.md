# Contributing

Thanks for helping improve docs-agent-score. Bug reports, new checks and fixes for false positives are all welcome.

## Getting set up

You need Python 3.10 or later.

```bash
pip install -r requirements.txt
cp .env.example .env   # only needed to run real scans
```

Running a real scan needs a [Browserless](https://browserless.io) token in `BROWSERLESS_TOKEN`. The tests don't.

## Running the tests

```bash
python -m unittest discover tests
```

The tests use fixtures and mocks, so they need no token or network access. CI runs them on every pull request.

## Making a change

- **False positives:** include the page or HTML that was misjudged, and add a test in `tests/test_docs_agent_score.py` that fails before your fix.
- **New checks:** explain what agents get wrong without it, add the check to the tables in `README.md` and `METHODOLOGY.md`, and add a fix entry in `gen_fix_prompt.py` so the fix prompt covers it.
- Keep each pull request to one change, and use [Conventional Commits](https://www.conventionalcommits.org/) for commit messages and PR titles (`fix: …`, `feat: …`, `docs: …`).
- Never commit `.env`, a token, or files from `results/`.

## Reporting security issues

See [SECURITY.md](SECURITY.md). Please don't open a public issue for them.
