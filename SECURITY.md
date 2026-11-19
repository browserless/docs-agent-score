# Security policy

## Reporting a vulnerability

Please don't open a public issue for security problems.

Report them privately through GitHub instead: go to the **Security** tab of this repository and choose **Report a vulnerability**. Include what you found, how to reproduce it, and the impact you expect.

We'll acknowledge your report, keep you updated while we investigate, and credit you in the fix if you'd like.

## Scope

This tool runs locally and sends your `BROWSERLESS_TOKEN` only to the Browserless endpoint in `BROWSERLESS_BASE`. Reports we're especially interested in:

- The token appearing in output, results files or error messages
- Requests sent to hosts other than the scanned docs site and the Browserless endpoint
- Problems processing untrusted docs content (llms.txt, sitemaps, page HTML)

For problems with the Browserless service itself rather than this tool, contact Browserless support.
