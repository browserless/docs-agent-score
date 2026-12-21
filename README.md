# docs-agent-score

[![Tests](https://github.com/browserless/docs-agent-score/actions/workflows/tests.yml/badge.svg)](https://github.com/browserless/docs-agent-score/actions/workflows/tests.yml) [![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Score how readable your documentation is for AI agents and browser agents, then generate a fix prompt you can drop straight into your docs repo.

Part of **[Browserless](https://www.browserless.io/?utm_source=github&utm_medium=referral&utm_campaign=docs-agent-score&utm_content=top-banner)**: real browsers for AI agents and automation, in our cloud or yours.

**[Get a free API key](https://www.browserless.io/signup/email?plan=free&utm_source=github&utm_medium=referral&utm_campaign=docs-agent-score&utm_content=cta-api-key)** · **[Methodology](METHODOLOGY.md)** · **[Report an issue](https://github.com/browserless/docs-agent-score/issues)**

Two types of agents read your docs differently: plain-fetch agents (MCP tools, RAG pipelines, most LLMs) receive raw HTML; browser-based agents (Claude Computer Use, Devin, OpenAI Operator) run real Chromium and see the fully-rendered DOM. This tool measures 29 signals across both, so you know what each type of agent actually sees, and outputs a prioritized fix list.

## Prerequisites

- Python 3.10+
- A [Browserless API token](https://www.browserless.io/signup/email?plan=free&utm_source=github&utm_medium=referral&utm_campaign=docs-agent-score&utm_content=prerequisites) for browser rendering (one session per page). There's a free tier.
- Your docs site should have an `llms.txt` at its root. The tool falls back to `sitemap.xml` if it's missing, but see [Don't have llms.txt yet?](#dont-have-llmstxt-yet) below

## Quick start

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Set your Browserless token
export BROWSERLESS_TOKEN=your_token_here

# 3a. Score a single page (fast: results appear immediately)
python docs_agent_score.py --url https://docs.yoursite.com/some-page

# 3b. Or score the full site
python docs_agent_score.py --base-url https://docs.yoursite.com

# 4. Generate a fix prompt (full site only): writes results/fix_prompt.md
python gen_fix_prompt.py

# 5. Apply fixes: open your docs repo in Claude Code and run:
claude < /path/to/docs-agent-score/results/fix_prompt.md
```

That's it. The fix prompt lists every failing check with the specific URLs affected and exact instructions for how to fix each one.

## How it works

1. **Discovers pages** from your `llms.txt`, scoring only the pages agents are intended to see, not every URL on the site. If your root `llms.txt` is an index that links to per-section `llms.txt` files on the same site, those are followed one level deep and their pages are included
2. **Scores each page** with one Browserless call per page, fetching both the raw server HTML and the fully-rendered DOM in the same session, so empty-shell detection is a direct measurement rather than a guess
3. **Generates `fix_prompt.md`**: a self-contained prompt you paste into Claude Code (or any LLM) inside your docs repo to fix all issues in one shot

## Checks

Pages are scored 0–100 across 29 checks. **Foundational checks** act as a score cap: failing one caps that page at 40/100. Checks marked **NA** don't apply (e.g. image-alt on a page with no images) and don't affect the score.

<details>
<summary>All 29 checks</summary>

Site-level checks (computed once, applied to every page's score):

| # | Check | Foundational |
|---|---|---|
| 1 | `llms.txt` exists and is under 50k chars | ✓ |
| 2 | `llms.txt` follows the spec format (H1, blockquote, markdown links) | |
| 3 | All links in `llms.txt` resolve (return 200) | |
| 4 | `llms.txt` links point to `.md` URLs rather than HTML | |
| 5 | `llms.txt` cache headers allow timely updates | |
| 6 | `llms.txt` (including linked section `llms.txt` files) covers ≥ 95% of pages in `sitemap.xml` | |
| 7 | `llms-full.txt` exists | |
| 8 | Docs accessible without authentication | |
| 9 | Non-existent pages return proper 4xx (no soft 404s) | |

Per-page checks (one Browserless call per page):

| # | Check | Foundational |
|---|---|---|
| 10 | Page is indexable (not blocked by `robots.txt` or `noindex`) | ✓ |
| 11 | Page is not a CSR empty shell | ✓ |
| 12 | `.md` variant available at `<url>.md` | |
| 13 | Page under 100k chars (Claude Code) / 5k chars (MCP fetch) | |
| 14 | Single H1, no skipped heading levels | |
| 15 | Meta description present and 50–160 chars | |
| 16 | JSON-LD structured data present | |
| 17 | Canonical tag present and matches page URL | |
| 18 | Code blocks have language tags | |
| 19 | Content depth ≥ 100 words | |
| 20 | Main content landmark (`<main>`/`<article>`) present | |
| 21 | All images have an `alt` attribute (`alt=""` counts as decorative, not missing) | |
| 22 | All tables have `<th>` header rows | |
| 23 | Page body references `llms.txt` (agents landing here can discover the index) | |
| 24 | No meta refresh or cross-host redirects | |
| 25 | Tabbed UI components don't serialize to > 100k chars | |
| 26 | Markdown has no unclosed code fences | |
| 27 | Markdown version references `llms.txt` near the top | |
| 28 | No links or buttons with missing accessible names in the AXTree | |

Post-scan:

| # | Check | Foundational |
|---|---|---|
| 29 | No broken internal links | |

</details>

## Subsequent runs (regression tracking)

Each run automatically writes to `results/YYYY-MM-DD.json` and updates `results/latest.json`. Re-running the same command diffs against the previous run automatically:

```bash
python docs_agent_score.py --base-url https://docs.yoursite.com
```

Output:
```
Overall score: 88 -> 90 (+2)
 - REGRESSION: https://docs.yoursite.com/api/auth dropped 93 -> 79
 - NEW PAGE: https://docs.yoursite.com/guides/new-feature scored 86
```

## Concurrency

The default is 5 concurrent Browserless sessions. Adjust `CONCURRENT_WORKERS` at the top of `docs_agent_score.py` to match your plan's concurrency limit.

A page fetch that times out, can't connect, or gets an HTTP 429 or 5xx response is retried once, honouring `Retry-After` (capped at 60 seconds). Other errors, such as a 400, are not retried.

## Coverage exclusions

By default, `llms-txt-coverage` counts every doc page in your sitemap. If you deliberately leave some paths out of `llms.txt`, such as generated reference stubs, set `LLMS_COVERAGE_EXCLUDE` to a comma-separated list of path prefixes and those pages are skipped:

```bash
export LLMS_COVERAGE_EXCLUDE="/reference/types/,/api/enums/"
```

## Running on a schedule

### Option 1: GitHub Actions

This workflow runs the scan weekly, commits `results/latest.json` and `results/fix_prompt.md` back to the repo, and posts the output to the job summary page.

**Setup:**
1. Fork or copy this repo
2. Add `BROWSERLESS_TOKEN` as a repository secret (Settings → Secrets and variables → Actions)
3. Save the workflow below as `.github/workflows/docs-agent-score.yml` and change `DOCS_BASE_URL` to your docs URL
4. Push. It runs every Monday at 14:00 UTC, or trigger it manually from the Actions tab

<details>
<summary>Workflow file</summary>

```yaml
name: Docs Agent Readability Score

on:
  schedule:
    - cron: "0 14 * * 1"  # Mondays at 14:00 UTC
  workflow_dispatch: {}

env:
  DOCS_BASE_URL: https://docs.example.com  # change this

jobs:
  score-docs:
    runs-on: ubuntu-latest
    permissions:
      contents: write
    steps:
      - uses: actions/checkout@v5
      - uses: actions/setup-python@v6
        with:
          python-version: "3.13"
      - run: pip install -r requirements.txt
      - name: Score docs
        env:
          BROWSERLESS_TOKEN: ${{ secrets.BROWSERLESS_TOKEN }}
        run: |
          mkdir -p results
          python docs_agent_score.py --base-url "$DOCS_BASE_URL" \
            --out "results/$(date +%F).json" --prev results/latest.json \
            2>&1 | tee results/summary.txt
      - run: python gen_fix_prompt.py
      - name: Commit results
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "github-actions[bot]@users.noreply.github.com"
          # results/ is gitignored for local runs, so add the files explicitly
          git add -f results/latest.json results/fix_prompt.md
          git diff --quiet --cached || git commit -m "chore: docs agent-readability score $(date +%F)"
          git push
      - run: cat results/summary.txt >> "$GITHUB_STEP_SUMMARY"
```

</details>

### Option 2: Claude Code scheduled routine

If you use [Claude Code](https://claude.ai/code), you can schedule the scan as a recurring prompt that runs in your session:

```
# In Claude Code, ask:
"Every Monday morning, run the docs agent score scan for https://docs.yoursite.com
and summarize the overall score and top issues"
```

Claude will set up a recurring task that runs the scan, generates the fix prompt, and gives you a summary, with no CI setup required. How long a scheduled task keeps running depends on how it was created, so check the Claude Code docs for scheduling.

## Results format

Each run writes `results/YYYY-MM-DD.json` (dated snapshot) and `results/latest.json` (always the most recent).

<details>
<summary>Example <code>results/latest.json</code></summary>

```json
{
  "generated_at": "2026-06-30T14:00:00Z",
  "base_url": "https://docs.yoursite.com",
  "overall_score": 90,
  "pages": {
    "https://docs.yoursite.com/intro": {
      "score": 93,
      "checks": [
        { "id": "llms-txt-size", "status": "WARN", "detail": "71318 chars (>50k)" },
        { "id": "noindex", "status": "PASS", "detail": "indexable" },
        { "id": "empty-shell", "status": "PASS", "detail": "raw/rendered ratio 1.61" }
      ]
    }
  }
}
```

</details>

## Don't have llms.txt yet?

`llms.txt` is a file at your docs root that tells AI agents which pages exist and what they cover. If you don't have one, the tool will automatically fall back to your `sitemap.xml` to discover pages, but `llms.txt` will still show as a **FAIL** in your score, and the fix prompt will tell you to create it.

<details>
<summary>Format</summary>

```
# Your Product Docs

> One-line description of what your docs cover.

## Getting Started

- [Quick Start](https://docs.yoursite.com/quickstart): Get up and running in 5 minutes.
- [Installation](https://docs.yoursite.com/install): Install the SDK or CLI.

## API Reference

- [Authentication](https://docs.yoursite.com/api/auth): API keys, tokens, and OAuth.
- [Endpoints](https://docs.yoursite.com/api/endpoints): Full endpoint reference.
```

</details>

The tool reads the `[Title](URL)` links. Sections and descriptions are optional but help agents understand context.

<details>
<summary>Generate one from your sitemap</summary>

If you have a `sitemap.xml`, this script generates a starter `llms.txt`:

```python
import requests
import xml.etree.ElementTree as ET

BASE_URL = "https://docs.yoursite.com"

resp = requests.get(f"{BASE_URL}/sitemap.xml")
root = ET.fromstring(resp.text)
ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}

with open("llms.txt", "w") as f:
    f.write(f"# Docs\n\n> Documentation for Your Product\n\n")
    for loc in root.findall("sm:url/sm:loc", ns):
        url = loc.text
        slug = url.replace(BASE_URL, "").strip("/")
        title = slug.replace("-", " ").replace("/", " — ").title() or "Home"
        f.write(f"- [{title}]({url})\n")

print("Written to llms.txt — review and add descriptions before publishing")
```

Then place the file at your docs root (e.g. `static/llms.txt` in Docusaurus, `public/llms.txt` in most other frameworks).

</details>

<details>
<summary>Where to put it on each docs platform</summary>

| Platform | How to add |
|---|---|
| **Docusaurus** | Place in `static/llms.txt`; it's served at `/llms.txt` automatically |
| **Mintlify** | Built-in support; enable it in `mint.json` |
| **VitePress** | Place in `public/llms.txt` |
| **GitBook** | Add as a custom page at the `/llms.txt` path, or use a reverse-proxy rule |
| **Other** | Any file served at `<base-url>/llms.txt` works |

</details>

## Development

```bash
python -m unittest discover tests
```

The tests use fixtures and mocks, so they need no Browserless token or network access.

## Credits

This tool builds on the [Agent-Friendly Documentation Spec](https://github.com/agent-ecosystem/agent-docs-spec) (v0.6.0) by Dachary Carey and community contributors, licensed [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), and on its reference implementation, [AFDocs](https://afdocs.dev) ([source](https://github.com/agent-ecosystem/afdocs), MIT). Many check IDs, their thresholds, some fix guidance, and the list of non-documentation paths are adapted from them; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for details and license texts. This project is independent and isn't affiliated with or endorsed by the spec or afdocs authors.

**How this tool differs from afdocs:**

- **Measured in a real browser:** each page is loaded in headless Chrome through [Browserless](https://www.browserless.io/?utm_source=github&utm_medium=referral&utm_campaign=docs-agent-score&utm_content=credits), and the rendered DOM is compared with the raw server HTML from the same session. afdocs uses plain HTTP and looks for single-page-app markers instead.
- **Every listed page is scored:** rather than a sample (afdocs checks 50 pages by default), every page in `llms.txt`, including linked section `llms.txt` files, is scored.
- **Accessibility tree check:** flags links and buttons with no accessible name, as tree-reading browser agents see them.
- **Extra per-page checks:** canonical tag, code block language tags, content depth, navigation noise, image alt attributes, table headers, JSON-LD, meta description, heading hierarchy, and broken internal links.
- **Fix prompt:** writes a `fix_prompt.md` you can paste into Claude Code (or any LLM) in your docs repo.
- **Regression tracking:** diffs each run against the previous one to surface score drops.

It also implements fewer of the spec's checks than afdocs does; see [METHODOLOGY.md](METHODOLOGY.md#relationship-to-the-spec-and-afdocs).

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for setup and conventions, and [SECURITY.md](SECURITY.md) to report a vulnerability privately.

## More from Browserless

- [`browserless`](https://github.com/browserless/browserless): headless browsers for Puppeteer and Playwright, in Docker or our cloud.
- [`browserless-mcp`](https://github.com/browserless/browserless-mcp): give any AI agent a real browser through the Model Context Protocol.
- [`browserless-cli`](https://github.com/browserless/browserless-cli): manage profiles, sessions and the browser agent from your terminal.
- [`browser-benchmark`](https://github.com/browserless/browser-benchmark): an open benchmark of cloud browser infrastructure and browser-agent providers.
- Plugins: [Claude Code](https://github.com/browserless/claude-plugin), [Cursor](https://github.com/browserless/cursor-mcp-plugin), [Gemini CLI](https://github.com/browserless/gemini-extension), [n8n](https://github.com/browserless/n8n-nodes-browserless-api), [Dify](https://github.com/browserless/dify-plugin).
- [All repositories](https://github.com/browserless)

[YouTube](https://www.youtube.com/@browserless) · [Blog](https://www.browserless.io/blog?utm_source=github&utm_medium=referral&utm_campaign=docs-agent-score&utm_content=footer) · [Changelog](https://www.browserless.io/changelog?utm_source=github&utm_medium=referral&utm_campaign=docs-agent-score&utm_content=footer) · [Status](https://status.browserless.io/) · [X](https://x.com/browserless) · [LinkedIn](https://www.linkedin.com/company/browserless)

## License

[MIT](LICENSE)
