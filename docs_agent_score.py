#!/usr/bin/env python3
"""
docs_agent_score.py — v4

Checks (29 total):
  Site-level (computed once, applied to all pages):
    llms-txt-exists / llms-txt-size, llms-txt-valid, llms-txt-links-resolve,
    llms-txt-links-markdown, cache-header-hygiene, llms-txt-coverage,
    llms-full-txt, auth-gate, http-status-codes

  Per-page (one Browserless call):
    noindex [FOUNDATIONAL], empty-shell [FOUNDATIONAL], markdown-availability,
    page-size, heading-hierarchy, meta-description, json-ld, canonical,
    code-block-lang, content-depth, nav-noise, image-alt, table-headers,
    llms-txt-directive, redirect-behavior, tabbed-content

  From markdown fetch (per-page):
    code-fence-validity, llms-txt-directive-md

  Post-scan:
    broken-links

Usage:
    python docs_agent_score.py \\
        --base-url https://docs.example.com \\
        --out results/2026-06-30.json \\
        --prev results/latest.json

Requires: requests
Set BROWSERLESS_TOKEN in the environment.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import requests

BROWSERLESS_TOKEN = os.environ.get("BROWSERLESS_TOKEN")
BROWSERLESS_BASE = os.environ.get("BROWSERLESS_BASE", "https://production-sfo.browserless.io")

AGENT_LIMITS = {
    "claude_code": 100_000,
    "mcp_fetch_reference": 5_000,
}

REQUEST_TIMEOUT = 30
FUNCTION_TIMEOUT = 60
CONCURRENT_WORKERS = 5
LINK_CHECK_WORKERS = 5
LINK_CHECK_RETRIES = 3
LINK_CHECK_RETRY_DELAY = 3
FETCH_RETRIES = 1            # extra Browserless attempts on timeout / 429 / 5xx
FETCH_RETRY_BACKOFF = 10     # seconds before a retry (Retry-After honoured, capped)
FETCH_RETRY_MAX_WAIT = 60

# Path suffixes in llms.txt that are machine-readable files, not doc pages.
NON_HTML_SUFFIXES = (".json", ".yaml", ".yml", ".xml", ".txt")

# Sitemap path prefixes deliberately left out of llms.txt (e.g. generated reference
# stubs kept out to stay within the llms.txt size budget). None by default; set a
# comma-separated LLMS_COVERAGE_EXCLUDE env var, e.g. "/reference/types/,/api/enums/".
DEFAULT_COVERAGE_EXCLUDE_PREFIXES: tuple[str, ...] = ()

NON_DOC_PATHS = frozenset([
    "/blog", "/pricing", "/about", "/careers", "/career", "/jobs", "/job",
    "/contact", "/legal", "/privacy", "/terms", "/login", "/signup",
    "/sign-up", "/sign-in", "/register", "/404", "/500",
])

SSO_PATTERNS = re.compile(
    r'okta\.com|auth0\.com|login\.microsoftonline|accounts\.google|salesforce\.com'
    r'|/sso/|/idp/|\.idp\.|/auth-provider|/saml/|/oauth2/',
    re.I,
)


# ---------------------------------------------------------------------------
# Sitemap helper
# ---------------------------------------------------------------------------

def fetch_sitemap_urls(base_url: str, limit: int | None = None) -> list[str]:
    """Fetch URLs from sitemap.xml, handling sitemap indexes up to one level deep."""
    def parse_sitemap(text: str, depth: int = 0) -> list[str]:
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            return []
        ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        indexes = root.findall("sm:sitemap/sm:loc", ns)
        if indexes and depth == 0:
            urls: list[str] = []
            for idx in indexes:
                if idx.text:
                    try:
                        r = requests.get(idx.text, timeout=REQUEST_TIMEOUT)
                        if r.status_code == 200:
                            urls.extend(parse_sitemap(r.text, depth + 1))
                    except requests.RequestException:
                        pass
            return urls
        return [loc.text for loc in root.findall("sm:url/sm:loc", ns) if loc.text]

    try:
        resp = requests.get(urljoin(base_url, "/sitemap.xml"), timeout=REQUEST_TIMEOUT)
        if resp.status_code != 200:
            return []
        return parse_sitemap(resp.text)[:limit]
    except requests.RequestException:
        return []


def _is_doc_url(url: str) -> bool:
    path = urlparse(url).path
    for prefix in NON_DOC_PATHS:
        if path == prefix or path.startswith(prefix + "/"):
            return False
    return True


# ---------------------------------------------------------------------------
# Broken-link batch check (used by both site-level and post-scan phases)
# ---------------------------------------------------------------------------

def check_broken_links_batch(urls: list[str]) -> set[str]:
    broken: set[str] = set()

    def head_check_once(url: str) -> bool:
        try:
            resp = requests.head(url, timeout=10, allow_redirects=True,
                                 headers={"User-Agent": "docs-agent-score/1.0"})
            return resp.status_code >= 400
        except requests.RequestException:
            return True

    def head_check(url: str) -> tuple[str, bool]:
        is_broken = head_check_once(url)
        attempt = 0
        while is_broken and attempt < LINK_CHECK_RETRIES:
            time.sleep(LINK_CHECK_RETRY_DELAY)
            is_broken = head_check_once(url)
            attempt += 1
        return url, is_broken

    with ThreadPoolExecutor(max_workers=LINK_CHECK_WORKERS) as pool:
        futures = {pool.submit(head_check, url): url for url in urls}
        for future in as_completed(futures):
            url, is_broken = future.result()
            if is_broken:
                broken.add(url)
    return broken


# ---------------------------------------------------------------------------
# Site-level checks (computed once, prepended to every page's check list)
# ---------------------------------------------------------------------------

def collect_site_checks(base_url: str) -> tuple[list[str], list[dict]]:
    """Discover page URLs and compute all site-level checks. Returns (urls, site_checks)."""
    site_checks: list[dict] = []
    llms_urls: list[str] = []

    llms_url = urljoin(base_url, "/llms.txt")
    llms_resp: requests.Response | None = None
    llms_text = ""
    try:
        llms_resp = requests.get(llms_url, timeout=REQUEST_TIMEOUT,
                                 headers={"User-Agent": "docs-agent-score/1.0"})
        if llms_resp.status_code == 200:
            llms_text = llms_resp.text
    except requests.RequestException:
        pass

    if llms_text:
        size = len(llms_text)
        seen: set[str] = set()
        raw_llms_urls: list[str] = []  # original URLs as written in llms.txt (may be .md)

        def add_page_links(text: str) -> list[str]:
            """Add page links from an llms.txt body; return same-site section llms.txt links."""
            sections: list[str] = []
            for u in re.findall(r'\[(?:[^\]]+)\]\((https?://[^)]+)\)', text):
                if not u.startswith(base_url):
                    continue
                if u.endswith("/llms.txt"):
                    sections.append(u)
                elif not u.endswith(".txt") and u not in seen:
                    seen.add(u)
                    raw_llms_urls.append(u)
                    # Score the HTML page, not the .md variant
                    llms_urls.append(u[:-3] if u.endswith(".md") else u)
            return sections

        # A large llms.txt may be split into a root index that links to per-section
        # llms.txt files. Follow those (same site, one level deep) so their pages are
        # scored and counted toward coverage.
        section_urls = [u for u in dict.fromkeys(add_page_links(llms_text)) if u != llms_url]
        sections_loaded = 0
        for section_url in section_urls:
            try:
                r = requests.get(section_url, timeout=REQUEST_TIMEOUT,
                                 headers={"User-Agent": "docs-agent-score/1.0"})
            except requests.RequestException:
                continue
            if r.status_code == 200:
                sections_loaded += 1
                add_page_links(r.text)  # nested section links beyond one level are ignored
        if section_urls:
            print(f"llms.txt links to {len(section_urls)} section llms.txt files "
                  f"({sections_loaded} loaded)")

        section_note = (f" (incl. {sections_loaded}/{len(section_urls)} section llms.txt files)"
                        if section_urls else "")
        site_checks.append(
            {"id": "llms-txt-size", "status": "WARN", "detail": f"{size} chars (>50k)"}
            if size > 50_000
            else {"id": "llms-txt-exists", "status": "PASS",
                  "detail": f"{size} chars, {len(llms_urls)} URLs{section_note}"}
        )
        if section_urls and sections_loaded < len(section_urls):
            site_checks.append({"id": "llms-txt-sections", "status": "WARN",
                                "detail": f"{len(section_urls) - sections_loaded}/{len(section_urls)} "
                                          "section llms.txt files failed to load"})
        site_checks.append(check_llms_txt_valid(llms_text))
        site_checks.append(check_llms_txt_links_resolve(raw_llms_urls[:50]))
        site_checks.append(check_llms_txt_links_markdown(raw_llms_urls[:10]))
        if llms_resp is not None:
            site_checks.append(check_cache_header_hygiene(llms_resp))
        site_checks.append(check_llms_txt_coverage(base_url, llms_urls))
    else:
        code = llms_resp.status_code if llms_resp else "error"
        site_checks.append({"id": "llms-txt-exists", "status": "FAIL", "detail": f"HTTP {code}"})
        sitemap_urls = fetch_sitemap_urls(base_url)
        llms_urls = [u for u in sitemap_urls if u.startswith(base_url) and _is_doc_url(u)]
        if llms_urls:
            print(f"No llms.txt — using sitemap.xml ({len(llms_urls)} URLs)")

    site_checks.append(check_llms_full_txt(base_url))

    sample = llms_urls[:5]
    if sample:
        site_checks.append(check_auth_gate(sample))

    site_checks.append(check_http_status_codes(base_url))

    return llms_urls, site_checks


def check_llms_txt_valid(text: str) -> dict:
    has_h1 = bool(re.match(r'^# ', text))
    has_blockquote = bool(re.search(r'^> ', text, re.MULTILINE))
    has_links = bool(re.search(r'\[[^\]]+\]\(https?://[^)]+\)', text))
    if has_h1 and has_blockquote and has_links:
        return {"id": "llms-txt-valid", "status": "PASS", "detail": "H1 + blockquote + markdown links"}
    if has_links:
        missing = []
        if not has_h1:
            missing.append("H1 title")
        if not has_blockquote:
            missing.append("blockquote summary")
        return {"id": "llms-txt-valid", "status": "WARN", "detail": f"missing: {', '.join(missing)}"}
    return {"id": "llms-txt-valid", "status": "FAIL", "detail": "no parseable markdown links found"}


def check_llms_txt_links_resolve(urls: list[str]) -> dict:
    if not urls:
        return {"id": "llms-txt-links-resolve", "status": "NA", "detail": "no URLs to check"}
    broken = check_broken_links_batch(urls)
    resolved = len(urls) - len(broken)
    total = len(urls)
    pct = resolved / total
    if pct >= 0.90:
        return {"id": "llms-txt-links-resolve", "status": "PASS", "detail": f"{resolved}/{total} links resolve"}
    if pct >= 0.80:
        return {"id": "llms-txt-links-resolve", "status": "WARN",
                "detail": f"{resolved}/{total} links resolve ({pct:.0%})"}
    return {"id": "llms-txt-links-resolve", "status": "FAIL",
            "detail": f"only {resolved}/{total} links resolve ({pct:.0%})"}


def check_llms_txt_links_markdown(urls: list[str]) -> dict:
    if not urls:
        return {"id": "llms-txt-links-markdown", "status": "NA", "detail": "no URLs to check"}

    if any(u.endswith(".md") for u in urls):
        return {"id": "llms-txt-links-markdown", "status": "PASS", "detail": "llms.txt links use .md URLs"}

    def has_md(url: str) -> bool:
        try:
            r = requests.get(url.rstrip("/") + ".md", timeout=10, stream=True)
            return r.status_code == 200
        except requests.RequestException:
            return False

    with ThreadPoolExecutor(max_workers=min(10, len(urls))) as pool:
        futures = {pool.submit(has_md, u): u for u in urls}
        md_count = sum(1 for f in as_completed(futures) if f.result())

    total = len(urls)
    if md_count == 0:
        return {"id": "llms-txt-links-markdown", "status": "FAIL",
                "detail": "links use HTML URLs, no .md variants found"}
    return {"id": "llms-txt-links-markdown", "status": "WARN",
            "detail": f"links use HTML URLs; .md variants available for {md_count}/{total} pages — update llms.txt"}


def check_cache_header_hygiene(resp: requests.Response) -> dict:
    cache_control = resp.headers.get("Cache-Control", "")
    etag = resp.headers.get("ETag")
    last_modified = resp.headers.get("Last-Modified")

    max_age_m = re.search(r'max-age=(\d+)', cache_control)
    max_age = int(max_age_m.group(1)) if max_age_m else None

    if not cache_control and not etag and not last_modified:
        return {"id": "cache-header-hygiene", "status": "FAIL",
                "detail": "no cache headers — CDN/agent caching undefined"}

    if max_age is not None:
        if max_age <= 3600:
            return {"id": "cache-header-hygiene", "status": "PASS", "detail": f"max-age={max_age}s"}
        if max_age <= 86400:
            return {"id": "cache-header-hygiene", "status": "WARN",
                    "detail": f"max-age={max_age}s (1–24h, may delay updates to agents)"}
        return {"id": "cache-header-hygiene", "status": "FAIL",
                "detail": f"max-age={max_age}s (>24h, too aggressive)"}

    if etag or last_modified:
        return {"id": "cache-header-hygiene", "status": "PASS",
                "detail": "conditional revalidation via ETag/Last-Modified"}

    return {"id": "cache-header-hygiene", "status": "WARN",
            "detail": f"Cache-Control: {cache_control or 'unset'}"}


def coverage_exclude_prefixes() -> tuple[str, ...]:
    raw = os.environ.get("LLMS_COVERAGE_EXCLUDE")
    if raw is None:
        return DEFAULT_COVERAGE_EXCLUDE_PREFIXES
    return tuple(p.strip() for p in raw.split(",") if p.strip())


def _coverage_key(url: str) -> str:
    """Normalise for llms.txt/sitemap comparison: drop trailing slash and .md, ignore case."""
    u = url.split("#", 1)[0].rstrip("/")
    if u.endswith(".md"):
        u = u[:-3]
    return u.lower()


def check_llms_txt_coverage(base_url: str, llms_urls: list[str],
                            sitemap_urls: list[str] | None = None,
                            exclude_prefixes: tuple[str, ...] | None = None) -> dict:
    if sitemap_urls is None:
        sitemap_urls = fetch_sitemap_urls(base_url)
    if not sitemap_urls:
        return {"id": "llms-txt-coverage", "status": "NA", "detail": "no sitemap.xml to compare against"}
    if exclude_prefixes is None:
        exclude_prefixes = coverage_exclude_prefixes()

    doc_urls = {u for u in sitemap_urls if u.startswith(base_url) and _is_doc_url(u)}
    excluded = {u for u in doc_urls if urlparse(u).path.startswith(exclude_prefixes)}
    doc_keys = {_coverage_key(u) for u in doc_urls - excluded}
    if not doc_keys:
        return {"id": "llms-txt-coverage", "status": "NA", "detail": "no doc URLs found in sitemap"}

    covered = len(doc_keys & {_coverage_key(u) for u in llms_urls})
    total = len(doc_keys)
    pct = covered / total
    detail = f"{pct:.0%} ({covered}/{total} sitemap pages"
    detail += f", {len(excluded)} intentionally excluded)" if excluded else ")"
    if pct >= 0.95:
        return {"id": "llms-txt-coverage", "status": "PASS", "detail": detail}
    if pct >= 0.80:
        return {"id": "llms-txt-coverage", "status": "WARN", "detail": detail}
    return {"id": "llms-txt-coverage", "status": "FAIL", "detail": detail}


def check_auth_gate(sample_urls: list[str]) -> dict:
    gated = 0
    for url in sample_urls:
        try:
            resp = requests.get(url, timeout=REQUEST_TIMEOUT, allow_redirects=True,
                                headers={"User-Agent": "docs-agent-score/1.0"})
            if resp.status_code in (401, 403):
                gated += 1
            elif SSO_PATTERNS.search(resp.url):
                gated += 1
            elif 'type="password"' in resp.text[:5_000].lower():
                gated += 1
        except requests.RequestException:
            pass
    total = len(sample_urls)
    if gated == 0:
        return {"id": "auth-gate", "status": "PASS", "detail": f"no auth gates on {total} sampled pages"}
    if gated < total * 0.5:
        return {"id": "auth-gate", "status": "WARN",
                "detail": f"{gated}/{total} sampled pages appear auth-gated"}
    return {"id": "auth-gate", "status": "FAIL",
            "detail": f"{gated}/{total} sampled pages auth-gated — invisible to agents"}


def check_http_status_codes(base_url: str) -> dict:
    test_paths = [
        "/this-page-does-not-exist-xyz123abc",
        "/docs-agent-score-404-verify-def",
        "/nonexistent-check-abc456xyz",
    ]
    soft_404s = 0
    probed = 0
    for path in test_paths:
        url = base_url.rstrip("/") + path
        try:
            resp = requests.get(url, timeout=REQUEST_TIMEOUT, allow_redirects=True,
                                headers={"User-Agent": "docs-agent-score/1.0"})
            probed += 1
            if 200 <= resp.status_code < 300:
                soft_404s += 1
        except requests.RequestException:
            pass
    if probed == 0:
        return {"id": "http-status-codes", "status": "NA", "detail": "could not probe non-existent URLs"}
    if soft_404s == 0:
        return {"id": "http-status-codes", "status": "PASS",
                "detail": "non-existent URLs return proper 4xx"}
    return {"id": "http-status-codes", "status": "FAIL",
            "detail": f"soft 404: {soft_404s}/{probed} non-existent URLs return 2xx (agents trust wrong content)"}


def check_llms_full_txt(base_url: str) -> dict:
    url = urljoin(base_url, "/llms-full.txt")
    try:
        resp = requests.get(url, timeout=REQUEST_TIMEOUT)
        if resp.status_code == 200 and resp.text:
            return {"id": "llms-full-txt", "status": "PASS", "detail": f"{len(resp.text)} chars"}
        return {"id": "llms-full-txt", "status": "WARN", "detail": "not found"}
    except requests.RequestException:
        return {"id": "llms-full-txt", "status": "WARN", "detail": "not found"}


def fetch_robots(base_url: str) -> RobotFileParser | None:
    rfp = RobotFileParser()
    rfp.set_url(urljoin(base_url, "/robots.txt"))
    try:
        rfp.read()
        return rfp
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Browserless: one call returns raw HTML + all DOM signals
# ---------------------------------------------------------------------------

FUNCTION_CODE = """
export default async ({ page, context }) => {
  await page.goto(context.url, { waitUntil: "networkidle2", timeout: 30000 });

  const rawHtml = await page.evaluate(() =>
    fetch(window.location.href, { headers: { "User-Agent": "docs-agent-score/1.0" } })
      .then(r => r.text())
      .catch(() => "")
  );

  const data = await page.evaluate(() => {
    const text = document.body.innerText;
    const h1Count = document.querySelectorAll("h1").length;
    const headings = Array.from(document.querySelectorAll("h1,h2,h3,h4,h5,h6")).map(h => h.tagName);

    const metaDescEl = document.querySelector('meta[name="description"]');
    const metaDesc = metaDescEl ? metaDescEl.getAttribute("content") : null;

    const jsonLd = document.querySelectorAll('script[type="application/ld+json"]').length;

    const metaRobotsEl = document.querySelector('meta[name="robots"], meta[name="ROBOTS"]');
    const metaRobots = metaRobotsEl ? metaRobotsEl.getAttribute("content") : null;

    const canonicalEl = document.querySelector('link[rel="canonical"]');
    const canonical = canonicalEl ? canonicalEl.getAttribute("href") : null;

    const allCode = document.querySelectorAll("pre code");
    const taggedCode = Array.from(allCode).filter(el => {
      const cls = (el.className || '') + ' ' + (el.closest('pre')?.className || '');
      return /language-\\w|hljs\\b|prism-code/.test(cls);
    });
    const codeBlocks = { total: allCode.length, tagged: taggedCode.length };

    const mainEl = document.querySelector("main, article, [role='main']");
    const mainText = mainEl ? mainEl.innerText : null;

    const allImgs = document.querySelectorAll("img");
    // Only a missing alt attribute is an error; alt="" is the WCAG pattern for decorative images.
    const imgsWithoutAlt = Array.from(allImgs).filter(img => !img.hasAttribute("alt")).length;
    const imgsEmptyAlt = Array.from(allImgs).filter(
      img => img.hasAttribute("alt") && img.getAttribute("alt").trim() === ""
    ).length;
    const imageAlt = { total: allImgs.length, withoutAlt: imgsWithoutAlt, emptyAlt: imgsEmptyAlt };

    const allTables = document.querySelectorAll("table");
    const tablesWithoutTh = Array.from(allTables).filter(t => !t.querySelector("th")).length;
    const tableHeaders = { total: allTables.length, withoutTh: tablesWithoutTh };

    const origin = window.location.origin;
    const internalLinks = Array.from(new Set(
      Array.from(document.querySelectorAll("a[href]"))
        .map(a => a.href)
        .filter(href =>
          href.startsWith(origin) &&
          !href.includes("#") &&
          !href.match(/\\.(pdf|zip|png|jpg|svg|gif)$/)
        )
    ));

    // llms.txt directive: body text (excluding nav/header/footer) mentions llms.txt
    const llmsTxtDirective = (() => {
      const tmp = document.createElement("div");
      tmp.innerHTML = document.body.innerHTML;
      tmp.querySelectorAll("nav, header, footer, script, style").forEach(el => el.remove());
      return /llms\\.txt/i.test(tmp.textContent || "");
    })();

    // Meta refresh detection (agents don't follow these)
    const metaRefresh = !!document.querySelector(
      'meta[http-equiv="refresh"], meta[http-equiv="REFRESH"]'
    );

    // Final URL after any client-side navigation
    const finalUrl = window.location.href;

    // Tabbed content (tab panels serialise into huge blobs for agents)
    const tabPanels = document.querySelectorAll('[role="tabpanel"]');
    const hasTabbed = document.querySelectorAll('[role="tablist"]').length > 0 || tabPanels.length > 0;
    const tabbedContentSize = Array.from(tabPanels).reduce(
      (s, el) => s + (el.textContent || "").length, 0
    );

    return {
      text, h1Count, headings, metaDesc, jsonLd,
      metaRobots, canonical, codeBlocks, mainText,
      imageAlt, tableHeaders, internalLinks,
      llmsTxtDirective, metaRefresh, finalUrl, hasTabbed, tabbedContentSize,
    };
  });

  const axTree = await (async () => {
    try {
      const client = await page.createCDPSession();
      const { nodes } = await client.send('Accessibility.getFullAXTree');
      await client.detach();
      let unlabelledLinks = 0, unlabelledButtons = 0;
      for (const node of nodes) {
        const role = node.role?.value;
        const name = (node.name?.value || '').trim();
        if (role === 'link' && !name) unlabelledLinks++;
        if (role === 'button' && !name) unlabelledButtons++;
      }
      return { nodeCount: nodes.length, unlabelledLinks, unlabelledButtons };
    } catch(e) {
      return { nodeCount: 0, unlabelledLinks: 0, unlabelledButtons: 0 };
    }
  })();

  return {
    data: { ...data, rawHtml, axTree },
    type: "application/json",
  };
};
"""


def _is_retryable(exc: requests.exceptions.RequestException) -> bool:
    if isinstance(exc, (requests.exceptions.Timeout, requests.exceptions.ConnectionError)):
        return True
    status = getattr(exc.response, "status_code", None)
    return status == 429 or (status is not None and status >= 500)


def _retry_wait(exc: requests.exceptions.RequestException, attempt: int) -> float:
    retry_after = exc.response.headers.get("Retry-After") if exc.response is not None else None
    if retry_after and retry_after.isdigit():
        return min(float(retry_after), FETCH_RETRY_MAX_WAIT)
    return min(FETCH_RETRY_BACKOFF * (2 ** attempt), FETCH_RETRY_MAX_WAIT)


def fetch_page(url: str) -> dict:
    attempt = 0
    while True:
        try:
            resp = requests.post(
                f"{BROWSERLESS_BASE}/function",
                params={"token": BROWSERLESS_TOKEN},
                json={"code": FUNCTION_CODE, "context": {"url": url}},
                timeout=FUNCTION_TIMEOUT,
            )
            resp.raise_for_status()
            break
        except requests.exceptions.RequestException as e:
            if attempt < FETCH_RETRIES and _is_retryable(e):
                time.sleep(_retry_wait(e, attempt))
                attempt += 1
                continue
            raise RuntimeError(_redact_token(str(e))) from None
    body = resp.json()
    return body.get("data", body)


def non_html_reason(url: str) -> str | None:
    """Return why `url` isn't an HTML doc page (file suffix or Content-Type), else None."""
    path = urlparse(url).path.lower()
    if path.endswith(NON_HTML_SUFFIXES):
        return f"non-HTML file ({path.rsplit('.', 1)[-1]})"
    try:
        resp = requests.head(url, timeout=REQUEST_TIMEOUT, allow_redirects=True,
                             headers={"User-Agent": "docs-agent-score/1.0"})
    except requests.RequestException:
        return None  # let the Browserless fetch surface real errors
    ctype = resp.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
    if resp.status_code < 400 and ctype and ctype not in ("text/html", "application/xhtml+xml"):
        return f"Content-Type {ctype}"
    return None


