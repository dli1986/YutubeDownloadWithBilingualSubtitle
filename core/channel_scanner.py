"""
Channel Scanner — 启动时扫描订阅频道，发现新的、符合时长要求的视频。

用法（channels.yaml）：
  channels:
    - id: "UCxxxxxxxxxxxxxx"      # YouTube channel ID 或 @handle
      type: "tech"                # 对应 config.yaml video_types 的键
      min_duration_mins: 20       # 最短时长（分钟），默认 20
      # archive_file 可不填，默认 ./cache/channel_<id>.archive

增量策略（两阶段）：
  第一次运行（无 archive 文件）：
    → 拉取频道当前所有视频 ID，全部写入 archive，不加入处理队列。
    → 效果：以"今天"为起点，此后才发布的视频才会被自动发现。

  后续每次运行（archive 已存在）：
    → 拉取最新 200 条元数据，跳过 archive 中已有的 ID。
    → 返回的新 ID 立即追加写入 archive（防止下次重复入队）。
    → 将新视频加入处理队列，走完整下载→转录→翻译→嵌入流程。

两级去重：
  archive  → "已扫描/已入队"（即使处理失败也不会重复入队）
  cache    → "已成功完成全流程"（由 cache_manager 管理）
"""

import os
import logging
import yaml
import yt_dlp
from pathlib import Path
from typing import List, Dict, Optional

logger = logging.getLogger(__name__)

# yt-dlp 内置时长过滤表达式
_MIN_SECS = lambda mins: mins * 60


def _inject_cookies(opts: dict, config: dict) -> dict:
    """将 cookies 配置注入 yt-dlp opts（复用，避免重复代码）。"""
    dl_cfg = config.get('downloader', {})
    if dl_cfg.get('force_ipv4'):
        opts['source_address'] = '0.0.0.0'
    browser = dl_cfg.get('cookies_from_browser')
    if browser:
        profile = dl_cfg.get('cookies_from_browser_profile')
        opts['cookiesfrombrowser'] = (browser, profile, None, None) if profile else (browser,)
    elif dl_cfg.get('cookies_file'):
        opts['cookiefile'] = dl_cfg['cookies_file']
    return opts


def _build_scan_opts(config: dict, archive_file: str, min_secs: int) -> dict:
    """
    构造增量扫描用 yt-dlp opts：
    - extract_flat=True：仅读元数据，不进入单视频页，极快
    - download_archive：yt-dlp 读取此文件来过滤已知 ID（不写入）
    - match_filter：在 yt-dlp 层面预过滤时长，减少返回条目
    - playlistend=200：只看最新 200 条，正常频道更新频率下足够覆盖两次运行之间的新内容
    """
    opts = {
        'quiet':            True,
        'no_warnings':      True,
        'extract_flat':     True,
        'skip_download':    True,
        'download_archive': archive_file,
        'match_filter':     yt_dlp.utils.match_filter_func(f"duration >= {min_secs}"),
        'playlistend':      200,
    }
    return _inject_cookies(opts, config)


def _mark_existing_as_seen(config: dict, url: str, archive_file: str) -> int:
    """
    【首次运行 bootstrap】
    扫描频道当前所有视频，将 ID 全部写入 archive，但不加入处理队列。
    这样"今天"就成为追踪起点，此后发布的视频才会在下次运行时被发现。

    不加 match_filter / playlistend 限制，尽量覆盖全部历史，
    避免遗漏导致历史视频在下次运行时意外入队。
    """
    opts = {
        'quiet':        True,
        'no_warnings':  True,
        'extract_flat': True,
        'skip_download': True,
        'playlistend':  2000,   # 足够覆盖绝大多数频道的全部历史
    }
    _inject_cookies(opts, config)

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
        entries = (info or {}).get('entries') or []
        count = 0
        with open(archive_file, 'w', encoding='utf-8') as f:
            for entry in entries:
                if entry and entry.get('id'):
                    f.write(f"youtube {entry['id']}\n")
                    count += 1
        return count
    except Exception as e:
        logger.warning(f"  初始化 archive 失败: {e}")
        return 0


