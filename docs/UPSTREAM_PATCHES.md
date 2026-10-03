# Upstream Compatibility Patches

`../MediaCrawler-main/` is upstream code plus the explicitly approved compatibility patches below. Product code, product tests, and product documentation remain in `MediaCrawler-Desktop`. Further upstream changes require a new explicit reason and review.

## XHS_BROWSER_001

- Approved: YES — Phase 7 XHS vertical-slice unblock only.
- Reason: expose the existing browser ownership choice, preserve an externally owned CDP context, and honor the requested XHS Search count.
- Dependencies added: none.
- Upstream Git: not available; the patch is tracked with per-file SHA256 values.

### Upstream files modified

- `cmd_arg/arg.py`
- `tools/cdp_browser.py`
- `media_platform/xhs/core.py`
- `tests/test_api_limits.py`
- `tests/test_cdp_browser.py`
- `tests/test_xhs_core_access_error.py`

`config/base_config.py` was inspected but not modified. Its existing `CDP_CONNECT_EXISTING=True` default remains the backward-compatible default.

### Original behavior

- Browser ownership could not be overridden from CLI; an absent port 9222 eventually fell back to a missing Playwright browser.
- Cleanup closed a context reused from an existing CDP browser, so a following task could fail with `TargetClosedError`.
- XHS Search raised requests below 20 to 20.

### New behavior

- `--cdp_connect_existing true|false` selects existing or managed mode. Omitting it preserves the upstream `True` default.
- Managed mode owns and closes the context/browser/process it creates. Existing mode releases only crawler references and leaves the external context and process alive.
- XHS Search slices each response to the remaining requested count and never attempts more than `CRAWLER_MAX_NOTES_COUNT` items.
- MediaCrawler Desktop always passes the flag and defaults to managed mode; the technical setting is not exposed in the Phase 7 UI.

### SHA256

| File | Before | After |
| --- | --- | --- |
| `cmd_arg/arg.py` | `1B7AFF712FB90401EB91990CA4795AA871A72DE9AD4A03C33155AAD3CC123D7D` | `5FF0F357CF6A05DD26DA8683290EFE7489C16972B27F8B3F0B9872C436E434BB` |
| `tools/cdp_browser.py` | `6F484B29D09F76C708DA71FBBDBB5B45975E617B983CA98F8BC1569437AB4A31` | `7281DF1EEDC60E1E59A69B7C1A27EFB47A12BAF921B9CEF6C72531240FA138E1` |
| `media_platform/xhs/core.py` | `C71C92AC4E9C883B410E4AE467A5F0FCFA4AD1B53F59FC6E4F3384176434C75F` | `899385C34CE5C302F3494C3CFB0240CC9B44937746190202B797C00D293A8B0E` |
| `tests/test_api_limits.py` | `DAA4B2E5058777C3A9675E10CD24981E92CA7CC8A3C0BFA2D56083123B7B351D` | `67F06187C839F25B6E92D720540E144BA23AC84D08A9DF26DE761242D3D4A78B` |
| `tests/test_cdp_browser.py` | `C4A8683864EFCEEE1AB8CBF6404277E5E3D015CB0F836291E6070ACBA5C49F8E` | `440EC0F127B09115E6289EB71DAB5F5668BBC92334928155416720A58EA97E00` |
| `tests/test_xhs_core_access_error.py` | `FA184360285E70AEBFB39E9148DB88A9AFB33A976E8164696A407E8A030A2242` | `8B5F7D9CC07D9A9FFEBCF45EBC9285E4A82A45E45843F3AC30D8B8D3ACBF0671` |

### How to reapply after an upstream update

1. Re-audit the current CLI parser, CDP ownership/cleanup path, and XHS Search loop; do not apply the old patch blindly.
2. Reintroduce the single `--cdp_connect_existing` boolean override while keeping the current upstream default.
3. Track whether the crawler created the browser. Close only owned resources.
4. Bound the XHS Search page slice by the remaining requested count.
5. Port the three focused regression cases and update this table with new before/after hashes.

### Tests

```powershell
Set-Location ..\MediaCrawler-main
.venv\Scripts\python.exe -m pytest tests\test_api_limits.py tests\test_cdp_browser.py tests\test_xhs_core_access_error.py -q
```

Recorded result: `21 passed` with one existing warning. Real managed and existing-CDP behavior is recorded in `XHS_VERTICAL_SLICE.md`.

## TIEBA_SEARCH_001

- Approved: YES — Phase 13 real Tieba Search unblock only.
- Files: `media_platform/tieba/client.py`, `tests/test_tieba_client_pagination.py`.
- Reason: the real `/mo/q/search/multsearch` request returned 23 cards / 20 thread records without the PC signature fields, but only two non-thread cards / zero usable threads when `use_sign=True` injected those fields. Desktop therefore completed with no output before this patch.
- Change: only this Search call now passes `use_sign=False`; signed Tieba sync/detail/creator calls remain unchanged.
- Risk: limited to Tieba keyword Search request parameters. If the endpoint later requires signing, re-audit the live response before changing it.
- Dependencies added: none.

### SHA256

| File | Before | After |
| --- | --- | --- |
| `media_platform/tieba/client.py` | `5167EFCD36115708DB0F7CE55365226B2AE78D583F7AD4483EAECA43FCEC75C0` | `DB8F4FB68E738448F4E387DF21FFD59A1E4CFCD009775FBC52A4F58A4A5D5136` |
| `tests/test_tieba_client_pagination.py` | `36725E375E7E8B561FAD64EF4B33E0D61B6A9EC573AF78B1C1559B0AC4634733` | `05B77717A0316F05D9FB532C320E39C6398123D781AE277CFBFCF586EC334232` |

### Tests

