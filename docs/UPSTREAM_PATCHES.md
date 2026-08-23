# Upstream Compatibility Patches

`../MediaCrawler-main/` is upstream code plus the explicitly approved compatibility patch below. Product code, product tests, and product documentation remain in `MediaCrawler-Desktop`. Further upstream changes require a new explicit reason and review.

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
