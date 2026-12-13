# Third-party notices

[架构入口](ARCHITECTURE.md)

Updated 2026-12-03.

This file records the current `yt-dlp` catalog target and its runtime.
Trusted older installed versions are defined in [engine.py](../backend/engine.py).
It is an engineering notice inventory, not commercial-release approval.

## Crawl4AI 0.9.4 and vendored MediaCrawler

- Crawl4AI is pinned in `pyproject.toml` and `uv.lock`. The public webpage adapter uses its local HTML-to-Markdown extraction without model calls or browser navigation.
- Source: <https://github.com/unclecode/crawl4ai>. Apache-2.0 license copied from the installed distribution to `runtime/crawl4ai-LICENSE.txt`; SHA-256 `193fe32704bee15cd74f5153e569cdf830e26445e19798a55daee32da40758aa`.
- MediaCrawler source is included in `vendor/mediacrawler/`, with its original `LICENSE` and copyright headers retained. It uses the upstream NON-COMMERCIAL LEARNING LICENSE 1.1. Modifications do not change that license.
- Import provenance is recorded in `vendor/mediacrawler-source-manifest.json`. Product modifications are recorded by Git and described in [upstream compatibility](UPSTREAM_PATCHES.md).
- Browser binaries and login profiles are not committed. Dependency transitive versions are recorded separately in the root, vendor and packaging lockfiles.

## yt-dlp 2026.8.19

- Distribution: official PyPI wheel,
  `yt_dlp-2026.8.19-py3-none-any.whl`.
- Source: <https://pypi.org/project/yt-dlp/2026.8.19/>.
- SHA-256:
  `1d57897e94c6665a0a6f9bc54b34e584284e32c034ffab3a7df25d8f7b24eedf`.
- License: `Unlicense`, from the authoritative wheel `License-Expression`
  and upstream project license.
- The installer retains the license under the application data directory at
  `engines/yt-dlp/<version>/runtime/yt-dlp-LICENSE.txt`.
- Retained license SHA-256:
  `7e12e5df4bae12cb21581ba157ced20e1986a0508dd10d0e8a4ab9a4cf94e85c`.
- Extra dependencies: NOT_DISTRIBUTED. The wheel metadata lists optional
  extras only; the current optional engine does not request or install them.

## CPython 3.13.15 Embedded Runtime

- Distribution: official Python.org Windows x64 embeddable archive,
  `python-3.13.15-embed-amd64.zip`.
- Source: <https://www.python.org/downloads/release/python-31315/>.
- SPDX source:
  <https://www.python.org/ftp/python/3.13.15/python-3.13.15-embed-amd64.zip.spdx.json>.
- SHA-256:
  `d1f04d990aee1253d8569e8e5104e30fa9f5fa830899f14843448872d936a2cf`.
- License: PSF / included Python license stack.
- The installer retains the full license under the application data directory at
  `engines/yt-dlp/<version>/runtime/LICENSE.txt`.
- Retained license SHA-256:
  `62bec384df47b0328307db41455ff6ea2559e5546b394ac69148561b21703120`.

## Not Distributed By This Optional Engine

- FFmpeg: NOT_DISTRIBUTED.
- pip: NOT_DISTRIBUTED.
- Chromium or browser runtime: NOT_DISTRIBUTED.
- PyInstaller standalone `yt-dlp.exe`: NOT_DISTRIBUTED; rejected and never
  selected or executed by the current optional-engine runtime.