def _append_to_archive(archive_file: str, video_ids: List[str]) -> None:
    """
    将本次扫描发现的新视频 ID 追加写入 archive。

    重要：yt-dlp 在 download=False 时只读 archive、不写入。
    必须手动追加，否则下次运行会重复返回同一批视频。
    """
    with open(archive_file, 'a', encoding='utf-8') as f:
        for vid_id in video_ids:
            f.write(f"youtube {vid_id}\n")


def _create_backfill_queue(config: dict, url: str, queue_file: str,
                            cache_manager, min_secs: int) -> int:
    """
    【首次启用 backfill】创建回填队列文件。
    拉取频道完整历史（最旧优先），过滤掉 cache 中已处理的，写入队列文件。
    队列文件格式与 archive 相同：每行 "youtube <video_id>"
    """
    opts = {
        'quiet':          True,
        'no_warnings':    True,
        'extract_flat':   True,
        'skip_download':  True,
        'playlistreverse': True,   # 最旧优先
        'playlistend':    10000,
        'match_filter':   yt_dlp.utils.match_filter_func(f"duration >= {min_secs}"),
    }
    _inject_cookies(opts, config)

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
        entries = (info or {}).get('entries') or []

        queued = []
        for entry in entries:
            if not entry:
                continue
            vid_id = entry.get('id')
            if not vid_id:
                continue
            # flat 模式下 match_filter 不可靠，在 Python 层显式过滤时长
            # （与常规扫描保持一致：duration=None 的私有/直播视频不过滤）
            duration = entry.get('duration') or 0
            if duration and duration < min_secs:
                continue
            vid_url = f"https://www.youtube.com/watch?v={vid_id}"
            if not cache_manager.is_processed(vid_url):
                queued.append(vid_id)

        with open(queue_file, 'w', encoding='utf-8') as f:
            for vid_id in queued:
                f.write(f"youtube {vid_id}\n")

        return len(queued)
    except Exception as e:
        logger.warning(f"  创建回填队列失败: {e}")
        return 0


def _pop_from_backfill_queue(queue_file: str, cache_manager,
                              ch_id: str, ch_type: str) -> Optional[Dict]:
    """
    从回填队列中取出第一个未处理的视频，同时清理已处理的条目，更新队列文件。
    返回 video_entry dict，若队列已空则返回 None。
    """
    if not os.path.exists(queue_file):
        return None

    with open(queue_file, encoding='utf-8') as f:
        lines = [l.strip() for l in f if l.strip()]

    remaining = []
    picked = None

    for line in lines:
        parts = line.split()
        vid_id = parts[-1] if parts else ''
        if not vid_id:
            continue
        vid_url = f"https://www.youtube.com/watch?v={vid_id}"

        if cache_manager.is_processed(vid_url):
            pass   # 已处理，从队列中清除（不写回）
        elif picked is None:
            picked = {
                'url':        vid_url,
                'type':       ch_type,
                'channel_id': ch_id,
                'note':       f'backfill:{ch_id}',
            }
            # 已消费，不写回
        else:
            remaining.append(line)   # 保留待后续运行

    # 回写剩余队列
    with open(queue_file, 'w', encoding='utf-8') as f:
        for line in remaining:
            f.write(line + '\n')

    return picked


def channel_safe_id(channel_id: str) -> str:
    """频道 id/@handle 转换为文件名安全形式，与 archive/backfill_queue 文件名约定保持一致。"""
    return channel_id.lstrip('@').replace('/', '_')


def archive_path_for_channel(cache_dir: str, channel_id: str) -> str:
    """返回频道对应的 archive 文件路径（约定：channel_<safe_id>.archive）。"""
    return os.path.join(cache_dir, f"channel_{channel_safe_id(channel_id)}.archive")


def backfill_queue_path_for_channel(cache_dir: str, channel_id: str) -> str:
    """返回频道对应的 backfill_queue 文件路径（约定：channel_<safe_id>.backfill_queue）。"""
    return os.path.join(cache_dir, f"channel_{channel_safe_id(channel_id)}.backfill_queue")