def _redact_token(text: str) -> str:
    if BROWSERLESS_TOKEN:
        text = text.replace(BROWSERLESS_TOKEN, "***REDACTED***")
    return re.sub(r"token=[^&\s]+", "token=***REDACTED***", text)


# ---------------------------------------------------------------------------
# Per-page checks
# ---------------------------------------------------------------------------

def check_noindex(meta_robots: str | None, url: str, robots: RobotFileParser | None) -> dict:
    if meta_robots:
        content = meta_robots.lower()
        if "noindex" in content:
            return {"id": "noindex", "status": "FAIL", "detail": f"meta robots: {meta_robots}"}
        if "nofollow" in content:
            return {"id": "noindex", "status": "WARN", "detail": f"meta robots nofollow: {meta_robots}"}
    if robots and not robots.can_fetch("*", url):
        return {"id": "noindex", "status": "WARN", "detail": "disallowed by robots.txt"}
    return {"id": "noindex", "status": "PASS", "detail": "indexable"}


def check_empty_shell(raw_html: str, rendered_text: str) -> dict:
    raw_len = len(re.sub(r"<[^>]+>", "", raw_html))
    rendered_len = len(rendered_text or "")
    if rendered_len == 0:
        return {"id": "empty-shell", "status": "FAIL", "detail": "rendered text is empty"}
    ratio = raw_len / rendered_len
    if ratio < 0.2:
        return {"id": "empty-shell", "status": "FAIL",
                "detail": f"raw/rendered ratio {ratio:.2f} — likely CSR empty shell"}
    if ratio < 0.6:
        return {"id": "empty-shell", "status": "WARN",
                "detail": f"raw/rendered ratio {ratio:.2f} — partial CSR gap"}
    return {"id": "empty-shell", "status": "PASS", "detail": f"raw/rendered ratio {ratio:.2f}"}


