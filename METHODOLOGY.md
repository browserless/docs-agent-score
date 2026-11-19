# Methodology

How `docs-agent-score` measures AI agent readability, and why it uses a real browser.

## How it works

The tool runs in three phases:

**1. Site-level checks** — computed once before any pages are scanned. These measure properties of the site as a whole: whether `llms.txt` exists, whether it follows the spec, whether its links resolve, how much of the sitemap it covers, cache headers, auth gates, and soft 404 behaviour.

**2. Per-page checks** — one Browserless call per page fetches both the raw server HTML and the fully-rendered DOM in the same browser session. From that single call the tool extracts ~18 signals: heading structure, meta description, canonical tag, code block language tags, image alt text, table headers, internal links, whether the page references `llms.txt`, whether tabbed content serialises to an oversized blob, and more. A separate plain HTTP fetch checks for a `.md` variant and validates its code fences.

**3. Post-scan broken-link check** — all internal links collected across every page are deduplicated and HEAD-checked in parallel before the final score is calculated.

## Why a real browser

Most docs sites today are built with React, Vue, or similar frameworks. They ship HTML that looks like this to a plain HTTP client:

```html
<div id="root"></div>
```

The content only exists after JavaScript runs. An AI agent using a plain fetch (MCP fetch tool, `curl`, most scraping libraries) sees that empty shell — not the actual documentation.

Browserless runs a real Chromium instance, so the tool can measure both sides:

- **Raw HTML** — what a plain-fetch agent actually receives from the server
- **Rendered DOM** — what the page looks like after JavaScript hydration

The ratio of raw text to rendered text is the `empty-shell` check. A ratio below 0.2 means 80%+ of the page content is invisible to agents that don't run JavaScript. That's a foundational check: failing it caps the page score at 40/100 regardless of everything else.

## How browser agents read the web