```powershell
Set-Location ..\MediaCrawler-main
.venv\Scripts\python.exe -m pytest tests\test_tieba_client_pagination.py -q
```

Recorded result: `3 passed` with one existing warning. Real task `task_fe74f47b8f764774b8e0ad2a31a9baca` completed with 10 records; reuse task `task_6f769ac61bfe42cca55775e91c0c9644` completed from the managed session without another login.

## ZHIHU_LOG_001

- Approved: YES — Phase 13 real Zhihu Search process-pipe unblock only.
- Files: `media_platform/zhihu/client.py`, `media_platform/zhihu/core.py`.
- Reason: both files logged the complete search response/content list. A real 20-item response produced a stdout line larger than the backend's bounded async line reader, so the pipe stopped draining and the otherwise healthy crawler appeared stuck.
- Change: log only the returned/extracted item counts. Search, extraction, storage and pagination behavior are unchanged.
- Risk: reduced per-item diagnostic detail in two Zhihu Search info lines; no request or result behavior changes.
- Dependencies added: none.

### SHA256

| File | Before | After |
| --- | --- | --- |
| `media_platform/zhihu/client.py` | `EA2324D1AA0B5247CC26A2AD17A7B319A18D4BB0DE21B338CA3E943DAD8FC2A1` | `1275C6D1E96BEC63EF42A62EB6906B868C295DBB2FE0943768CB3AE251FA9D6F` |
| `media_platform/zhihu/core.py` | `2C130ADFFEA639E38E4984C19947BBE2213308761B353652F15623DF1BC7F635` | `B70ECFF7DF6738A345D6CE131E2A9816D87890433FA3D7B593338462E26619BD` |

### Tests

```powershell
Set-Location ..\MediaCrawler-main
.venv\Scripts\python.exe -m pytest tests\test_cmd_arg_zhihu.py -q
.venv\Scripts\python.exe -m py_compile media_platform\zhihu\client.py media_platform\zhihu\core.py
```

Recorded result: `1 passed`; both files compiled. Real task `task_a39739caf6d84383a6dd422f94f2bfdf` logged `Search returned 20` / `Extracted 18`, completed with 18 records, and passed preview/export/redaction checks.

## KUAISHOU_GRAPHQL_001

- Approved: YES — installed Kuaishou client startup fix only.
- File: `media_platform/kuaishou/graphql.py`.
- Reason: the loader used the process working directory, while the installed crawler runs from AppLocalData; the seven required `.graphql` files were also absent from the sidecar bundle.
- Change: resolve queries beside the module, keep query state per instance, and package all seven GraphQL resources.
- Dependencies added: none.

### SHA256

| File | Before | After |
| --- | --- | --- |
| `media_platform/kuaishou/graphql.py` | Not recorded before diagnosis | `40B395185FE72BC08F2C6EDBF35F2B7951DD1D1A057F9686AC920F61129594C9` |

## BILI_LOGIN_001

- Approved: YES — N07 packaged Bilibili QR-login compatibility unblock only.
- File: `media_platform/bilibili/login.py`.
- Reason: the prior XPath only targeted Bilibili's retired `right-entry__outside go-login-btn` header. A fresh managed profile reached the Bilibili homepage but timed out before it could render the QR dialog.
- Change: use Bilibili's current `.header-avatar-unlogin-entry` selector, retaining the current legacy `.header-login-entry` selector as a fallback. No login state, cookies, transport, or crawling behavior changed.
- Risk: limited to locating the visible login entry. If Bilibili changes its header again, re-audit the live DOM and update this selector list rather than broadening the crawler flow.
- Dependencies added: none.

### SHA256

| File | Before | After |
| --- | --- | --- |
| `media_platform/bilibili/login.py` | `5818895CC40491E994989CFCBB0D6D20BAA5F92E5EEDA442E67C563AF849FD00` | `07E8CD27EAC372AED78FD205ADA60A702D3D07393735F36E43CD121DE5CA2818` |

Verification: the 2026-09-26 authorized Gate F E2E completed after the
fresh-profile QR flow; its evidence contains no profile material or credentials.

## QR_IMAGE_SRC_001

- Approved: YES — current Playwright QR-image compatibility correction.
- File: `tools/crawler_util.py`.
- Reason: `ElementHandle.get_property("src")` returns a Playwright handle; converting that handle to text does not return an image URL or data URI. A real Bilibili QR image was present, but the shared helper reported it missing.
- Change: wait for a nonempty image `src`, then read that attribute directly, retaining the existing HTTP/data-URI handling and the existing empty-string failure behavior.
- Risk: limited to QR-image extraction for the six existing callers. The helper still returns an empty string when the selected element has no `src`.
- Dependencies added: none.

### SHA256

| File | Before | After |
| --- | --- | --- |
| `tools/crawler_util.py` | `B6D2583A2B580471598E26FA9382D8307353F7AF552E745B1CC5348A796119FB` | `A14CFE26B96E6CD108EC53046BF5B4E888521AD2FDCB45F2099DE2655015A714` |

Verification: the same Gate F E2E exercised the shared QR helper with a real
Bilibili QR image and recorded only the successful control result, not the QR
payload or profile data.

The packaging gate in `scripts/build_backend_sidecar.ps1` verifies all thirteen patched source/test files plus the complete audited source tree using ordinal path ordering (excluding generated data, caches, dependency environments, browser profiles, and build outputs) before creating the sidecar. It also requires all seven packaged GraphQL files to be present and nonempty, and records `XHS_BROWSER_001 + TIEBA_SEARCH_001 + ZHIHU_LOG_001 + KUAISHOU_GRAPHQL_001 + BILI_LOGIN_001 + QR_IMAGE_SRC_001` in the runtime manifest.
