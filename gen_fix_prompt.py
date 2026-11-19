#!/usr/bin/env python3
"""
gen_fix_prompt.py

Reads docs_agent_score.py results JSON and writes a Claude Code prompt
(fix_prompt.md) that can be run inside the docs repo to address all findings.

Usage:
    python gen_fix_prompt.py --results results/latest.json --out fix_prompt.md
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

FIX_GUIDANCE = {
    # --- Site-level: llms.txt ---
    "llms-txt-exists": {
        "title": "llms.txt missing",
        "how": "Create an `llms.txt` file served at `<your-docs-root>/llms.txt` listing every doc page URL "
               "as a markdown link. Place it in your static assets folder (e.g. `static/`, `public/`, `assets/`). "
               "Keep it under 50,000 characters.",
    },
    "llms-txt-size": {
        "title": "llms.txt too large (>50k chars)",
        "how": "Trim `llms.txt` below 50,000 characters. Prefer short descriptions over inlined content. "
               "Remove low-value pages (changelog, search, auto-generated schema stubs).",
    },
    "llms-txt-valid": {
        "title": "llms.txt doesn't follow the spec format",
        "how": "Structure your llms.txt with: (1) an H1 title as the first line (`# Product Docs`), "
               "(2) a blockquote summary (lines starting with `>`), "
               "(3) heading-delimited sections with `[Title](URL): description` links. "
               "See llmstxt.org for the full spec.",
    },
    "llms-txt-links-resolve": {
        "title": "Links in llms.txt return 404",
        "how": "Check each broken link in llms.txt — these are usually pages that were renamed or removed. "
               "Either update the link or remove the entry. "
               "The best long-term fix is generating llms.txt at build time so it stays in sync with your content.",
    },
    "llms-txt-links-markdown": {
        "title": "llms.txt links to HTML instead of .md pages",
        "how": "Update the URLs in llms.txt to use .md variants (e.g. `/guide` → `/guide.md`). "
               "Agents following these links receive clean markdown instead of HTML. "
               "Check whether your platform serves .md URLs (most static site generators do) and "
               "update the links — this is typically a find-and-replace on the file.",
    },
    "llms-txt-coverage": {
        "title": "llms.txt is missing pages that exist in your sitemap",
        "how": "Regenerate llms.txt from your sitemap or build pipeline. "
               "Pages missing from llms.txt are invisible to agents that use it for discovery. "
               "Best practice: generate llms.txt at build time from the same source as your sitemap.",
    },
    "llms-full-txt": {
        "title": "llms-full.txt missing",
        "how": "Create an `llms-full.txt` file served at `<your-docs-root>/llms-full.txt` containing "
               "the full markdown content of every page concatenated. "
               "This lets agents load the entire docs corpus in one fetch. "
               "Generate it as part of your build process by concatenating all source markdown files.",
    },
    # --- Site-level: access ---
    "auth-gate": {
        "title": "Documentation requires authentication",
        "how": "Make documentation pages publicly accessible without login. "
               "Auth-gated docs are completely invisible to AI agents — they fall back to training data. "
               "At minimum, publish a public llms.txt pointing to whatever content can be made available. "
               "Consider ungating API references and integration guides, which agents need most.",
    },
    "http-status-codes": {
        "title": "Non-existent pages return 200 (soft 404)",
        "how": "Configure your server to return a proper 404 status for missing pages. "
               "Soft 404s cause agents to trust and use 'page not found' HTML as if it were real documentation. "
               "Most docs platforms handle this correctly by default — check your SPA routing config.",
    },
    "cache-header-hygiene": {
        "title": "llms.txt has aggressive or missing cache headers",
        "how": "Set `Cache-Control: max-age=3600, must-revalidate` on your llms.txt endpoint. "
               "Include `ETag` or `Last-Modified` headers for conditional revalidation. "
               "Aggressive caching delays how quickly agents see updates after you edit the file.",
    },
    # --- Foundational per-page ---
    "noindex": {
        "title": "Page is noindexed or blocked by robots.txt",
        "how": "Remove `<meta name='robots' content='noindex'>` from the page or update robots.txt to allow the URL. "
               "Agents following crawl rules will skip noindexed pages entirely.",
    },
    "empty-shell": {
        "title": "Page is a CSR empty shell (agent sees blank page)",
        "how": "Enable SSR or pre-rendering so the raw HTML contains real text content. "
               "Agents that fetch HTML directly (without running JavaScript) will see an empty page. "
               "Check your framework's SSR/SSG settings and ensure routes are pre-rendered at build time. "
               "Target: raw/rendered text ratio >= 0.6.",
    },
    # --- Per-page content ---
    "markdown-availability": {
        "title": "No .md variant available",
        "how": "Ensure a plain-markdown version is served at `<url>.md`. "
               "Most static site generators (Docusaurus, VitePress, Mintlify) do this automatically "
               "when the source file ends in `.md`. If your platform doesn't, consider adding a route "
               "that serves the raw source file, or a build step that outputs `.md` files alongside HTML.",
    },
    "page-size": {
        "title": "Page too large for agent context",
        "how": "Split long pages into sub-pages or add a summary that links to sections. "
               "Claude Code limit: 100,000 chars. MCP fetch reference limit: 5,000 chars. "
               "Consider moving large API specs to a separate paginated route.",
    },
    "heading-hierarchy": {
        "title": "Bad heading structure (missing or multiple H1s)",
        "how": "Each page must have exactly one `# Title` (H1). "
               "Demote extras to H2. Do not skip heading levels (H1 → H3).",
    },
    "meta-description": {
        "title": "Meta description missing or too short",
        "how": "Add a `<meta name='description'>` tag to the page `<head>` with 50–160 characters "
               "summarising the page. Most docs platforms support this via a `description:` field "
               "in the page's frontmatter or config.",
    },
    "json-ld": {
        "title": "No JSON-LD structured data",
        "how": "Add a `<script type='application/ld+json'>` block to the page `<head>` or site layout. "
               "`TechArticle` or `WebPage` schema is appropriate for docs pages. "
               "Add it via your platform's head injection mechanism (custom layout, theme, or build plugin).",
    },
    "canonical": {
        "title": "Canonical tag missing or pointing elsewhere",
        "how": "Add `<link rel='canonical' href='<page-url>'>` to the page `<head>`. "
               "Most docs platforms set this automatically — check for custom pages, redirects, or "
               "duplicate-content configurations that may override it. "
               "A canonical pointing to a different URL tells agents this page is a duplicate.",
    },
    "code-block-lang": {
        "title": "Code blocks missing language tags",
        "how": "Add language identifiers to all fenced code blocks: ` ```python `, ` ```javascript `, etc. "
               "Agents use language hints to parse and understand code examples. "
               "In MDX/Markdown, bare ` ``` ` blocks get no syntax context.",
    },
    "content-depth": {
        "title": "Page too thin (low word count)",
        "how": "Pages under 100 words provide little value to agents. "
               "Expand stub pages with explanations, examples, or parameter descriptions. "
               "If a page is intentionally minimal (e.g. a redirect landing), consider removing it from llms.txt.",
    },
    "nav-noise": {
        "title": "High navigation noise (no semantic landmark or low main/body ratio)",
        "how": "Wrap page content in a `<main>` or `<article>` element so agents can identify the primary content. "
               "Check your site's layout template and ensure the content area uses a semantic landmark. "
               "Custom or heavily modified layouts are the most common cause of a missing `<main>` tag.",
    },
    "image-alt": {
        "title": "Images missing alt text",
        "how": "Add descriptive `alt` attributes to all `<img>` tags. "
               "In Markdown: `![descriptive alt text](image.png)`. "
               "Agents cannot see images — alt text is their only access to visual content.",
    },
    "table-headers": {
        "title": "Tables missing header row (<th>)",
        "how": "Add a header row with `<th>` elements to every table. "
               "In Markdown: ensure the first row is separated from data rows with `| --- |`. "
               "Agents use column headers to understand what each cell means.",
    },
    # --- Per-page: new checks ---
    "llms-txt-directive": {
        "title": "Page body doesn't reference llms.txt",
        "how": "Add a visually-hidden element near the top of each page pointing to your llms.txt. "
               "Example: `<div class='sr-only'>For AI agents: documentation index at /llms.txt</div>`. "
               "This helps agents that land on a page directly discover the full documentation index. "
               "Add it through your docs platform's page template (server-rendered, not JS-injected).",
    },
    "redirect-behavior": {
        "title": "Page uses meta refresh or cross-host redirect",
        "how": "Replace `<meta http-equiv='refresh'>` redirects with server-side HTTP 301/302 redirects. "
               "Agents don't execute JavaScript or follow meta refresh tags. "
               "For cross-host redirects, prefer same-host redirects or update links to point directly to the destination.",
    },
    "tabbed-content": {
        "title": "Tabbed content serializes to a very large document",
        "how": "Tabbed UI components (showing the same steps in N language variants) serialize into a single "
               "massive document when agents read the page. Consider splitting variants into separate pages "
               "(e.g. /quickstart/python, /quickstart/node) so each fits within agent context windows. "
               "Alternatively, provide query parameters to let agents request a specific variant.",
    },
    "code-fence-validity": {
        "title": "Unclosed code fence in markdown",
        "how": "Find and close the unclosed ``` or ~~~ code fence in the .md version of the page. "
               "An unclosed fence causes everything after it to be interpreted as code by agents, "
               "destroying the rest of the page's meaning. "
               "Pay attention to nested code examples inside code blocks, which are the most common cause.",
    },
    "llms-txt-directive-md": {
        "title": "Markdown version doesn't reference llms.txt",
        "how": "Add a blockquote near the top of each markdown page pointing to your llms.txt index. "
               "Example: `> For the complete documentation index, see [llms.txt](/llms.txt)`. "
               "Agents that fetch the .md version of pages benefit from a pointer to the full index.",
    },
    "axtree-unlabelled": {
        "title": "Unlabelled interactive elements (invisible to AXTree agents)",
        "how": "Add accessible names to every link and button. "
               "For icon-only links: add `aria-label` or visually-hidden text (e.g. `<span class='sr-only'>View docs</span>`). "
               "For buttons: ensure they contain text or have `aria-label` set. "
               "AXTree-based agents (Playwright MCP, browser-use) read element names from the accessibility tree — "
               "an unlabelled link appears as an anonymous node with no text, making it useless to the agent.",
    },
    "broken-links": {
        "title": "Broken internal links (404s)",
        "how": "Fix or remove each broken link listed. "
               "Common causes: renamed slugs without a redirect, deleted pages, typos in hrefs. "
               "If the target page was moved, add a redirect in your platform's redirect config "
               "rather than removing the link, so existing bookmarks and training data still work.",
    },
}

# Checks that apply to the whole site (not per-page) — shown once in the fix prompt
SITE_WIDE_CHECKS = {
    "llms-txt-exists", "llms-txt-size", "llms-full-txt",
    "llms-txt-valid", "llms-txt-links-resolve", "llms-txt-links-markdown",
    "cache-header-hygiene", "llms-txt-coverage", "auth-gate", "http-status-codes",
}


def load_results(path: str) -> dict:
    with open(path) as f:
        return json.load(f)


def group_failures(results: dict) -> dict[str, list[dict]]:
    """Group FAIL and WARN findings by check id."""
    grouped: dict[str, list[dict]] = defaultdict(list)
    for url, page in results["pages"].items():
        for check in page["checks"]:
            if check["status"] in ("FAIL", "WARN"):
                grouped[check["id"]].append({
                    "url": url,
                    "status": check["status"],
                    "detail": check["detail"],
                    "page_score": page["score"],
                })
    return dict(grouped)


def render_prompt(results: dict, grouped: dict[str, list[dict]]) -> str:
    overall = results["overall_score"]
    base_url = results["base_url"]
    generated_at = results["generated_at"]
    total_pages = len(results["pages"])

    lines = [
        "# Docs Agent Readability — Fix Prompt",
        "",
        f"Generated from: `{base_url}` scan on {generated_at[:10]}  ",
        f"Overall score: **{overall}/100** across {total_pages} pages",
        "",
        "You are working inside the docs source repository. "
        "Fix every issue listed below. "
        "Work through each section in order — foundational issues first, "
        "then per-page issues. "
        "After making changes, do not re-run the scoring tool; "
        "just apply the fixes described.",
        "",
        "---",
        "",
    ]

    if not grouped:
        lines += ["No issues found. All checks passed.", ""]
        return "\n".join(lines)

    foundational = {
        "llms-txt-exists", "llms-txt-size", "llms-full-txt", "llms-txt-valid",
        "auth-gate", "http-status-codes", "noindex", "empty-shell",
    }
    ordered_keys = sorted(grouped.keys(), key=lambda k: (0 if k in foundational else 1, k))

    for check_id in ordered_keys:
        findings = grouped[check_id]
        guidance = FIX_GUIDANCE.get(check_id, {
            "title": check_id,
            "how": "Investigate and fix this check.",
        })

        fails = [f for f in findings if f["status"] == "FAIL"]
        warns = [f for f in findings if f["status"] == "WARN"]

        lines += [
            f"## {guidance['title']}",
            "",
            f"**How to fix:** {guidance['how']}",
            "",
        ]

        if check_id in SITE_WIDE_CHECKS:
            sample = (fails or warns)[0]
            status = "FAIL" if fails else "WARN"
            lines += [
                f"**{status} (site-wide — affects all {len(findings)} pages):**",
                f"- `{base_url}` — {sample['detail']}",
                "",
            ]
        else:
            if fails:
                lines.append(f"**FAILs ({len(fails)} pages):**")
                for f in sorted(fails, key=lambda x: x["page_score"]):
                    lines.append(f"- `{f['url']}` — {f['detail']}")
                lines.append("")

            if warns:
                lines.append(f"**WARNs ({len(warns)} pages):**")
                for f in sorted(warns, key=lambda x: x["page_score"]):
                    lines.append(f"- `{f['url']}` — {f['detail']}")
                lines.append("")

        lines.append("---")
        lines.append("")

    lines += [
        "## Verification",
        "",
        "After applying all fixes, confirm:",
        "- Every page listed above has been addressed",
        "- No new H1/frontmatter issues introduced in changed files",
        "- `llms.txt` is under 50,000 characters if modified",
        "- All code blocks in changed files have language tags",
        "- All images in changed files have alt text",
        "- No broken internal links remain",
        "",
    ]

    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", default="results/latest.json")
    parser.add_argument("--out", default="results/fix_prompt.md")
    args = parser.parse_args()

    results = load_results(args.results)
    grouped = group_failures(results)
    prompt = render_prompt(results, grouped)

    Path(args.out).write_text(prompt)
    print(f"Wrote {args.out}  ({len(prompt)} chars)")
    print(f"Issues found: {sum(len(v) for v in grouped.values())} across {len(grouped)} check types")


if __name__ == "__main__":
    main()
