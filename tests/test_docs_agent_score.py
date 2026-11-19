"""Fixture tests for docs_agent_score checks. Run: python -m unittest discover tests"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import docs_agent_score as das  # noqa: E402

BASE = "https://docs.example.com"


def _resp(status=200, headers=None):
    r = requests.Response()
    r.status_code = status
    r.headers.update(headers or {})
    return r


class ImageAltTests(unittest.TestCase):
    def test_empty_alt_is_decorative_not_missing(self):
        # /examples: 200 images, 148 decorative filter-chip icons with alt=""
        c = das.check_image_alt({"total": 200, "withoutAlt": 0, "emptyAlt": 148})
        self.assertEqual(c["status"], "PASS")
        self.assertIn("148 decorative", c["detail"])

    def test_missing_attribute_still_flagged(self):
        self.assertEqual(das.check_image_alt({"total": 10, "withoutAlt": 6})["status"], "FAIL")
        self.assertEqual(das.check_image_alt({"total": 10, "withoutAlt": 2, "emptyAlt": 3})["status"], "WARN")

    def test_js_counts_only_missing_attribute(self):
        self.assertIn('!img.hasAttribute("alt")', das.FUNCTION_CODE)


class CanonicalTests(unittest.TestCase):
    def test_redirect_target_matches_canonical(self):
        c = das.check_canonical(f"{BASE}/open-api/overview", f"{BASE}/open-api", f"{BASE}/open-api/overview")
        self.assertEqual(c["status"], "PASS")

    def test_no_redirect_mismatch_still_fails(self):
        c = das.check_canonical(f"{BASE}/other", f"{BASE}/page", f"{BASE}/page")
        self.assertEqual(c["status"], "FAIL")

    def test_final_url_optional(self):
        self.assertEqual(das.check_canonical(f"{BASE}/page/", f"{BASE}/page")["status"], "PASS")


class NonHtmlTests(unittest.TestCase):
    def test_suffix_skips_without_request(self):
        with mock.patch.object(das.requests, "head") as head:
            self.assertIsNotNone(das.non_html_reason(f"{BASE}/openapi.json"))
            self.assertIsNotNone(das.non_html_reason(f"{BASE}/openapi.yaml"))
            head.assert_not_called()

    def test_content_type(self):
        with mock.patch.object(das.requests, "head", return_value=_resp(200, {"Content-Type": "application/json"})):
            self.assertEqual(das.non_html_reason(f"{BASE}/spec"), "Content-Type application/json")
        with mock.patch.object(das.requests, "head", return_value=_resp(200, {"Content-Type": "text/html; charset=UTF-8"})):
            self.assertIsNone(das.non_html_reason(f"{BASE}/page"))

    def test_score_url_skips_without_browserless_call(self):
        with mock.patch.object(das, "fetch_page") as fp:
            url, page, links = das.score_url(f"{BASE}/openapi.json", [], None)
            fp.assert_not_called()
        self.assertIn("skipped", page)
        self.assertEqual(links, [])


class CoverageTests(unittest.TestCase):
    SITEMAP = [
        f"{BASE}/a", f"{BASE}/b/", f"{BASE}/classes/browser",
        f"{BASE}/reference/types/Foo", f"{BASE}/reference/types/Bar",
        f"{BASE}/api/enums/X", f"{BASE}/blog/post",
    ]
    EXCLUDE = ("/reference/types/", "/api/enums/")

    def test_exclusions_and_normalisation(self):
        llms = [f"{BASE}/a", f"{BASE}/b", f"{BASE}/classes/Browser"]
        c = das.check_llms_txt_coverage(BASE, llms, sitemap_urls=self.SITEMAP,
                                        exclude_prefixes=self.EXCLUDE)
        self.assertEqual(c["status"], "PASS")
        self.assertIn("3/3", c["detail"])
        self.assertIn("3 intentionally excluded", c["detail"])

    def test_no_exclusions_by_default(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(das.coverage_exclude_prefixes(), ())
            c = das.check_llms_txt_coverage(BASE, [f"{BASE}/a"], sitemap_urls=self.SITEMAP)
        self.assertEqual(c["status"], "FAIL")
        self.assertIn("1/6", c["detail"])

    def test_exclusions_configurable_via_env(self):
        with mock.patch.dict(os.environ, {"LLMS_COVERAGE_EXCLUDE": " /reference/types/ , /api/enums/ "}):
            c = das.check_llms_txt_coverage(BASE, [f"{BASE}/a", f"{BASE}/b", f"{BASE}/classes/browser"],
                                            sitemap_urls=self.SITEMAP)
        self.assertEqual(c["status"], "PASS")
        self.assertIn("3 intentionally excluded", c["detail"])

    def test_sitemap_not_truncated(self):
        xml = ('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
               + "".join(f"<url><loc>{BASE}/p{i}</loc></url>" for i in range(730)) + "</urlset>")
        r = _resp(200)
        r._content = xml.encode()
        with mock.patch.object(das.requests, "get", return_value=r):
            self.assertEqual(len(das.fetch_sitemap_urls(BASE)), 730)


class LlmsTxtSectionTests(unittest.TestCase):
    ROOT = (f"# Docs\n\n> Summary\n\n- [Quickstart]({BASE}/start.md)\n"
            f"- [Full]({BASE}/llms-full.txt)\n"
            f"- [API section]({BASE}/api/llms.txt)\n- [Broken section]({BASE}/gone/llms.txt)\n"
            f"- [External](https://other.example.com/llms.txt)\n")
    API = (f"# API\n\n- [Root]({BASE}/llms.txt)\n- [Quickstart]({BASE}/start.md)\n"
           f"- [Get]({BASE}/api/get.md)\n- [Deeper]({BASE}/api/v2/llms.txt)\n")

    def _get(self, url, **_):
        bodies = {f"{BASE}/llms.txt": self.ROOT, f"{BASE}/api/llms.txt": self.API}
        r = _resp(200 if url in bodies else 404)
        r._content = bodies.get(url, "").encode()
        return r

    def test_follows_section_files_one_level(self):
        stub = lambda *a, **k: {"id": "stub", "status": "NA", "detail": ""}  # noqa: E731
        names = ["check_llms_txt_links_resolve", "check_llms_txt_links_markdown", "check_cache_header_hygiene",
                 "check_llms_txt_coverage", "check_llms_full_txt", "check_auth_gate", "check_http_status_codes"]
        with mock.patch.object(das.requests, "get", side_effect=self._get) as get, \
                mock.patch.multiple(das, **{n: mock.Mock(side_effect=stub) for n in names}):
            urls, checks = das.collect_site_checks(BASE)
        self.assertEqual(urls, [f"{BASE}/start", f"{BASE}/api/get"])
        fetched = [c.args[0] for c in get.call_args_list]
        self.assertNotIn(f"{BASE}/api/v2/llms.txt", fetched)
        self.assertNotIn("https://other.example.com/llms.txt", fetched)
        by_id = {c["id"]: c for c in checks}
        self.assertIn("1/2 section llms.txt files", by_id["llms-txt-exists"]["detail"])
        self.assertEqual(by_id["llms-txt-sections"]["status"], "WARN")


class FetchRetryTests(unittest.TestCase):
    def setUp(self):
        self.sleep = mock.patch.object(das.time, "sleep").start()
        self.addCleanup(mock.patch.stopall)

    def _ok(self):
        r = _resp(200)
        r._content = b'{"data": {"text": "hi"}}'
        return r

    def _http_error(self, status, headers=None):
        return requests.exceptions.HTTPError(f"{status} error", response=_resp(status, headers))

    def test_timeout_retried_once_then_succeeds(self):
        with mock.patch.object(das.requests, "post",
                               side_effect=[requests.exceptions.ReadTimeout("read timed out"), self._ok()]) as post:
            self.assertEqual(das.fetch_page(f"{BASE}/x"), {"text": "hi"})
        self.assertEqual(post.call_count, 2)
        self.sleep.assert_called_once_with(das.FETCH_RETRY_BACKOFF)

    def test_429_honours_retry_after(self):
        bad = _resp(429, {"Retry-After": "7"})
        bad.raise_for_status = mock.Mock(side_effect=self._http_error(429, {"Retry-After": "7"}))
        with mock.patch.object(das.requests, "post", side_effect=[bad, self._ok()]):
            das.fetch_page(f"{BASE}/x")
        self.sleep.assert_called_once_with(7.0)

    def test_gives_up_after_one_retry(self):
        with mock.patch.object(das.requests, "post",
                               side_effect=requests.exceptions.ReadTimeout("read timed out")) as post:
            with self.assertRaises(RuntimeError):
                das.fetch_page(f"{BASE}/x")
        self.assertEqual(post.call_count, 1 + das.FETCH_RETRIES)

    def test_400_not_retried(self):
        bad = _resp(400)
        bad.raise_for_status = mock.Mock(side_effect=self._http_error(400))
        with mock.patch.object(das.requests, "post", return_value=bad) as post:
            with self.assertRaises(RuntimeError):
                das.fetch_page(f"{BASE}/x")
        self.assertEqual(post.call_count, 1)
        self.sleep.assert_not_called()


class CodeBlockRegexTests(unittest.TestCase):
    def test_js_regex_keeps_backslash_escapes(self):
        # A plain Python string turns "\b" into a backspace, so the JS never matches "hljs".
        self.assertIn(r"/language-\w|hljs\b|prism-code/", das.FUNCTION_CODE)


class MainTests(unittest.TestCase):
    def _run_main(self, argv):
        with mock.patch.object(sys, "argv", ["docs_agent_score.py", *argv]), \
                mock.patch("builtins.print"):
            das.main()

    def test_diffs_against_previous_latest_before_overwriting_it(self):
        with tempfile.TemporaryDirectory() as d:
            latest = os.path.join(d, "latest.json")
            with open(latest, "w") as f:
                json.dump({"overall_score": 90, "pages": {f"{BASE}/a": {"score": 90, "checks": []}}}, f)
            current = {"overall_score": 70, "pages": {f"{BASE}/a": {"score": 70, "checks": []}}}
            with mock.patch.object(das, "run", return_value=current), \
                    mock.patch.object(das, "diff_runs", wraps=das.diff_runs) as diff:
                self._run_main(["--base-url", BASE, "--out", os.path.join(d, "today.json"), "--prev", latest])
            self.assertEqual(diff.call_args.args[1]["overall_score"], 90)
            with open(latest) as f:
                self.assertEqual(json.load(f)["overall_score"], 70)

    def test_requires_base_url_or_url(self):
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            self._run_main([])


if __name__ == "__main__":
    unittest.main()
