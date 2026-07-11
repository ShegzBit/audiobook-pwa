"""
worker.py — Background job queue using ThreadPoolExecutor + SQLite.
No Redis required; jobs are persisted in the DB so status survives queries.
"""

import hashlib
import logging
import os
import threading
import time
import uuid
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Lock
from typing import Optional

import requests

from database import SessionLocal, safe_close
from extractor import (
    CaptchaError,
    detect_next_chapter_url,
    detect_novel_info,
    extract_chapter,
    fetch_html,
    is_captcha_page,
)
from models import Batch, BatchItem, Chapter, Episode, Job, Novel
from synthesizer import synthesize

logger = logging.getLogger(__name__)

executor = ThreadPoolExecutor(max_workers=2)
batch_executor = ThreadPoolExecutor(max_workers=1)
_shutdown_requested = threading.Event()

# Per-domain rate limiting: ensure min 2s between requests to same domain
_domain_last_request: dict[str, float] = defaultdict(float)
_domain_lock = Lock()
DOMAIN_MIN_DELAY = 2.0


def _domain_of(url: str) -> str:
    from urllib.parse import urlparse
    return urlparse(url).netloc


def _rate_limit_domain(url: str):
    domain = _domain_of(url)
    with _domain_lock:
        last = _domain_last_request[domain]
        wait = DOMAIN_MIN_DELAY - (time.time() - last)
        if wait > 0:
            time.sleep(wait)
        _domain_last_request[domain] = time.time()


def _set_status(job_id: str, status: str, **kwargs):
    db = SessionLocal()
    try:
        job = db.query(Job).filter(Job.id == job_id).first()
        if job:
            job.status = status
            job.updated_at = datetime.utcnow()
            for k, v in kwargs.items():
                setattr(job, k, v)
            db.commit()
    except Exception:
        logger.exception(f"Failed to set status {status} for job {job_id}")
    finally:
        safe_close(db)


def _set_batch_status(batch_id: str, status: str, **kwargs):
    db = SessionLocal()
    try:
        batch = db.query(Batch).filter(Batch.id == batch_id).first()
        if batch:
            batch.status = status
            batch.updated_at = datetime.utcnow()
            for k, v in kwargs.items():
                setattr(batch, k, v)
            db.commit()
    except Exception:
        logger.exception(f"Failed to set batch status {status} for {batch_id}")
    finally:
        safe_close(db)


def _get_audio_duration(path: str) -> float | None:
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode == 0 and result.stdout.strip():
            return float(result.stdout.strip())
    except Exception:
        logger.debug(f"Could not probe audio duration for {path}")
    return None


def _set_batch_item_status(item_id: int, status: str, **kwargs):
    db = SessionLocal()
    try:
        item = db.query(BatchItem).filter(BatchItem.id == item_id).first()
        if item:
            item.status = status
            item.updated_at = datetime.utcnow()
            for k, v in kwargs.items():
                setattr(item, k, v)
            db.commit()
    except Exception:
        logger.exception(f"Failed to set batch item status {status} for {item_id}")
    finally:
        safe_close(db)


def generate_batch_urls(source_url: str, total: int) -> tuple[list[str], Optional[str]]:
    """Fetch first page, detect URL pattern, and generate *total* sequential URLs.

    Returns (urls, novel_title).  May return fewer than *total* URLs if the
    source runs out of chapters or a captcha is encountered.
    """
    _rate_limit_domain(source_url)
    html = fetch_html(source_url)

    novel_info = detect_novel_info(html, source_url)
    novel_title = novel_info.get("title")

    first_next = detect_next_chapter_url(html, source_url)
    urls = [source_url]
    if not first_next:
        return urls, novel_title

    urls.append(first_next)

    import re
    m = re.search(r"(_|-)(\d+)(\.html?)?(\?.*)?$", first_next)
    if m:
        sep = m.group(1)
        base_num = int(m.group(2))
        suffix = m.group(3) or ""
        query = m.group(4) or ""
        prefix = first_next[: m.start(1)]
        for i in range(2, total):
            urls.append(f"{prefix}{sep}{base_num + (i - 1)}{suffix}{query}")
    else:
        current = first_next
        for i in range(2, total):
            _rate_limit_domain(current)
            try:
                h = fetch_html(current)
            except Exception:
                break
            if is_captcha_page(h):
                break
            n = detect_next_chapter_url(h, current)
            if not n or n == current:
                break
            urls.append(n)
            current = n

    return urls, novel_title