Browser-based agents — [Claude Computer Use](https://docs.anthropic.com/en/docs/agents-and-tools/computer-use), [Devin](https://devin.ai), [OpenAI Operator](https://openai.com/index/introducing-operator/), and similar tools — control a real Chromium instance to navigate the web. All of them start from the same place: a fully-rendered DOM. What differs is how they read it.

There are three architectures in practice:

| Architecture | How it reads the page | Examples |
|---|---|---|
| **Screenshot + vision** | Takes a screenshot, passes the image to a vision model. Sees layout and visual context; no access to the DOM directly. | Claude Computer Use, OpenAI CUA |
| **Accessibility tree** | Reads the browser's accessibility tree (AXTree) — a compact snapshot of the DOM built from [WAI-ARIA roles](https://www.w3.org/TR/wai-aria-1.2/) and semantic HTML. Browserless describes this as "smaller, faster, and more stable for LLM reasoning than vision or raw DOM." | [Browserless Agent](https://www.browserless.io/blog/introducing-browserless-agent), [Playwright](https://playwright.dev/docs/api/class-page#page-inner-text) MCP, MultiOn |
| **DOM / text extraction** | Extracts rendered text directly via `document.body.innerText` or similar. Simple and token-efficient; loses structural metadata. | [Puppeteer](https://pptr.dev/)-based agents, older frameworks |

All three architectures depend on the page being fully rendered — JavaScript must have run, the DOM must be built. A page that is an empty shell before hydration fails all three.

*Sources: [Introducing Browserless Agent](https://www.browserless.io/blog/introducing-browserless-agent) — Browserless; [The Three Architectures of Browser Agents](https://dev.to/alexey_sokolov_10deecd763/runtime-snapshots-16-the-three-architectures-of-browser-agents-4gkc) — DEV.to; [Developing a computer use model](https://www.anthropic.com/research/developing-computer-use) — Anthropic*

### How this tool measures browser agent readability

The [Browserless](https://browserless.io) script runs real Chromium and queries the rendered DOM — the shared dependency all three architectures have. Coverage varies by architecture:

**DOM / text extraction — fully covered.**
`document.body.innerText` is exactly what these agents receive. The `empty-shell`, `page-size`, `content-depth`, and `tabbed-content` checks all measure the rendered text directly.

**Accessibility tree — covered.**
The tool queries specific ARIA roles (`[role="tabpanel"]`, `[role="tablist"]`) and checks for `<main>` / `<article>` landmarks. It also extracts the full AXTree via the Chrome DevTools Protocol (`Accessibility.getFullAXTree`) and checks for unlabelled interactive elements — links and buttons with no accessible name appear as anonymous nodes to AXTree agents and are useless to them. This is the `axtree-unlabelled` check.

**Screenshot + vision — prerequisite only.**
The `empty-shell` check confirms the page rendered, which is necessary for a screenshot agent to see any content. The tool does not simulate what a vision model would interpret from a screenshot — visual layout, overlapping elements, and contrast are not tested.

### Which checks test browser-agent vs plain-fetch experience

| Check | Who it affects |
|---|---|
| `empty-shell` | Plain-fetch agents — browser agents always get the rendered DOM |
| `tabbed-content` | Browser agents primarily — they read all tab panels at once via the ARIA DOM |
| `llms-txt-directive` | Browser agents primarily — JS-injected directives are invisible to plain fetch |
| `redirect-behavior` | Browser agents primarily — JS redirects and `window.location` changes only affect them |
| `nav-noise` | Browser agents primarily — they use `<main>` / `role="main"` to skip nav chrome |
| `json-ld`, `canonical` | Both — but JS-injected variants only exist in the rendered DOM |
| `markdown-availability` | Plain-fetch agents primarily — browser agents can render HTML, but `.md` gives cleaner text |
| `page-size` | Both — browser agents see rendered DOM text; plain-fetch agents see raw HTML |
| All other checks | Affects both agent types equally |


## What each layer contributes

### Browserless (real browser required)

| Check | Why browser rendering is needed |
|---|---|
| `empty-shell` | Compares raw HTML text length to rendered DOM text length. Impossible without both. |
| `llms-txt-directive` | Checks rendered body (excluding nav) for an llms.txt reference. JS-injected directives are invisible to plain HTTP. |
| `redirect-behavior` | Captures `window.location.href` after navigation — JS redirects change this; plain HTTP doesn't follow them. |
| `tabbed-content` | Reads `[role="tabpanel"]` from the live DOM. Tab panels are often lazy-rendered. |
| `internalLinks` | Collects all rendered links, including JS-rendered navigation. |
| `json-ld`, `canonical` | Some frameworks inject these via JS after hydration; browser rendering catches them regardless. |

### Plain HTTP (no browser needed)

All site-level checks run as ordinary HTTP requests outside of Browserless:

- `llms-txt-*` checks — HEAD/GET requests against the llms.txt file and its links
- `cache-header-hygiene` — reads `Cache-Control` / `ETag` response headers
- `auth-gate` — GET a sample of pages and look for 401/403, SSO redirects, or login forms
- `http-status-codes` — probes fabricated URLs to detect soft 404s
- `markdown-availability`, `code-fence-validity` — plain GET of `<url>.md`
- `broken-links` — concurrent HEAD requests across all internal links

## Scoring

Each check returns one of four statuses:

| Status | Points |
|---|---|
| PASS | 1.0 |
| WARN | 0.5 |
| FAIL | 0.0 |
| NA | excluded |

A page score is `(sum of points / applicable checks) × 100`, rounded to the nearest integer.

**Foundational checks** act as a score cap: if any foundational check fails, the page score is capped at 40/100. The foundational checks are `empty-shell`, `noindex`, and `llms-txt-exists` — these represent conditions where the page is effectively inaccessible to agents regardless of its content quality.

**Site-level checks** (llms.txt checks, auth gate, http-status-codes, etc.) are computed once but included in every page's check list. This means they affect every page's score equally — a missing or malformed `llms.txt` is a site-wide problem that penalises all pages.

The **overall score** is the mean of all page scores.

## Check reference

### Site-level

| ID | What it measures |
|---|---|
| `llms-txt-exists` | `llms.txt` present and returns 200 |
| `llms-txt-size` | `llms.txt` under 50,000 chars (fits agent context windows) |
| `llms-txt-valid` | Follows llmstxt.org spec: H1 title, blockquote summary, markdown links |
| `llms-txt-links-resolve` | Links listed in `llms.txt` return 200 |
| `llms-txt-links-markdown` | Links in `llms.txt` point to `.md` URLs rather than HTML |
| `llms-txt-sections` | Every section `llms.txt` linked from the root index loads (only reported as a WARN when one fails) |
| `llms-txt-coverage` | `llms.txt`, including linked section `llms.txt` files, covers ≥ 95% of pages in `sitemap.xml` (excluding `LLMS_COVERAGE_EXCLUDE` prefixes) |
| `llms-full-txt` | `llms-full.txt` present (full corpus in one fetch) |
| `cache-header-hygiene` | `llms.txt` endpoint has short enough cache TTL for timely updates |
| `auth-gate` | Doc pages accessible without authentication |
| `http-status-codes` | Non-existent URLs return 4xx, not a soft 200 |

### Per-page

| ID | What it measures |
|---|---|
| `noindex` ⚑ | Page not blocked by `robots.txt` or `<meta name="robots" content="noindex">` |
| `empty-shell` ⚑ | Raw HTML / rendered DOM text ratio ≥ 0.6 |
| `markdown-availability` | `.md` variant served at `<url>.md` |
| `page-size` | Under 100k chars (Claude Code limit) / 5k chars (MCP fetch limit) |
| `heading-hierarchy` | Single H1, no skipped heading levels |
| `meta-description` | Present and 50–160 chars |
| `json-ld` | Structured data block present |
| `canonical` | Canonical tag present and matches page URL |
| `code-block-lang` | All code blocks have language tags |
| `content-depth` | ≥ 100 words |
| `nav-noise` | `<main>` / `<article>` landmark present; main content ≥ 20% of body text |
| `image-alt` | All images have an `alt` attribute; `alt=""` marks a decorative image and is not counted as missing |
| `table-headers` | All tables have `<th>` header rows |
| `llms-txt-directive` | Page body (outside nav) references `llms.txt` |
| `redirect-behavior` | No meta refresh or cross-host redirects |
| `tabbed-content` | Serialised tab panels under 100k chars |
| `code-fence-validity` | No unclosed code fences in `.md` version |
| `llms-txt-directive-md` | `.md` version references `llms.txt` near the top |
| `axtree-unlabelled` | No links or buttons with missing accessible names in the AXTree |

### Post-scan

| ID | What it measures |
|---|---|
| `broken-links` | All internal links on the page return < 400 |

⚑ Foundational — failure caps page score at 40/100.

## Relationship to the spec and afdocs

This tool builds on the [Agent-Friendly Documentation Spec](https://github.com/agent-ecosystem/agent-docs-spec) (v0.6.0, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)) and its reference implementation, [AFDocs](https://afdocs.dev) (MIT). It is an independent implementation, not affiliated with or endorsed by either project. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for what is adapted from them.

The main difference is the rendering layer: AFDocs uses plain HTTP and looks for single-page-app markers to infer JavaScript dependence; this tool loads each page in a real browser through Browserless and measures it directly. That matters most for single-page-app documentation sites, where the gap between raw and rendered HTML is large and invisible to plain-fetch checks.

**Spec checks implemented under the same ID:** `llms-txt-exists`, `llms-txt-size`, `llms-txt-valid`, `llms-txt-links-resolve`, `llms-txt-links-markdown`, `llms-txt-coverage`, `llms-txt-directive-md`, `cache-header-hygiene`, `http-status-codes`, `redirect-behavior`.

**Spec checks covered by a similar check here:**

| Spec check | Here | Difference |
|---|---|---|
| `auth-gate-detection` | `auth-gate` | Samples five pages |
| `rendering-strategy` | `empty-shell` | Compares raw and rendered HTML in a real browser instead of looking for framework markers |
| `markdown-url-support` | `markdown-availability` | Checks `<url>.md` only |
| `markdown-code-fence-validity` | `code-fence-validity` | |
| `tabbed-content-serialization` | `tabbed-content` | Measures rendered tab panels |
| `llms-txt-directive-html` | `llms-txt-directive` | |
| `page-size-html`, `page-size-markdown` | `page-size` | One check on rendered text length |

**Spec checks not implemented here:** `content-negotiation`, `content-start-position`, `markdown-content-parity`, `markdown-link-portability`, `section-header-quality`, `embedded-data-serialization`, `single-fetch-completeness`, `page-size-transfer`, `auth-alternative-access`, and `bot-protection-interference`. Use [AFDocs](https://afdocs.dev) if you need them.