def remove_from_archive(archive_file: str, video_id: str) -> bool:
    """
    从 archive 中移除指定 video_id，使其能被下次常规扫描重新发现。
    用于视频处理失败后的自动清理，避免永久卡死、需要人工介入。
    """
    if not os.path.exists(archive_file):
        return False
    with open(archive_file, encoding='utf-8') as f:
        lines = [l.rstrip('\n') for l in f if l.strip()]
    target = f"youtube {video_id}"
    remaining = [l for l in lines if l.strip() != target]
    if len(remaining) == len(lines):
        return False
    with open(archive_file, 'w', encoding='utf-8') as f:
        for l in remaining:
            f.write(l + '\n')
    return True


def requeue_backfill_entry(queue_file: str, video_id: str) -> bool:
    """
    将失败的视频重新插回 backfill 队列最前面一行，使其能在下次运行时被重新弹出处理。
    backfill 队列"弹出即消费、不写回"，失败后必须手动/自动插回，否则会永久丢失。
    """
    if not os.path.exists(queue_file):
        return False
    with open(queue_file, encoding='utf-8') as f:
        lines = [l.rstrip('\n') for l in f if l.strip()]
    target = f"youtube {video_id}"
    if target in lines:
        return True   # 已经在队列中，无需重复插入
    with open(queue_file, 'w', encoding='utf-8') as f:
        f.write(target + '\n')
        for l in lines:
            f.write(l + '\n')
    return True


def _channel_url(channel_id: str) -> str:
    """将 channel_id 或 @handle 转为视频列表 URL。"""
    if channel_id.startswith('@'):
        return f"https://www.youtube.com/{channel_id}/videos"
    elif channel_id.startswith('UC'):
        return f"https://www.youtube.com/channel/{channel_id}/videos"
    else:
        # 兼容直接传 URL 的情况
        return channel_id


