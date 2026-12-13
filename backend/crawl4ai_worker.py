"""Public static HTML collection; no browser, credentials, LLM or page scripts."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urljoin, urlsplit, urlunsplit

import certifi

from .path_safety import ensure_directory, ensure_file_target
from .redactor import is_sensitive_key
from .safe_serializer import SafePolicy, project

MAX_URLS = 10
MAX_HTML_BYTES = 2 * 1024 * 1024
PAGE_TIMEOUT = 45
MAX_REDIRECTS = 5
ENGINE_VERSION = "0.9.4"


class WebCrawlError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def parse_url(value: str):
    try:
        parsed = urlsplit(value)
        port = parsed.port
        host = parsed.hostname
        if (
            parsed.scheme not in {"http", "https"}
            or not host
            or parsed.username is not None
            or parsed.password is not None
            or "\\" in value
            or any(ord(char) <= 32 or ord(char) == 127 for char in value)
            or any(is_sensitive_key(key) for key, _ in parse_qsl(parsed.query))
            or port == 0
        ):
            raise ValueError
        host.encode("idna")
    except (ValueError, UnicodeError):
        raise WebCrawlError("WEB_URL_REJECTED") from None
    return parsed


def parse_urls(value: str, max_items: int = MAX_URLS) -> list[str]:
    urls = list(dict.fromkeys(line.strip() for line in value.splitlines() if line.strip()))
    if not urls or len(urls) > min(max_items, MAX_URLS):
        raise WebCrawlError("WEB_URL_LIMIT")
    for url in urls:
        parse_url(url)
    return urls


def validate_address(address: str, host: str, port: int) -> None:
    # The E2E harness replaces this function only in its own worker process.
    ip = ipaddress.ip_address(address)
    if (
        not ip.is_global or ip.is_multicast or ip.is_unspecified or ip.is_reserved
        or getattr(ip, "sixtofour", None) is not None
        or getattr(ip, "teredo", None) is not None
    ):
        raise WebCrawlError("WEB_URL_REJECTED")
    if getattr(ip, "ipv4_mapped", None) is not None:
        validate_address(str(ip.ipv4_mapped), host, port)


def fetch_public_html(url: str) -> tuple[str, str]:
    """Validate every DNS answer/redirect and connect to the pinned address."""
    deadline = time.monotonic() + PAGE_TIMEOUT
    for hop in range(MAX_REDIRECTS + 1):
        parsed = parse_url(url)
        host = parsed.hostname.encode("idna").decode("ascii")
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        try:
            addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            if not addresses:
                raise WebCrawlError("WEB_NETWORK_ERROR")
            for _, _, _, _, address in addresses:
                validate_address(address[0], host, port)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise WebCrawlError("WEB_TIMEOUT")
            connection = http.client.HTTPConnection(host, port, timeout=min(15, remaining))
            try:
                connection.sock = socket.create_connection((addresses[0][4][0], port), timeout=min(15, remaining))
                if parsed.scheme == "https":
                    tls_context = ssl.create_default_context()
                    tls_context.load_verify_locations(cafile=certifi.where())
                    connection.sock = tls_context.wrap_socket(connection.sock, server_hostname=host)
                path = urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
                connection.request("GET", path, headers={
                    "User-Agent": "ResearchDesktop/1.0 (public HTML collection)",
                    "Accept": "text/html, application/xhtml+xml",
                    "Accept-Encoding": "identity",
                    "Connection": "close",
                })
                response = connection.getresponse()
                if response.status in {301, 302, 303, 307, 308}:
                    location = response.getheader("Location")
                    if not location or hop == MAX_REDIRECTS:
                        raise WebCrawlError("WEB_REDIRECT_LIMIT")
                    url = urljoin(url, location)
                    continue
                if response.status in {401, 403}:
                    raise WebCrawlError("WEB_ACCESS_REQUIRED")
                if response.status != 200:
                    raise WebCrawlError("WEB_HTTP_ERROR")
                if response.headers.get_content_type() not in {"text/html", "application/xhtml+xml"}:
                    raise WebCrawlError("WEB_CONTENT_UNSUPPORTED")
                if response.getheader("Content-Encoding", "identity").lower() != "identity":
                    raise WebCrawlError("WEB_CONTENT_UNSUPPORTED")
                length = response.getheader("Content-Length")
                if length and (not length.isdecimal() or int(length) > MAX_HTML_BYTES):
                    raise WebCrawlError("WEB_CONTENT_TOO_LARGE")
                chunks = bytearray()
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise WebCrawlError("WEB_TIMEOUT")
                    if connection.sock:
                        connection.sock.settimeout(min(15, remaining))
                    block = response.read1(min(64 * 1024, MAX_HTML_BYTES + 1 - len(chunks)))
                    if not block:
                        break
                    chunks.extend(block)
                    if len(chunks) > MAX_HTML_BYTES:
                        raise WebCrawlError("WEB_CONTENT_TOO_LARGE")
                if length and int(length) != len(chunks):
                    raise WebCrawlError("WEB_NETWORK_ERROR")
                charset = response.headers.get_content_charset() or "utf-8"
                try:
                    html = chunks.decode(charset, errors="replace")
                except LookupError:
                    raise WebCrawlError("WEB_CONTENT_UNSUPPORTED") from None
                return urlunsplit((parsed.scheme, parsed.netloc, parsed.path or "/", parsed.query, "")), html
            finally:
                connection.close()
        except WebCrawlError:
            raise
        except (TimeoutError, socket.timeout):
            raise WebCrawlError("WEB_TIMEOUT") from None
        except (OSError, http.client.HTTPException, UnicodeError, ValueError):
            raise WebCrawlError("WEB_NETWORK_ERROR") from None
    raise WebCrawlError("WEB_REDIRECT_LIMIT")


async def extract_record(crawler, url: str, html: str, task_id: str) -> dict:
    from bs4 import BeautifulSoup
    from crawl4ai import CacheMode, CrawlerRunConfig
    from crawl4ai.markdown_generation_strategy import DefaultMarkdownGenerator

    soup = BeautifulSoup(html, "lxml")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    for element in soup(["script", "style", "noscript", "template", "nav", "footer", "header"]):
        element.decompose()
    body = soup.find("main") or soup.find("article") or soup.body or soup
    text = body.get_text(" ", strip=True)
    gate = re.search(
        r"(?:^\s*(?:sign in|log in|login|登录|登入)(?:\s|$|[|—–:-])|verify you are human|access denied|just a moment|安全验证)",
        title, re.IGNORECASE,
    )
    if soup.select_one('input[type="password"]') or gate or (
        len(text) < 1000 and re.search(r"(?:sign in to continue|log in to continue|登录后.{0,8}(?:查看|访问)|请先登录|verify you are human|enable javascript)", text, re.I)
    ):
        raise WebCrawlError("WEB_ACCESS_REQUIRED")
    if len(text) < 80:
        raise WebCrawlError("WEB_BODY_UNAVAILABLE")
    # Only the static document enters Crawl4AI; no crawler navigation can occur.
    config = CrawlerRunConfig(
        cache_mode=CacheMode.DISABLED,
        word_count_threshold=1,
        excluded_tags=["script", "style", "noscript", "template", "nav", "footer", "header", "form"],
        markdown_generator=DefaultMarkdownGenerator(options={"ignore_images": True}),
        verbose=False,
    )
    result = await crawler.aprocess_html(
        url=url, html=str(soup), extracted_content=None, config=config,
        screenshot_data=None, pdf_data=None, verbose=False,
    )
    markdown = result.markdown.raw_markdown.strip() if result.markdown else ""
    if not result.success or len(markdown) < 80:
        raise WebCrawlError("WEB_BODY_UNAVAILABLE")
    record = {
        "task_id": task_id,
        "engine_id": "crawl4ai", "engine_version": ENGINE_VERSION,
        "platform": "web", "operation": "detail",
        "id": hashlib.sha256(url.encode()).hexdigest(),
        "title": title, "content": markdown, "url": url,
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "collection_method": "public_static_html",
    }
    safe = project(record, policy=SafePolicy(max_string_bytes=28 * 1024, max_total_bytes=30 * 1024))
    if safe.truncated:
        raise WebCrawlError("WEB_CONTENT_TOO_LARGE")
    return safe.value


async def run(task_directory: Path, urls: list[str], max_items: int = MAX_URLS) -> int:
    from crawl4ai import AsyncWebCrawler, BrowserConfig
    from crawl4ai.async_crawler_strategy import AsyncHTTPCrawlerStrategy
    from crawl4ai.async_logger import AsyncLogger, LogLevel

    task_root = ensure_directory(task_directory, task_directory)
    output = ensure_directory(task_root, task_root / "engine-output", create=True)
    work = ensure_directory(output, output / "work", create=True)
    target = ensure_file_target(output, output / "records.jsonl")
    temp = ensure_file_target(output, output / ".records.jsonl.tmp")
    if target.exists():
        raise WebCrawlError("WEB_OUTPUT_EXISTS")
    urls = parse_urls("\n".join(urls), max_items)
    crawler = AsyncWebCrawler(
        crawler_strategy=AsyncHTTPCrawlerStrategy(),
        config=BrowserConfig(verbose=False), base_directory=str(work),
        logger=AsyncLogger(verbose=False, log_level=LogLevel.FATAL),
    )
    records = []
    failures = []
    for index, url in enumerate(urls, 1):
        try:
            final_url, html = await asyncio.wait_for(asyncio.to_thread(fetch_public_html, url), PAGE_TIMEOUT + 1)
            record = await extract_record(crawler, final_url, html, task_root.name)
            records.append(record)
            payload = "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in records)
            ensure_file_target(output, temp).write_text(payload, encoding="utf-8")
            ensure_file_target(output, target)
            temp.replace(target)
            print(f"WEB_RECORD {index}", flush=True)
        except WebCrawlError as exc:
            failures.append(exc.code)
            print(f"WEB_PAGE_FAILED {index} {exc.code}", flush=True)
        except TimeoutError:
            failures.append("WEB_TIMEOUT")
            print(f"WEB_PAGE_FAILED {index} WEB_TIMEOUT", flush=True)
        except Exception:
            failures.append("WEB_EXTRACTION_FAILED")
            print(f"WEB_PAGE_FAILED {index} WEB_EXTRACTION_FAILED", flush=True)
    if failures:
        code = "ENGINE_PARTIAL_RESULT" if records else failures[0]
        print(f"WEB_FAILED {code}", flush=True)
        return 2
    print(f"WEB_COMPLETE {len(records)}", flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--task-directory", type=Path, required=True)
    parser.add_argument("--url", action="append", required=True)
    parser.add_argument("--max-items", type=int, default=MAX_URLS)
    args = parser.parse_args(argv)
    try:
        return asyncio.run(run(args.task_directory, args.url, args.max_items))
    except Exception:
        print("WEB_FAILED WEB_ENGINE_FAILED", flush=True)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
