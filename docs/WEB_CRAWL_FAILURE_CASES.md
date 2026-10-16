# Public web collection failure cases

Defined before implementation, 2026-10-13. Acceptance uses the collection E2E
harness, separate backend and worker processes, real HTTP and Crawl4AI 0.9.4.

- Reject non-HTTP(S), URL credentials, sensitive query parameters, malformed
  authorities, local/private/reserved addresses, DNS answers mixing public and
  private addresses, and redirects to any such target. Pin the validated IP for
  the connection while retaining the hostname for TLS verification.
- Ignore environment proxies, cookies and browser sessions. Do not execute
  page JavaScript or fetch subresources. A fixture exception is injected by
  Python in the E2E worker only; production has no option to allow local URLs.
- Bound URL count, redirects, response bytes, output bytes and total time per
  page. Reject HTTP failures, downloads, empty bodies, login/challenge pages and
  pages whose meaningful body requires JavaScript. No automatic retry.
- Keep successful records from a multi-page task when a later page fails, but
  mark the task failed with a partial-result code. Cancellation cannot become
  success. Write each completed output atomically in its own task directory.
- Preserve Task -> Result -> immutable Evidence ownership and cross-restart
  identity. Never put raw response bodies or exception strings in logs.
- A missing/mismatched Crawl4AI dependency is an unhealthy engine, not a fake
  successful extractor. Public static HTML is the explicit initial scope;
  Chromium authentication persistence is tested separately in MediaCrawler.