def process_batch(batch_id: str):
    """Process all items in a batch sequentially.  Runs on batch_executor."""
    db = SessionLocal()
    try:
        batch = db.query(Batch).filter(Batch.id == batch_id).first()
        if not batch:
            return
        items = db.query(BatchItem).filter(
            BatchItem.batch_id == batch_id
        ).order_by(BatchItem.chapter_number).all()
        safe_close(db)

        for item in items:
            if _shutdown_requested.is_set():
                _set_batch_status(batch_id, "error", error_msg="Server shutting down.")
                break

            db_check = SessionLocal()
            try:
                cancelled = db_check.query(Batch).filter(
                    Batch.id == batch_id, Batch.status == "cancelled"
                ).first()
            finally:
                safe_close(db_check)
            if cancelled:
                break

            _set_batch_item_status(item.id, "queued")

            job_id = str(uuid.uuid4())
            db2 = SessionLocal()
            try:
                job = Job(id=job_id, url=item.url, voice=batch.voice,
                          rate=batch.rate, status="queued")
                db2.add(job)
                db2.commit()
            finally:
                safe_close(db2)

            process_job(job_id)

            db3 = SessionLocal()
            try:
                db_item = db3.query(BatchItem).filter(BatchItem.id == item.id).first()
                db_batch = db3.query(Batch).filter(Batch.id == batch_id).first()
                job = db3.query(Job).filter(Job.id == job_id).first()
                if job and job.status == "done":
                    db_item.status = "done"
                    db_item.chapter_id = job.chapter_id
                    db_item.updated_at = datetime.utcnow()
                    db_batch.completed_chapters += 1
                    db_batch.updated_at = datetime.utcnow()
                    if not db_batch.title and job.chapter:
                        ch = job.chapter
                        novel = db3.query(Novel).filter(Novel.id == ch.novel_id).first()
                        db_batch.title = novel.title if novel else ch.title
                else:
                    db_item.status = "error"
                    db_item.error_msg = job.error_msg if job else "Unknown error"
                    db_item.updated_at = datetime.utcnow()
                    db_batch.status = "error"
                    db_batch.error_msg = (f"Chapter {db_item.chapter_number} failed: "
                                          f"{db_item.error_msg}")
                    db_batch.updated_at = datetime.utcnow()
                db3.commit()
                item.status = db_item.status
                batch.status = db_batch.status
            finally:
                safe_close(db3)

            if batch.status == "error":
                break

        if batch.status != "error" and batch.status != "cancelled":
            _set_batch_status(batch_id, "done")

    except Exception as e:
        logger.exception(f"Batch {batch_id} failed: {e}")
        _set_batch_status(batch_id, "error", error_msg=str(e))
    finally:
        safe_close(db)


def _find_or_create_novel(db, novel_title: Optional[str], novel_index_url: Optional[str]) -> Optional[Novel]:
    if not novel_title:
        return None
    novel = db.query(Novel).filter(Novel.title == novel_title).first()
    if not novel:
        novel = Novel(title=novel_title, source_index_url=novel_index_url)
        db.add(novel)
        db.flush()
    elif novel_index_url and not novel.source_index_url:
        novel.source_index_url = novel_index_url
    return novel


