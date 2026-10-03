# MediaCrawler Upstream Full Test Baseline

## Snapshot

- Date: 2026-09-27
- Path: `E:\crawl\MediaCrawler-main`
- Audited source files: 325
- Source tree SHA256: `30a77952d7e195a3adf5a38bd52f2a737dea1028a76d8e88f3964bc26caabc26`
- Approved patch set: `XHS_BROWSER_001`, `TIEBA_SEARCH_001`, `ZHIHU_LOG_001`, `KUAISHOU_GRAPHQL_001`, `BILI_LOGIN_001`, `QR_IMAGE_SRC_001`
- Approved file hashes: verified by `scripts/build_backend_sidecar.ps1 -VerifyOnly`; details remain in `UPSTREAM_PATCHES.md`

The source digest excludes runtime/generated directories such as `.git`, `.venv`, caches, browser data, build output, result data and `node_modules`. The only upstream changes in this snapshot are the approved compatibility patches documented in `UPSTREAM_PATCHES.md`.

## Commands and results

Full suite:

```powershell
.venv\Scripts\python.exe -m pytest -q --tb=no
```

Result: `31 failed, 85 passed, 8 skipped, 2 warnings, 4 subtests passed` in 44.17 seconds.

Approved-patch focused suite:

```powershell
.venv\Scripts\python.exe -m pytest tests/test_api_limits.py tests/test_cdp_browser.py tests/test_xhs_core_access_error.py tests/test_tieba_client_pagination.py -q
```

Result: `24 passed, 1 warning` in 3.95 seconds.

## Failure classification

| Classification | Count | Representative failures | Product relation |
| --- | ---: | --- | --- |
| `PRODUCT_INTRODUCED_REGRESSION` | 0 | None | Product code is outside the upstream tree. |
| `APPROVED_PATCH_REGRESSION` | 0 | None | All four approved-patch focused suites pass. |
| `UPSTREAM_EXISTING_FAILURE` | 0 | None separately counted | All failures have a more specific classification below. |
| `EXTERNAL_DEPENDENCY` | 6 | `test_proxy_ip_pool.py`, `test_redis_cache.py` | Redis is not available for the upstream integration tests. |
| `WINDOWS_PORTABILITY` | 2 | `test_store_no_forbidden_dict_keys`, `test_store_no_creator_orm_imports` | The tests invoke `grep`, which is absent on this Windows host. |
| `UPSTREAM_TEST_IMPLEMENTATION_CONTRACT_MISMATCH` | 23 | privacy/nickname masking tests across Douyin, Kuaishou, XHS, Tieba, Zhihu, Bilibili and Weibo; Tieba extractor fixture tests | Current upstream implementation and its test expectations disagree; these paths are not changed by this product hotfix. |

The counts total 31. Examples of the contract mismatch are `tests/test_no_user_info.py::test_mask_and_hash_tools`, `tests/test_douyin_no_user_info.py::test_douyin_aweme_masks_user_info`, and `tests/test_tieba_extractor.py::test_extract_search_note_list_from_keyword_page`.

## Release judgment

`UPSTREAM_FULL_SUITE = BASELINE_NOT_GREEN`.

The upstream repository must not be described as fully green. For this product hardening change, release-related regression gates are satisfied because both product-introduced and approved-patch regressions are zero, the audited upstream source/hash gate passes, and the approved focused suite is green. Redis availability, Windows-only upstream test portability, and upstream privacy/extractor contract reconciliation remain upstream concerns and were not patched here.