def check_markdown_variant(url: str) -> tuple[dict, str]:
    md_url = url.rstrip("/") + ".md"
    try:
        resp = requests.get(md_url, timeout=REQUEST_TIMEOUT)
        if resp.status_code == 200 and resp.text:
            return {"id": "markdown-availability", "status": "PASS", "detail": md_url}, resp.text
        return {"id": "markdown-availability", "status": "WARN",
                "detail": f"no .md at {md_url}"}, ""
    except requests.RequestException:
        return {"id": "markdown-availability", "status": "WARN",
                "detail": f"no .md at {md_url}"}, ""


def check_page_size(rendered_text: str) -> dict:
    size = len(rendered_text or "")
    if size > AGENT_LIMITS["claude_code"]:
        return {"id": "page-size", "status": "FAIL",
                "detail": f"{size} chars exceeds Claude Code 100k limit"}
    if size > AGENT_LIMITS["mcp_fetch_reference"]:
        return {"id": "page-size", "status": "WARN",
                "detail": f"{size} chars exceeds MCP fetch reference 5k limit"}
    return {"id": "page-size", "status": "PASS", "detail": f"{size} chars"}


def check_headings(h1_count: int, headings: list[str]) -> dict:
    if h1_count == 0:
        return {"id": "heading-hierarchy", "status": "FAIL", "detail": "no H1 found"}
    if h1_count > 1:
        return {"id": "heading-hierarchy", "status": "WARN", "detail": f"{h1_count} H1s found"}
    return {"id": "heading-hierarchy", "status": "PASS", "detail": "single H1, ok nesting"}


