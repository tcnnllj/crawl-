# Third-party notices

Updated: 2026-10-03.

This file records the current N07 optional-engine artifacts that MediaCrawler
Desktop downloads or retains for the `yt-dlp` engine. It is an engineering
notice inventory, not legal advice and not commercial-release approval.

## yt-dlp 2026.8.19

- Distribution: official PyPI wheel,
  `yt_dlp-2026.8.19-py3-none-any.whl`.
- Source: <https://pypi.org/project/yt-dlp/2026.8.19/>.
- SHA-256:
  `1d57897e94c6665a0a6f9bc54b34e584284e32c034ffab3a7df25d8f7b24eedf`.
- License: `Unlicense`, from the authoritative wheel `License-Expression`
  and upstream project license.
- License copy retained: YES,
  `runtime/yt-dlp-LICENSE.txt`.
- Retained license SHA-256:
  `7e12e5df4bae12cb21581ba157ced20e1986a0508dd10d0e8a4ab9a4cf94e85c`.
- Extra dependencies: NOT_DISTRIBUTED. The wheel metadata lists optional
  extras only; current N07 does not request extras and does not install them.

## CPython 3.13.15 Embedded Runtime

- Distribution: official Python.org Windows x64 embeddable archive,
  `python-3.13.15-embed-amd64.zip`.
- Source: <https://www.python.org/downloads/release/python-31315/>.
- SPDX source:
  <https://www.python.org/ftp/python/3.13.15/python-3.13.15-embed-amd64.zip.spdx.json>.
- SHA-256:
  `d1f04d990aee1253d8569e8e5104e30fa9f5fa830899f14843448872d936a2cf`.
- License: PSF / included Python license stack.
- Full license copy retained: YES,
  `runtime/LICENSE.txt`.
- Retained license SHA-256:
  `62bec384df47b0328307db41455ff6ea2559e5546b394ac69148561b21703120`.

## Not Distributed By N07 Optional Engine

- FFmpeg: NOT_DISTRIBUTED.
- pip: NOT_DISTRIBUTED.
- Chromium or browser runtime: NOT_DISTRIBUTED.
- Old PyInstaller standalone `yt-dlp.exe`: NOT_DISTRIBUTED; rejected and never
  selected or executed by the final N07 runtime.
