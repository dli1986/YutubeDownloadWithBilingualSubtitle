"""
Media file cleanup module.

Deletes large video/audio files from the cache and output directories that
are older than the configured retention period (default: 30 days).

What is deleted
---------------
cache/<video_id>/<video_id>.{mp4,webm,mkv,m4a,wav}
    The original downloaded video/audio.  Large (50–350 MB each).

output/<type>/<video_id>/<title>.bilingual.mp4
output/<type>/<video_id>/<title>.bilingual.mp4.cover.jpg
    The processed output video and its cover thumbnail.

What is NEVER deleted
---------------------
cache/processed_videos.json          — the deduplication database
cache/channel_*.archive              — yt-dlp channel download history
cache/channel_*.backfill_queue       — channel backfill state
cache/bili_cookies.json              — Bilibili auth cookie
cache/<video_id>/<video_id>.en.json3 — Whisper / YouTube transcript (small,
                                       needed by --reprocess-subtitle)
cache/<video_id>/subtitle.en.srt     — English subtitle (needed by reprocess)
cache/<video_id>/subtitle.zh.srt     — Chinese subtitle
output/<type>/<video_id>/*.srt       — subtitle copies in output

Cache safety guarantee
-----------------------
The deduplication check (is_processed / mark_processed) reads only from
processed_videos.json, which is never touched.  Deleting the video file
from the cache folder does NOT cause the video to be re-downloaded on the
next run.

Age reference
-------------
Age is computed from the ``processed_at`` timestamp stored in
processed_videos.json.  This is more reliable than filesystem mtime and
correctly reflects when the pipeline finished for each video.
"""

import json
import logging
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Optional

logger = logging.getLogger(__name__)

# Extensions that are large and safe to remove once the video is processed.
_VIDEO_AUDIO_EXTS = {'.mp4', '.webm', '.mkv', '.m4a', '.wav', '.mp3', '.ts', '.avi'}

# Files in the cache root that must never be deleted.
_CACHE_ROOT_KEEP = {'processed_videos.json', 'bili_cookies.json'}