def check_meta_description(meta_desc: str | None) -> dict:
    if not meta_desc:
        return {"id": "meta-description", "status": "FAIL", "detail": "missing"}
    if len(meta_desc) < 50:
        return {"id": "meta-description", "status": "WARN", "detail": f"{len(meta_desc)} chars (short)"}
    return {"id": "meta-description", "status": "PASS", "detail": f"{len(meta_desc)} chars"}


def check_json_ld(count: int) -> dict:
    if not count:
        return {"id": "json-ld", "status": "WARN", "detail": "no JSON-LD found"}
    return {"id": "json-ld", "status": "PASS", "detail": f"{count} JSON-LD block(s)"}


def check_canonical(canonical_href: str | None, page_url: str, final_url: str | None = None) -> dict:
    if not canonical_href:
        return {"id": "canonical", "status": "WARN", "detail": "missing <link rel='canonical'>"}
    norm = lambda u: u.split("#", 1)[0].rstrip("/")
    # A redirect (e.g. /open-api -> /open-api/overview) whose target is canonical is fine.
    if norm(canonical_href) not in {norm(page_url), norm(final_url or page_url)}:
        return {"id": "canonical", "status": "FAIL",
                "detail": f"points to {canonical_href} (declares this a duplicate)"}
    return {"id": "canonical", "status": "PASS", "detail": canonical_href}