def scan_channels(config: dict, channels_file: str = './channels.yaml',
                  cache_manager=None) -> List[Dict]:
    """
    扫描所有订阅频道，返回新视频的 video_entry 列表。
    每个 entry 格式与 videos.txt 解析结果一致：
      {'url': ..., 'type': ..., 'note': ...}

    两阶段增量策略：
      首次（无 archive）→ bootstrap，将现有视频全部标记为已见，返回 []
      后续运行       → 只返回 archive 中没有的新视频，并立即写入 archive
    """
    if not os.path.exists(channels_file):
        logger.debug(f"channels.yaml 不存在，跳过频道扫描: {channels_file}")
        return []

    try:
        with open(channels_file, encoding='utf-8') as f:
            data = yaml.safe_load(f)
    except Exception as e:
        logger.error(f"channels.yaml 解析失败: {e}")
        return []

    channels = data.get('channels', [])
    if not channels:
        return []

    cache_dir = config.get('cache', {}).get('cache_dir', './cache')
    Path(cache_dir).mkdir(parents=True, exist_ok=True)

    new_entries: List[Dict] = []

    try:
        for ch in channels:
            ch_id = str(ch.get('id', '')).strip()
            if not ch_id:
                logger.warning("channels.yaml 中有条目缺少 id，跳过")
                continue

            ch_type  = ch.get('type', 'general')
            min_mins = int(ch.get('min_duration_mins', 15))
            min_secs = _MIN_SECS(min_mins)

            # 每个 channel 独立一个 archive 文件
            safe_id      = ch_id.lstrip('@').replace('/', '_')
            archive_file = ch.get('archive_file') or \
                           os.path.join(cache_dir, f"channel_{safe_id}.archive")

            url = _channel_url(ch_id)

            # ── 首次运行：archive 不存在 ────────────────────────────────────
            if not os.path.exists(archive_file):
                logger.info(f"  首次订阅 {ch_id}：标记当前所有历史视频为已见，今后仅追踪新视频...")
                count = _mark_existing_as_seen(config, url, archive_file)
                logger.info(f"  初始化完成（标记了 {count} 条历史视频），下次运行起开始追踪新视频")
                continue   # 本次不入队任何视频

            # ── 后续运行：archive 已存在，只看新视频 ────────────────────────
            logger.info(f"  扫描频道: {ch_id}  type={ch_type}  min={min_mins}min")
            try:
                opts = _build_scan_opts(config, archive_file, min_secs)
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=False)

                if not info:
                    logger.warning(f"  频道 {ch_id} 返回空结果")
                    continue

                entries    = info.get('entries') or []
                found_ids  = []
                members_only = 0

                for entry in entries:
                    if not entry:
                        continue
                    vid_id   = entry.get('id')
                    if not vid_id:
                        continue
                    duration = entry.get('duration') or 0
                    # flat-playlist 下私有/直播视频 duration 可能为 None，跳过
                    if duration and duration < min_secs:
                        continue
                    # 会员专属：不入队也不写 archive，每次扫描重新判断，转公开（会员抢先看）后自然入队
                    if entry.get('availability') == 'subscriber_only':
                        members_only += 1
                        continue
                    vid_url = f"https://www.youtube.com/watch?v={vid_id}"
                    new_entries.append({
                        'url':        vid_url,
                        'type':       ch_type,
                        'channel_id': ch_id,
                        'note': f"channel:{ch_id}  title:{entry.get('title', '')}",
                    })
                    found_ids.append(vid_id)

                # !! 关键：yt-dlp 在 download=False 时不写 archive，必须手动追加
                # 立即写入，确保下次运行不会重复入队（即使本次处理失败）
                if found_ids:
                    _append_to_archive(archive_file, found_ids)

                skipped_note = f"（跳过 {members_only} 个会员专属）" if members_only else ""
                logger.info(f"  → {ch_id}: 新增 {len(found_ids)} 个视频入队{skipped_note}")

            except (KeyboardInterrupt, SystemExit):
                raise
            except Exception as e:
                logger.warning(f"  扫描频道 {ch_id} 失败: {e}")
                continue

            # ── Backfill：每次从历史队列中取一个旧视频 ──────────────────────
            if ch.get('backfill', False) and cache_manager is not None:
                backfill_per_run = int(ch.get('backfill_per_run', 1))
                queue_file = ch.get('backfill_queue_file') or \
                             os.path.join(cache_dir, f"channel_{safe_id}.backfill_queue")

                # 首次启用 backfill：建立历史队列
                if not os.path.exists(queue_file):
                    logger.info(f"  [{ch_id}] 首次启用 backfill，正在建立历史队列（最旧优先）...")
                    count = _create_backfill_queue(config, url, queue_file, cache_manager, min_secs)
                    logger.info(f"  [{ch_id}] 回填队列建立完成，共 {count} 个历史视频待回填")

                for _ in range(backfill_per_run):
                    entry = _pop_from_backfill_queue(queue_file, cache_manager, ch_id, ch_type)
                    if entry:
                        new_entries.append(entry)
                        logger.info(f"  [{ch_id}] backfill 入队: {entry['url']}")
                    else:
                        logger.info(f"  [{ch_id}] backfill 队列已空，全部历史视频均已处理")
                        break
            # ────────────────────────────────────────────────────────────────

    except (KeyboardInterrupt, SystemExit):
        # scan_channels() 本身被中断：new_entries 里已收集但还没来得及返回给 process_all()
        # 处理的条目，其 archive/backfill_queue 已经被标记为"已见/已消费"，必须在这里原地释放，
        # 否则下次扫描会把它们当成"已处理"而永远发现不了。
        if new_entries:
            logger.warning(f"扫描中断，释放已发现但未及处理的 {len(new_entries)} 个视频，避免下次扫描丢失...")
            for entry in new_entries:
                ch_id_e = entry.get('channel_id')
                if not ch_id_e:
                    continue
                vid_id = entry['url'].split('watch?v=')[-1]
                if entry.get('note', '').startswith('backfill:'):
                    requeue_backfill_entry(backfill_queue_path_for_channel(cache_dir, ch_id_e), vid_id)
                else:
                    remove_from_archive(archive_path_for_channel(cache_dir, ch_id_e), vid_id)
        raise

    logger.info(f"频道扫描完成，共新增 {len(new_entries)} 个视频入队")
    return new_entries