def _parse_iso(ts: str) -> Optional[datetime]:
    """Parse an ISO-8601 timestamp string to an aware datetime (UTC)."""
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def cleanup_old_media(config: dict, dry_run: bool = False) -> Dict[str, int]:
    """
    Remove large media files older than ``cache.media_retention_days`` days.

    Parameters
    ----------
    config:
        The loaded application config dict (from config.yaml).
    dry_run:
        If True, log what would be deleted without actually deleting.

    Returns
    -------
    dict with keys ``files_deleted``, ``bytes_freed``, ``errors``.
    """
    retention_days: int = int(
        config.get('cache', {}).get('media_retention_days', 30)
    )
    if retention_days <= 0:
        logger.debug("media_retention_days <= 0, cleanup skipped")
        return {'files_deleted': 0, 'bytes_freed': 0, 'errors': 0}

    cache_dir  = Path(config.get('cache', {}).get('cache_dir',  './cache'))
    output_dir = Path(config.get('cache', {}).get('output_dir', './output'))
    db_file    = Path(config.get('cache', {}).get('db_file', './cache/processed_videos.json'))

    cutoff = datetime.now(tz=timezone.utc) - timedelta(days=retention_days)

    # Load processed_videos.json to use processed_at as the age reference.
    processed: dict = {}
    if db_file.exists():
        try:
            with open(db_file, encoding='utf-8') as f:
                processed = json.load(f)
        except Exception as exc:
            logger.warning(f"cleanup: could not read {db_file}: {exc}")

    # Build video_id → processed_at lookup.
    video_age: Dict[str, datetime] = {}
    for video_id, entry in processed.items():
        ts = entry.get('processed_at') or entry.get('failed_at', '')
        dt = _parse_iso(ts)
        if dt:
            video_age[video_id] = dt

    stats = {'files_deleted': 0, 'bytes_freed': 0, 'errors': 0}
    prefix = "[DRY-RUN] " if dry_run else ""

    # ── 1. Cache directory: delete video/audio files per video_id ─────────────
    if cache_dir.exists():
        for video_dir in cache_dir.iterdir():
            if not video_dir.is_dir():
                continue

            video_id = video_dir.name
            age_dt = video_age.get(video_id)

            for f in video_dir.iterdir():
                if not f.is_file():
                    continue
                if f.suffix.lower() not in _VIDEO_AUDIO_EXTS:
                    continue

                # Determine age: prefer processed_at, fall back to file mtime.
                if age_dt:
                    file_age_dt = age_dt
                else:
                    mtime = f.stat().st_mtime
                    file_age_dt = datetime.fromtimestamp(mtime, tz=timezone.utc)

                if file_age_dt >= cutoff:
                    continue  # recent enough, keep

                size = f.stat().st_size
                logger.info(
                    f"{prefix}删除缓存视频: cache/{video_id}/{f.name} "
                    f"({size / 1_048_576:.1f} MB, "
                    f"处理于 {file_age_dt.strftime('%Y-%m-%d')})"
                )
                if not dry_run:
                    try:
                        f.unlink()
                        stats['files_deleted'] += 1
                        stats['bytes_freed']   += size
                    except Exception as exc:
                        logger.warning(f"cleanup: 删除失败 {f}: {exc}")
                        stats['errors'] += 1
                else:
                    stats['files_deleted'] += 1
                    stats['bytes_freed']   += size

    # ── 2. Output directory: delete .mp4 and .cover.jpg under type/video_id ──
    if output_dir.exists():
        for type_dir in output_dir.iterdir():
            if not type_dir.is_dir():
                continue
            for video_id_dir in type_dir.iterdir():
                if not video_id_dir.is_dir():
                    continue

                video_id = video_id_dir.name
                age_dt = video_age.get(video_id)

                for f in video_id_dir.iterdir():
                    if not f.is_file():
                        continue

                    # Keep .srt files (small, useful to keep).
                    name_lower = f.name.lower()
                    if name_lower.endswith('.srt'):
                        continue
                    # Delete .mp4, .mp4.cover.jpg, .webm, etc.
                    ext = Path(name_lower.removesuffix('.cover.jpg')).suffix
                    if ext not in _VIDEO_AUDIO_EXTS and not name_lower.endswith('.cover.jpg'):
                        continue

                    if age_dt:
                        file_age_dt = age_dt
                    else:
                        mtime = f.stat().st_mtime
                        file_age_dt = datetime.fromtimestamp(mtime, tz=timezone.utc)

                    if file_age_dt >= cutoff:
                        continue

                    size = f.stat().st_size
                    logger.info(
                        f"{prefix}删除输出视频: output/{type_dir.name}/{video_id}/{f.name} "
                        f"({size / 1_048_576:.1f} MB, "
                        f"处理于 {file_age_dt.strftime('%Y-%m-%d')})"
                    )
                    if not dry_run:
                        try:
                            f.unlink()
                            stats['files_deleted'] += 1
                            stats['bytes_freed']   += size
                        except Exception as exc:
                            logger.warning(f"cleanup: 删除失败 {f}: {exc}")
                            stats['errors'] += 1
                    else:
                        stats['files_deleted'] += 1
                        stats['bytes_freed']   += size

    # ── 3. Summary ─────────────────────────────────────────────────────────────
    freed_gb = stats['bytes_freed'] / 1_073_741_824
    if stats['files_deleted'] > 0:
        verb = "将释放" if dry_run else "已释放"
        logger.info(
            f"{prefix}媒体文件清理完成: "
            f"删除 {stats['files_deleted']} 个文件, "
            f"{verb} {freed_gb:.2f} GB 空间 "
            f"(保留策略: 最近 {retention_days} 天)"
        )
    else:
        logger.info(
            f"媒体文件清理: 无需清理 (保留策略: 最近 {retention_days} 天以内的文件均保留)"
        )

    if stats['errors']:
        logger.warning(f"cleanup: {stats['errors']} 个文件删除失败，请检查日志")

    return stats