def check_code_blocks(code_blocks: dict) -> dict:
    total = code_blocks.get("total", 0)
    tagged = code_blocks.get("tagged", 0)
    if total == 0:
        return {"id": "code-block-lang", "status": "NA", "detail": "no code blocks"}
    if tagged == 0:
        return {"id": "code-block-lang", "status": "FAIL",
                "detail": f"0/{total} code blocks have language tags"}
    if tagged < total:
        return {"id": "code-block-lang", "status": "WARN",
                "detail": f"{tagged}/{total} code blocks have language tags"}
    return {"id": "code-block-lang", "status": "PASS", "detail": f"all {total} code blocks tagged"}


def check_content_depth(text: str) -> dict:
    word_count = len((text or "").split())
    if word_count < 30:
        return {"id": "content-depth", "status": "FAIL", "detail": f"{word_count} words (too thin)"}
    if word_count < 100:
        return {"id": "content-depth", "status": "WARN", "detail": f"{word_count} words (shallow)"}
    return {"id": "content-depth", "status": "PASS", "detail": f"{word_count} words"}


def check_nav_noise(main_text: str | None, body_text: str) -> dict:
    body_len = len(body_text or "")
    if not main_text:
        return {"id": "nav-noise", "status": "WARN",
                "detail": "no <main> or <article> semantic landmark"}
    if body_len == 0:
        return {"id": "nav-noise", "status": "FAIL", "detail": "empty body"}
    ratio = len(main_text) / body_len
    if ratio < 0.2:
        return {"id": "nav-noise", "status": "WARN",
                "detail": f"main content is {ratio:.0%} of body — high nav noise"}
    return {"id": "nav-noise", "status": "PASS", "detail": f"main content is {ratio:.0%} of body"}


