from __future__ import annotations

import math
import os
import shutil
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any


class DownloadError(RuntimeError):
    pass


class RangeUnsupported(DownloadError):
    pass


class BandwidthLimiter:
    def __init__(
        self,
        rate_bytes_per_sec: int | None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if rate_bytes_per_sec is not None and rate_bytes_per_sec <= 0:
            raise ValueError("rate_bytes_per_sec must be positive")
        self.rate = rate_bytes_per_sec
        self.clock = clock
        self.sleeper = sleeper
        self.next_available = 0.0
        self._lock = threading.Lock()

    def consume(self, byte_count: int) -> None:
        if self.rate is None or byte_count <= 0:
            return
        with self._lock:
            now = self.clock()
            if self.next_available < now:
                self.next_available = now
            self.next_available += byte_count / self.rate
            delay = self.next_available - now
            if delay > 0:
                self.sleeper(delay)


def _request(url: str, headers: dict[str, str]) -> Any:
    return urllib.request.urlopen(
        urllib.request.Request(url, headers=headers),
        timeout=30,
    )


def _copy_response(
    response: Any,
    destination: Path,
    mode: str,
    limiter: BandwidthLimiter,
    max_total_bytes: int,
    existing_bytes: int = 0,
) -> None:
    total = existing_bytes
    with response, destination.open(mode) as handle:
        while True:
            chunk = response.read(256 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > max_total_bytes:
                handle.close()
                destination.unlink(missing_ok=True)
                raise DownloadError("release download exceeds configured limit")
            limiter.consume(len(chunk))
            handle.write(chunk)


def download_single_stream(
    url: str,
    destination: Path,
    headers: dict[str, str],
    max_bytes: int,
    timeout_sec: float,
    limiter: BandwidthLimiter,
) -> None:
    part = Path(str(destination) + ".part")
    existing = part.stat().st_size if part.is_file() else 0
    if existing > max_bytes:
        part.unlink(missing_ok=True)
        raise DownloadError("partial release download exceeds configured limit")
    request_headers = dict(headers)
    if existing:
        request_headers["Range"] = f"bytes={existing}-"
    try:
        response = urllib.request.urlopen(
            urllib.request.Request(url, headers=request_headers), timeout=timeout_sec
        )
    except urllib.error.HTTPError as exc:
        if exc.code == 416 and existing:
            part.unlink(missing_ok=True)
            return download_single_stream(url, destination, headers, max_bytes, timeout_sec, limiter)
        raise DownloadError(f"release download failed: HTTP {exc.code}") from exc
    except Exception as exc:
        raise DownloadError(f"release download failed: {exc}") from exc

    try:
        status = int(getattr(response, "status", 200))
        append = status == 206 and existing > 0
        if append:
            content_range = response.headers.get("Content-Range", "")
            try:
                start = int(content_range.split()[1].split("-", 1)[0])
            except (IndexError, ValueError) as exc:
                part.unlink(missing_ok=True)
                raise RangeUnsupported("invalid Content-Range from release server") from exc
            if start != existing:
                part.unlink(missing_ok=True)
                raise RangeUnsupported("release server resumed at an unexpected offset")
        else:
            existing = 0
        _copy_response(
            response,
            part,
            "ab" if append else "wb",
            limiter,
            max_bytes,
            existing_bytes=existing,
        )
        os.replace(part, destination)
    except DownloadError:
        raise
    except Exception as exc:
        raise DownloadError(f"release download interrupted: {exc}") from exc
    finally:
        response.close()


def _head_metadata(url: str, headers: dict[str, str], timeout_sec: float) -> tuple[int, bool] | None:
    request = urllib.request.Request(url, headers=headers, method="HEAD")
    try:
        with urllib.request.urlopen(request, timeout=timeout_sec) as response:
            length = int(response.headers.get("Content-Length", "0"))
            accept_ranges = "bytes" in response.headers.get("Accept-Ranges", "").lower()
            if length > 0:
                return length, accept_ranges
    except Exception:
        return None
    return None


def _download_chunk(
    url: str,
    headers: dict[str, str],
    chunk_path: Path,
    start: int,
    end: int,
    timeout_sec: float,
    limiter: BandwidthLimiter,
    max_bytes: int,
) -> None:
    existing = chunk_path.stat().st_size if chunk_path.is_file() else 0
    expected = end - start + 1
    if existing > expected:
        chunk_path.unlink(missing_ok=True)
        existing = 0
    if existing == expected:
        return
    request_headers = dict(headers)
    request_headers["Range"] = f"bytes={start + existing}-{end}"
    try:
        response = urllib.request.urlopen(
            urllib.request.Request(url, headers=request_headers), timeout=timeout_sec
        )
    except Exception as exc:
        raise DownloadError(f"chunk download failed: {exc}") from exc
    try:
        status = int(getattr(response, "status", 200))
        if status != 206:
            raise RangeUnsupported("release server ignored byte ranges")
        content_range = response.headers.get("Content-Range", "")
        try:
            returned_start = int(content_range.split()[1].split("-", 1)[0])
        except (IndexError, ValueError) as exc:
            raise RangeUnsupported("invalid chunk Content-Range") from exc
        if returned_start != start + existing:
            raise RangeUnsupported("chunk resumed at an unexpected offset")
        _copy_response(
            response,
            chunk_path,
            "ab" if existing else "wb",
            limiter,
            max_bytes,
            existing_bytes=existing,
        )
    finally:
        response.close()
    if chunk_path.stat().st_size != expected:
        raise DownloadError("chunk download size mismatch")


def download_with_resume(
    url: str,
    destination: Path,
    headers: dict[str, str],
    max_bytes: int,
    timeout_sec: float,
    concurrency: int = 4,
    min_parallel_bytes: int = 8 * 1024 * 1024,
    bandwidth_limit_bytes_per_sec: int | None = None,
) -> None:
    if concurrency < 1:
        raise ValueError("download concurrency must be >= 1")
    if min_parallel_bytes < 0:
        raise ValueError("min_parallel_bytes must be >= 0")
    limiter = BandwidthLimiter(bandwidth_limit_bytes_per_sec)
    metadata = _head_metadata(url, headers, timeout_sec) if concurrency > 1 else None
    if metadata is not None:
        content_length, accepts_ranges = metadata
        if content_length > max_bytes:
            raise DownloadError("release download exceeds configured limit")
        if accepts_ranges and content_length >= min_parallel_bytes and concurrency > 1:
            chunk_dir = Path(str(destination) + ".chunks")
            chunk_dir.mkdir(parents=True, exist_ok=True)
            chunk_count = min(concurrency, max(1, math.ceil(content_length / (1024 * 1024))))
            boundaries: list[tuple[int, int, int, Path]] = []
            base = content_length // chunk_count
            for index in range(chunk_count):
                start = index * base
                end = content_length - 1 if index == chunk_count - 1 else (index + 1) * base - 1
                boundaries.append((index, start, end, chunk_dir / f"part-{index:04d}"))
            try:
                with ThreadPoolExecutor(max_workers=chunk_count) as pool:
                    futures = [
                        pool.submit(
                            _download_chunk,
                            url,
                            headers,
                            chunk_path,
                            start,
                            end,
                            timeout_sec,
                            limiter,
                            max_bytes,
                        )
                        for _, start, end, chunk_path in boundaries
                    ]
                    for future in as_completed(futures):
                        future.result()
                part = Path(str(destination) + ".part")
                with part.open("wb") as target:
                    for _, _, _, chunk_path in boundaries:
                        with chunk_path.open("rb") as source:
                            shutil.copyfileobj(source, target)
                os.replace(part, destination)
                shutil.rmtree(chunk_dir, ignore_errors=True)
                return
            except RangeUnsupported:
                shutil.rmtree(chunk_dir, ignore_errors=True)
            except Exception:
                # Keep completed/partial chunk files for the next attempt.
                raise
    download_single_stream(url, destination, headers, max_bytes, timeout_sec, limiter)


__all__ = [
    "BandwidthLimiter",
    "DownloadError",
    "RangeUnsupported",
    "download_single_stream",
    "download_with_resume",
]
