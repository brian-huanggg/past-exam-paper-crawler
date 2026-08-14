"""Polite, retrying HTTP session used by the crawler."""

from __future__ import annotations

import logging
import random
import time
from pathlib import Path
from typing import Any, Iterator

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from .config import HttpSettings

log = logging.getLogger(__name__)

RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}


class RetryableStatus(RuntimeError):
    def __init__(self, status: int, url: str) -> None:
        super().__init__(f"HTTP {status} from {url}")
        self.status = status
        self.url = url


class Session:
    """Thin wrapper over httpx.Client adding rate limiting and retries.

    `trust_env=True` is deliberate: corporate/proxied environments set
    HTTPS_PROXY and REQUESTS_CA_BUNDLE, and silently ignoring them is the most
    common reason a crawler "hangs" behind a gateway.
    """

    def __init__(self, settings: HttpSettings, *, base_url: str = "") -> None:
        self.settings = settings
        self._last_request = 0.0
        self.client = httpx.Client(
            base_url=base_url,
            follow_redirects=True,
            timeout=httpx.Timeout(settings.timeout),
            trust_env=True,
            headers={
                "User-Agent": settings.user_agent,
                "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
                "Accept": "text/html,application/xhtml+xml,application/pdf;q=0.9,*/*;q=0.8",
            },
        )

    # -- lifecycle --------------------------------------------------------

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self.client.close()

    # -- internals --------------------------------------------------------

    def _throttle(self) -> None:
        delay = self.settings.request_delay
        if delay <= 0:
            return
        elapsed = time.monotonic() - self._last_request
        wait = delay + random.uniform(0, delay * 0.4) - elapsed
        if wait > 0:
            time.sleep(wait)

    def _send(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        self._throttle()
        try:
            response = self.client.request(method, url, **kwargs)
        finally:
            self._last_request = time.monotonic()
        if response.status_code in RETRYABLE_STATUS:
            raise RetryableStatus(response.status_code, str(response.url))
        response.raise_for_status()
        return response

    # -- public API -------------------------------------------------------

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        attempts = max(1, self.settings.max_retries)

        @retry(
            stop=stop_after_attempt(attempts),
            wait=wait_exponential_jitter(initial=2, max=30),
            retry=retry_if_exception_type((httpx.TransportError, RetryableStatus)),
            reraise=True,
        )
        def _do() -> httpx.Response:
            return self._send(method, url, **kwargs)

        return _do()

    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("POST", url, **kwargs)

    def stream_to_file(self, url: str, dest: Path, **kwargs: Any) -> tuple[int, str | None]:
        """Download `url` to `dest` atomically via a .part file.

        Returns (bytes_written, content_type).
        """
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_suffix(dest.suffix + ".part")
        attempts = max(1, self.settings.max_retries)

        @retry(
            stop=stop_after_attempt(attempts),
            wait=wait_exponential_jitter(initial=2, max=30),
            retry=retry_if_exception_type((httpx.TransportError, RetryableStatus)),
            reraise=True,
        )
        def _do() -> tuple[int, str | None]:
            self._throttle()
            written = 0
            try:
                with self.client.stream("GET", url, **kwargs) as response:
                    if response.status_code in RETRYABLE_STATUS:
                        raise RetryableStatus(response.status_code, str(response.url))
                    response.raise_for_status()
                    ctype = response.headers.get("content-type")
                    with part.open("wb") as fh:
                        for chunk in response.iter_bytes(64 * 1024):
                            fh.write(chunk)
                            written += len(chunk)
            finally:
                self._last_request = time.monotonic()
            part.replace(dest)
            return written, ctype

        try:
            return _do()
        except BaseException:
            part.unlink(missing_ok=True)
            raise


def iter_with_progress(items: list[Any], label: str) -> Iterator[Any]:
    total = len(items)
    for index, item in enumerate(items, start=1):
        log.info("%s %d/%d", label, index, total)
        yield item