def check_image_alt(image_alt: dict) -> dict:
    """Only images with no alt attribute count as missing; alt="" marks decorative images."""
    total = image_alt.get("total", 0)
    without_alt = image_alt.get("withoutAlt", 0)
    empty_alt = image_alt.get("emptyAlt", 0)
    if total == 0:
        return {"id": "image-alt", "status": "NA", "detail": "no images"}
    decorative = f" ({empty_alt} decorative, alt=\"\")" if empty_alt else ""
    if without_alt == 0:
        return {"id": "image-alt", "status": "PASS",
                "detail": f"all {total} images have an alt attribute{decorative}"}
    ratio = without_alt / total
    status = "FAIL" if ratio > 0.5 else "WARN"
    return {"id": "image-alt", "status": status,
            "detail": f"{without_alt}/{total} images missing alt attribute{decorative}"}


def check_table_headers(table_headers: dict) -> dict:
    total = table_headers.get("total", 0)
    without_th = table_headers.get("withoutTh", 0)
    if total == 0:
        return {"id": "table-headers", "status": "NA", "detail": "no tables"}
    if without_th == 0:
        return {"id": "table-headers", "status": "PASS", "detail": f"all {total} tables have headers"}
    return {"id": "table-headers", "status": "WARN",
            "detail": f"{without_th}/{total} tables missing <th> headers"}


def check_llms_txt_directive_html(has_directive: bool) -> dict:
    if has_directive:
        return {"id": "llms-txt-directive", "status": "PASS", "detail": "page body references llms.txt"}
    return {"id": "llms-txt-directive", "status": "WARN",
            "detail": "no llms.txt reference in body — agents landing here can't discover the index"}


def check_redirect_behavior(raw_html: str, meta_refresh: bool, final_url: str, requested_url: str) -> dict:
    if meta_refresh or re.search(r'<meta\s[^>]*http-equiv=["\']refresh["\']', raw_html, re.I):
        return {"id": "redirect-behavior", "status": "FAIL",
                "detail": "meta refresh redirect — agents don't follow these"}
    req_host = urlparse(requested_url).netloc
    fin_host = urlparse(final_url).netloc if final_url else req_host
    if req_host and fin_host and req_host.lower() != fin_host.lower():
        return {"id": "redirect-behavior", "status": "WARN",
                "detail": f"cross-host redirect: {req_host} → {fin_host}"}
    return {"id": "redirect-behavior", "status": "PASS", "detail": "no redirect issues"}


def check_tabbed_content(has_tabbed: bool, tabbed_size: int) -> dict:
    if not has_tabbed:
        return {"id": "tabbed-content", "status": "NA", "detail": "no tabbed content detected"}
    if tabbed_size > 100_000:
        return {"id": "tabbed-content", "status": "FAIL",
                "detail": f"tab panels serialize to ~{tabbed_size // 1000}k chars — likely truncated by agents"}
    if tabbed_size > 50_000:
        return {"id": "tabbed-content", "status": "WARN",
                "detail": f"tab panels serialize to ~{tabbed_size // 1000}k chars"}
    return {"id": "tabbed-content", "status": "PASS",
            "detail": f"tab panels ~{tabbed_size // 1000}k chars" if tabbed_size else "tabbed content present, small"}