def process_job(job_id: str):
    db = SessionLocal()
    try:
        job = db.query(Job).filter(Job.id == job_id).first()
        if not job:
            return

        if _shutdown_requested.is_set():
            _set_status(job_id, "error", error_msg="Server shutting down.")
            return

        # Fetch
        _set_status(job_id, "fetching")
        _rate_limit_domain(job.url)

        if _shutdown_requested.is_set():
            _set_status(job_id, "error", error_msg="Server shutting down.")
            return

        try:
            html = fetch_html(job.url)
        except requests.HTTPError as e:
            code = e.response.status_code if e.response is not None else 0
            if code in (403, 429):
                _set_status(job_id, "captcha_blocked",
                            error_msg=f"HTTP {code} — the site may require captcha verification.")
                return
            _set_status(job_id, "error", error_msg=f"HTTP error {code}: {e}")
            return
        except requests.RequestException as e:
            _set_status(job_id, "error", error_msg=f"Network error: {e}")
            return

        if _shutdown_requested.is_set():
            _set_status(job_id, "error", error_msg="Server shutting down.")
            return

        # Extract (captcha detection is deferred inside extract_chapter — we try
        # to pull text first and only raise CaptchaError if extraction fails)
        _set_status(job_id, "extracting")
        try:
            chapter = extract_chapter(job.url, html)
        except CaptchaError as e:
            _set_status(job_id, "captcha_blocked", error_msg=str(e))
            return
        except ValueError as e:
            _set_status(job_id, "error", error_msg=str(e))
            return

        if _shutdown_requested.is_set():
            _set_status(job_id, "error", error_msg="Server shutting down.")
            return

        # Check for existing chapter — skip synthesis + upload if already processed
        url_hash = hashlib.sha256(job.url.encode()).hexdigest()[:16]
        existing_ch = db.query(Chapter).filter(Chapter.url_hash == url_hash).first()
        if existing_ch:
            _link_existing_job(job_id, existing_ch, chapter.novel_title,
                               chapter.novel_index_url)
            return

        # Synthesize
        _set_status(job_id, "synthesizing")

        def _on_synthesis_progress(current: int, total: int):
            pct = int(current / total * 100)
            _set_status(job_id, "synthesizing",
                        progress_pct=pct,
                        progress_msg=f"Chunk {current} of {total}")

        t0 = time.perf_counter()
        audio_path = synthesize(chapter.text, job.voice, job.rate, chapter.title,
                                progress_callback=_on_synthesis_progress)
        synthesis_duration_seconds = time.perf_counter() - t0

        if _shutdown_requested.is_set():
            _set_status(job_id, "error", error_msg="Server shutting down.")
            return

        # Save chapter record and update job
        db2 = SessionLocal()
        try:
            job2 = db2.query(Job).filter(Job.id == job_id).first()

            novel = _find_or_create_novel(db2, chapter.novel_title, chapter.novel_index_url)

            audio_duration_seconds = _get_audio_duration(str(audio_path))

            ch = Chapter(
                url_hash=url_hash,
                url=job2.url,
                voice=job2.voice,
                rate=job2.rate,
                title=chapter.title,
                word_count=chapter.word_count,
                audio_path=str(audio_path),
                next_chapter_url=chapter.next_chapter_url,
                novel_id=novel.id if novel else None,
                synthesis_duration_seconds=synthesis_duration_seconds,
                audio_duration_seconds=audio_duration_seconds,
            )
            db2.add(ch)
            db2.flush()

            if novel:
                ep = db2.query(Episode).filter(
                    Episode.novel_id == novel.id,
                    Episode.chapter_url == job2.url,
                ).first()
                if not ep:
                    ep = Episode(
                        novel_id=novel.id,
                        chapter_id=ch.id,
                        chapter_url=job2.url,
                    )
                    db2.add(ep)
                elif not ep.chapter_id:
                    ep.chapter_id = ch.id

            job2.status = "done"
            job2.chapter_id = ch.id
            job2.updated_at = datetime.utcnow()
            db2.commit()
        finally:
            safe_close(db2)

    except Exception as e:
        logger.exception(f"Unhandled error in job {job_id}: {e}")
        _set_status(job_id, "error", error_msg=f"Unexpected error: {e}")
    finally:
        safe_close(db)


def _link_existing_job(job_id: str, existing_ch: Chapter,
                       novel_title: Optional[str], novel_index_url: Optional[str]):
    """Re-link a job to an existing chapter (skip synthesis + upload)."""
    db2 = SessionLocal()
    try:
        job2 = db2.query(Job).filter(Job.id == job_id).first()
        if not job2:
            return

        novel = _find_or_create_novel(db2, novel_title, novel_index_url)
        if novel:
            ep = db2.query(Episode).filter(
                Episode.novel_id == novel.id,
                Episode.chapter_url == job2.url,
            ).first()
            if not ep:
                ep = Episode(
                    novel_id=novel.id,
                    chapter_id=existing_ch.id,
                    chapter_url=job2.url,
                )
                db2.add(ep)
            elif not ep.chapter_id:
                ep.chapter_id = existing_ch.id

        job2.status = "done"
        job2.chapter_id = existing_ch.id
        job2.updated_at = datetime.utcnow()
        db2.commit()
    except Exception:
        logger.exception("Failed to link existing chapter for job %s", job_id)
        _set_status(job_id, "error", error_msg="Failed to link existing chapter.")
    finally:
        safe_close(db2)


def enqueue_job(url: str, voice: str, rate: str) -> str:
    db = SessionLocal()
    try:
        existing = db.query(Job).filter(
            Job.url == url,
            Job.status.in_(["queued", "fetching", "extracting", "synthesizing"]),
        ).first()
        if existing:
            return existing.id

        job_id = str(uuid.uuid4())
        job = Job(id=job_id, url=url, voice=voice, rate=rate, status="queued")
        db.add(job)
        db.commit()
    finally:
        safe_close(db)

    executor.submit(process_job, job_id)
    return job_id


def shutdown():
    logger.info("Shutdown requested, signalling running tasks...")
    _shutdown_requested.set()

    def _shutdown_executor(ex, name, timeout=30):
        logger.info(f"Shutting down {name} (up to {timeout}s)...")
        ex.shutdown(wait=False, cancel_futures=True)

    _shutdown_executor(executor, "executor")
    _shutdown_executor(batch_executor, "batch_executor")
