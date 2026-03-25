"""
Async download queue for the Telegram music bot.

DownloadJob items are placed on the queue by the bot handler and processed
by a background worker coroutine that runs the (synchronous) downloader in
a thread-pool executor so it never blocks the event loop.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable, Optional

from downloader import download_request

# Async callable that sends a status message back to the requester.
StatusCallback = Callable[[str], Awaitable[None]]


@dataclass
class DownloadJob:
    artist: str
    title: Optional[str]       # None when downloading a full album
    album: Optional[str]       # None when downloading a single track
    quality: str
    output_dir: Path
    status_cb: StatusCallback  # fires on queue, progress, and completion
    job_id: int = field(default=0, init=False)


class DownloadQueue:
    """
    A single persistent queue consumed by one worker coroutine.
    Multiple simultaneous downloads are capped by ``max_workers`` threads.
    """

    def __init__(self, output_dir: Path, max_workers: int = 2) -> None:
        self._queue: asyncio.Queue[DownloadJob] = asyncio.Queue()
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="dl")
        self._active: list[str] = []
        self._completed: int = 0
        self._output_dir = output_dir
        self._job_counter: int = 0
        self._worker_task: Optional[asyncio.Task] = None  # type: ignore[type-arg]

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Attach the background worker to the running event loop."""
        loop = asyncio.get_event_loop()
        self._worker_task = loop.create_task(self._worker(), name="download-worker")

    async def put(self, job: DownloadJob) -> int:
        """Enqueue a job and return its ID."""
        self._job_counter += 1
        job.job_id = self._job_counter
        await self._queue.put(job)
        return job.job_id

    def status(self) -> str:
        pending = self._queue.qsize()
        if not self._active and pending == 0:
            return f"Queue is empty. {self._completed} job(s) completed."
        active_lines = "\n".join(f"  • {a}" for a in self._active) or "  (none)"
        parts = [f"Active downloads:\n{active_lines}"]
        if pending:
            parts.append(f"Pending in queue: {pending}")
        parts.append(f"Completed: {self._completed}")
        return "\n".join(parts)

    # ------------------------------------------------------------------
    # Internal worker
    # ------------------------------------------------------------------

    async def _worker(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            job = await self._queue.get()
            label = f"{job.artist} – {job.album or job.title}"
            self._active.append(label)
            try:
                downloaded, failures = await loop.run_in_executor(
                    self._executor,
                    lambda j=job: download_request(
                        artist=j.artist,
                        title=j.title,
                        album=j.album,
                        quality=j.quality,
                        output_dir=j.output_dir,
                    ),
                )
                parts: list[str] = []
                if downloaded:
                    parts.append(f"Done: {len(downloaded)} file(s) downloaded.")
                if failures:
                    fail_lines = "\n".join(f"  • {f}" for f in failures)
                    parts.append(f"Failed:\n{fail_lines}")
                message = "\n".join(parts) or "Nothing new (already downloaded)."
                await job.status_cb(message)
                self._completed += 1
            except Exception as exc:
                await job.status_cb(f"Unexpected error processing job: {exc}")
            finally:
                if label in self._active:
                    self._active.remove(label)
                self._queue.task_done()