def check_code_fence_validity(markdown_text: str) -> dict:
    if not markdown_text:
        return {"id": "code-fence-validity", "status": "NA", "detail": "no markdown available"}
    open_fence: tuple[str, int] | None = None
    for line in markdown_text.splitlines():
        stripped = line.strip()
        if open_fence is None:
            m = re.match(r'^(`{3,}|~{3,})', stripped)
            if m:
                fence = m.group(1)
                open_fence = (fence[0], len(fence))
        else:
            char, length = open_fence
            if re.match(rf'^{re.escape(char)}{{{length},}}\s*$', stripped):
                open_fence = None
    if open_fence:
        return {"id": "code-fence-validity", "status": "FAIL",
                "detail": "unclosed code fence — everything after it reads as code to agents"}
    return {"id": "code-fence-validity", "status": "PASS", "detail": "all code fences properly closed"}


def check_llms_txt_directive_md(markdown_text: str) -> dict:
    if not markdown_text:
        return {"id": "llms-txt-directive-md", "status": "NA", "detail": "no markdown available"}
    if re.search(r'llms\.txt', markdown_text[:3_000], re.I):
        return {"id": "llms-txt-directive-md", "status": "PASS",
                "detail": "markdown references llms.txt near top"}
    return {"id": "llms-txt-directive-md", "status": "WARN",
            "detail": "markdown has no llms.txt reference — agents fetching .md can't discover the index"}


def check_axtree_unlabelled(ax_tree: dict) -> dict:
    node_count = ax_tree.get("nodeCount", 0)
    if node_count == 0:
        return {"id": "axtree-unlabelled", "status": "NA", "detail": "AXTree unavailable"}
    unlabelled_links = ax_tree.get("unlabelledLinks", 0)
    unlabelled_buttons = ax_tree.get("unlabelledButtons", 0)
    total = unlabelled_links + unlabelled_buttons
    if total == 0:
        return {"id": "axtree-unlabelled", "status": "PASS",
                "detail": f"all interactive elements labelled ({node_count} AXTree nodes)"}
    status = "WARN" if total <= 3 else "FAIL"
    return {"id": "axtree-unlabelled", "status": status,
            "detail": f"{total} unlabelled interactive element(s) — {unlabelled_links} link(s), {unlabelled_buttons} button(s) have no accessible name in the AXTree"}


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

STATUS_POINTS: dict[str, float | None] = {"PASS": 1.0, "WARN": 0.5, "FAIL": 0.0, "NA": None}
FOUNDATIONAL_CHECKS = {"empty-shell", "llms-txt-exists", "noindex"}


def score_page(checks: list[dict]) -> int:
    applicable = [c for c in checks if STATUS_POINTS[c["status"]] is not None]
    if not applicable:
        return 0
    total = sum(STATUS_POINTS[c["status"]] for c in applicable)  # type: ignore[arg-type]
    raw_score = round((total / len(applicable)) * 100)
    for c in applicable:
        if c["id"] in FOUNDATIONAL_CHECKS and c["status"] == "FAIL":
            raw_score = min(raw_score, 40)
    return raw_score


# ---------------------------------------------------------------------------
# Per-page worker (runs concurrently)
# ---------------------------------------------------------------------------

def score_url(url: str, site_checks: list[dict], robots: RobotFileParser | None) -> tuple[str, dict, list[str]]:
    """Returns (url, page_result, internal_links). Broken-links check added post-scan.

    Non-HTML entries (e.g. openapi.json) return {"skipped": reason} and are left out of scoring.
    """
    reason = non_html_reason(url)
    if reason:
        return url, {"skipped": reason}, []
    try:
        page_data = fetch_page(url)
    except Exception as e:
        return url, {"score": 0, "checks": [{"id": "fetch", "status": "FAIL", "detail": str(e)}]}, []

    md_check, md_text = check_markdown_variant(url)

    checks = list(site_checks) + [
        check_noindex(page_data.get("metaRobots"), url, robots),
        check_empty_shell(page_data.get("rawHtml", ""), page_data.get("text", "")),
        md_check,
        check_page_size(page_data.get("text", "")),
        check_headings(page_data.get("h1Count", 0), page_data.get("headings", [])),
        check_meta_description(page_data.get("metaDesc")),
        check_json_ld(page_data.get("jsonLd", 0)),
        check_canonical(page_data.get("canonical"), url, page_data.get("finalUrl")),
        check_code_blocks(page_data.get("codeBlocks", {})),
        check_content_depth(page_data.get("text", "")),
        check_nav_noise(page_data.get("mainText"), page_data.get("text", "")),
        check_image_alt(page_data.get("imageAlt", {})),
        check_table_headers(page_data.get("tableHeaders", {})),
        check_llms_txt_directive_html(page_data.get("llmsTxtDirective", False)),
        check_redirect_behavior(
            page_data.get("rawHtml", ""),
            page_data.get("metaRefresh", False),
            page_data.get("finalUrl", url),
            url,
        ),
        check_tabbed_content(page_data.get("hasTabbed", False), page_data.get("tabbedContentSize", 0)),
        check_code_fence_validity(md_text),
        check_llms_txt_directive_md(md_text),
        check_axtree_unlabelled(page_data.get("axTree", {})),
    ]
    internal_links = page_data.get("internalLinks", [])
    return url, {"score": score_page(checks), "checks": checks}, internal_links


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------

def run_single(url: str) -> dict:
    """Score one page without site-level checks or URL discovery."""
    if not BROWSERLESS_TOKEN:
        print("ERROR: BROWSERLESS_TOKEN not set", file=sys.stderr)
        sys.exit(1)

    base_url = f"{urlparse(url).scheme}://{urlparse(url).netloc}"
    robots = fetch_robots(base_url)
    print(f"Scoring single page: {url}")

    url, page, links = score_url(url, [], robots)
    if "skipped" in page:
        print(f"Skipped: {page['skipped']}")
        return {"generated_at": datetime.now(timezone.utc).isoformat(), "base_url": base_url,
                "overall_score": None, "pages": {}, "skipped": {url: page["skipped"]}}

    broken_urls = check_broken_links_batch(links) if links else set()
    if links:
        page_broken = [l for l in links if l in broken_urls]
        if page_broken:
            preview = ", ".join(page_broken[:3])
            suffix = f" (+{len(page_broken) - 3} more)" if len(page_broken) > 3 else ""
            bl_check = {"id": "broken-links", "status": "FAIL",
                        "detail": f"{len(page_broken)} broken: {preview}{suffix}"}
        else:
            bl_check = {"id": "broken-links", "status": "PASS",
                        "detail": f"all {len(links)} links ok"}
    else:
        bl_check = {"id": "broken-links", "status": "NA", "detail": "no internal links"}

    page["checks"].append(bl_check)
    page["score"] = score_page(page["checks"])

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "base_url": base_url,
        "overall_score": page["score"],
        "pages": {url: page},
    }


def run(base_url: str) -> dict:
    if not BROWSERLESS_TOKEN:
        print("ERROR: BROWSERLESS_TOKEN not set", file=sys.stderr)
        sys.exit(1)

    urls, site_checks = collect_site_checks(base_url)
    if not urls:
        print("ERROR: could not discover URLs from llms.txt or sitemap.xml", file=sys.stderr)
        sys.exit(1)

    llms_full = next((c for c in site_checks if c["id"] == "llms-full-txt"), None)
    robots = fetch_robots(base_url)
    print(f"Discovered {len(urls)} URLs")
    if llms_full:
        print(f"llms-full.txt: {llms_full['status']} | robots.txt: {'loaded' if robots else 'unavailable'}")

    raw_results: list[tuple[str, dict, list[str]]] = []
    skipped: dict[str, str] = {}
    completed = 0

    with ThreadPoolExecutor(max_workers=CONCURRENT_WORKERS) as pool:
        futures = {pool.submit(score_url, url, site_checks, robots): url for url in urls}
        for future in as_completed(futures):
            url, result, links = future.result()
            completed += 1
            if "skipped" in result:
                skipped[url] = result["skipped"]
                print(f"  [{completed}/{len(urls)}] {url} — skipped ({result['skipped']})")
                continue
            raw_results.append((url, result, links))
            print(f"  [{completed}/{len(urls)}] {url} — {result['score']}/100")

    page_link_map: dict[str, list[str]] = {url: links for url, _, links in raw_results}
    all_unique_links = list({link for links in page_link_map.values() for link in links})
    print(f"\nChecking {len(all_unique_links)} unique internal links for broken URLs...")
    broken_urls = check_broken_links_batch(all_unique_links)
    if broken_urls:
        print(f"  Found {len(broken_urls)} broken links")

    pages: dict[str, dict] = {}
    for url, page, _ in raw_results:
        page_broken = [l for l in page_link_map.get(url, []) if l in broken_urls]
        page_links = page_link_map.get(url, [])

        if not page_links:
            bl_check = {"id": "broken-links", "status": "NA", "detail": "no internal links"}
        elif page_broken:
            preview = ", ".join(page_broken[:3])
            suffix = f" (+{len(page_broken) - 3} more)" if len(page_broken) > 3 else ""
            bl_check = {"id": "broken-links", "status": "FAIL",
                        "detail": f"{len(page_broken)} broken: {preview}{suffix}"}
        else:
            bl_check = {"id": "broken-links", "status": "PASS",
                        "detail": f"all {len(page_links)} links ok"}

        page["checks"].append(bl_check)
        page["score"] = score_page(page["checks"])
        pages[url] = page

    overall = round(sum(p["score"] for p in pages.values()) / max(len(pages), 1))
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "base_url": base_url,
        "overall_score": overall,
        "pages": pages,
        "skipped": skipped,
    }


def diff_runs(current: dict, previous: dict | None) -> list[str]:
    if not previous:
        return ["No previous run to diff against."]
    notes = []
    prev_pages = previous.get("pages", {})
    for url, page in current["pages"].items():
        prev = prev_pages.get(url)
        if prev and page["score"] < prev["score"]:
            notes.append(f"REGRESSION: {url} dropped {prev['score']} -> {page['score']}")
        elif not prev:
            notes.append(f"NEW PAGE: {url} scored {page['score']}")
    delta = current["overall_score"] - previous.get("overall_score", 0)
    notes.insert(0, f"Overall score: {previous.get('overall_score', '?')} -> {current['overall_score']} ({delta:+d})")
    return notes


def main():
    today = datetime.now().strftime("%Y-%m-%d")
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default=None,
                        help="Docs site root to scan, e.g. https://docs.example.com")
    parser.add_argument("--url", default=None,
                        help="Score a single page URL (skips site-level checks and URL discovery)")
    parser.add_argument("--out", default=f"results/{today}.json")
    parser.add_argument("--prev", default="results/latest.json")
    args = parser.parse_args()
    if not args.url and not args.base_url:
        parser.error("pass --base-url to scan a site, or --url to score a single page")

    # Read the previous run first: writing latest.json below would otherwise
    # overwrite the default --prev file and the diff would compare a run to itself.
    previous = None
    if args.prev and os.path.exists(args.prev):
        with open(args.prev) as f:
            previous = json.load(f)

    if args.url:
        result = run_single(args.url)
        if not result["pages"]:
            return  # non-HTML URL, nothing scored
    else:
        result = run(args.base_url)

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w") as f:
        json.dump(result, f, indent=2)

    # Always keep results/latest.json in sync
    latest = os.path.join(os.path.dirname(args.out), "latest.json")
    with open(latest, "w") as f:
        json.dump(result, f, indent=2)

    print("\n=== Agent Readability Score ===")
    print(f"Overall: {result['overall_score']}/100")
    for note in diff_runs(result, previous):
        print(f" - {note}")

    print("\n=== Per-page detail ===")
    for url, page in result["pages"].items():
        print(f"\n{url} -- {page['score']}/100")
        for c in page["checks"]:
            print(f"  [{c['status']}] {c['id']}: {c['detail']}")


if __name__ == "__main__":
    main()
