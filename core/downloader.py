"""
视频下载模块
使用yt-dlp下载YouTube视频和字幕，包含延迟机制避免SABR限制
"""

import os
import json
import time
import random
import shutil
import logging
from pathlib import Path
from typing import Dict, Optional
import yt_dlp


logger = logging.getLogger(__name__)


class MembersOnlyError(Exception):
    """会员专属视频：非会员无法下载，重试没有意义。"""


def _json3_end_seconds(path: str) -> float:
    with open(path, encoding='utf-8') as f:
        events = [e for e in json.load(f).get('events', []) if e.get('segs')]
    return max((e.get('tStartMs', 0) + e.get('dDurationMs', 0) for e in events), default=0) / 1000


class VideoDownloader:
    """YouTube视频下载器"""
    
    def __init__(self, config: Dict):
        self.config = config.get('downloader', {})
        self.cache_dir = config.get('cache', {}).get('cache_dir', './cache')
        self.min_delay = self.config.get('min_delay', 30)   # 随机延迟下限（秒）
        self.max_delay = self.config.get('max_delay', 90)   # 随机延迟上限（秒）
        self.max_retries = self.config.get('max_retries', 3)
        self.http_retries = self.config.get('http_retries', 10)  # 单次尝试内 yt-dlp 的 HTTP/分片重试次数
        self.retry_delay = 30  # 失败重试延迟（秒）
        self.last_download_time = 0
        
        # 确保缓存目录存在
        Path(self.cache_dir).mkdir(parents=True, exist_ok=True)

    def _apply_cookies(self, ydl_opts: dict) -> dict:
        """
        注入认证凭据（优先直接读浏览器，其次 cookies 文件）
        直接读浏览器：无需导出文件，yt-dlp 运行时临时读取，不落盘
        """
        browser = self.config.get('cookies_from_browser')  # e.g. 'firefox'
        if browser:
            profile = self.config.get('cookies_from_browser_profile')  # profile 名或完整路径
            if profile:
                ydl_opts['cookiesfrombrowser'] = (browser, profile, None, None)
                logger.debug(f"使用浏览器 cookies: {browser} / profile={profile}")
            else:
                ydl_opts['cookiesfrombrowser'] = (browser,)
                logger.debug(f"使用浏览器 cookies: {browser} (默认 profile)")
        elif self.config.get('cookies_file'):
            ydl_opts['cookiefile'] = self.config['cookies_file']
            logger.debug(f"使用 cookies 文件: {self.config['cookies_file']}")
        return ydl_opts

    def _apply_wpc(self, ydl_opts: dict) -> dict:
        """注入 WPC provider 配置（真实浏览器 PO Token，解决 html5_generate_content_po_token 实验 403）"""
        wpc_path = self.config['wpc_browser_path']
        ea = ydl_opts.setdefault('extractor_args', {})
        ea['youtubepot-wpc'] = {'browser_path': [wpc_path]}
        # bgutil plugin has higher priority in yt-dlp; point it to a refused port so WPC is used
        ea.setdefault('youtubepot-bgutilhttp', {})['base_url'] = 'http://127.0.0.1:9'
        logger.info(f"PO Token provider: WPC (browser={wpc_path})")
        return ydl_opts

    def _wait_if_needed(self):
        """
        随机等待30-90秒（方案C），模拟人类行为，降低速率限制触发概率
        """
        current_time = time.time()
        time_since_last = current_time - self.last_download_time

        jitter_delay = random.uniform(self.min_delay, self.max_delay)

        if time_since_last < jitter_delay:
            wait_time = jitter_delay - time_since_last
            logger.info(f"等待 {wait_time:.0f} 秒避免速率限制 (随机间隔 {jitter_delay:.0f}s)...")
            time.sleep(wait_time)

        self.last_download_time = time.time()

    def _prefer_auto_if_partial(self, ydl_opts: dict, url: str, manual_json3: str,
                                duration: Optional[float]):
        """人工字幕只覆盖视频前一小段时（常见于儿歌合集只做了第一首），改用覆盖全片的自动字幕。"""
        if not duration:
            return
        manual_cov = _json3_end_seconds(manual_json3) / duration
        if manual_cov >= 0.5:
            return
        auto_dir = os.path.join(os.path.dirname(manual_json3), 'auto')
        opts = {**ydl_opts, 'skip_download': True, 'writesubtitles': False, 'writeautomaticsub': True,
                'subtitleslangs': ['en'], 'subtitlesformat': 'json3',
                'outtmpl': os.path.join(auto_dir, '%(id)s.%(ext)s')}
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.extract_info(url, download=True)
            auto_json3 = os.path.join(auto_dir, os.path.basename(manual_json3))
            auto_cov = _json3_end_seconds(auto_json3) / duration
            if auto_cov >= max(0.5, 2 * manual_cov):
                os.replace(auto_json3, manual_json3)
                logger.info(f"人工字幕只覆盖视频的 {manual_cov:.0%}，改用自动字幕（覆盖 {auto_cov:.0%}）")
        except Exception as e:
            logger.warning(f"人工字幕只覆盖 {manual_cov:.0%}，获取自动字幕失败，继续用人工字幕: {e}")
        finally:
            shutil.rmtree(auto_dir, ignore_errors=True)
    
    def download_all(self, url: str, video_id: str) -> Dict:
        """
        单次 yt-dlp 调用同时下载视频和字幕（方案B）
        避免两次独立请求，节省等待时间，降低被检测概率
        返回下载结果字典
        """
        output_dir = os.path.join(self.cache_dir, video_id)
        Path(output_dir).mkdir(parents=True, exist_ok=True)

        results = {
            'video': None,
            'subtitles': {},
            'info': None
        }

        self._wait_if_needed()

        # 根据配置构建 format 字符串
        video_quality = self.config.get('video_quality', 'bestvideo+bestaudio/best')
        if video_quality == '1080p':
            format_str = 'bestvideo[height<=1080]+bestaudio/best[height<=1080]'
        elif video_quality == '720p':
            format_str = 'bestvideo[height<=720]+bestaudio/best[height<=720]'
        elif video_quality == '480p':
            format_str = 'bestvideo[height<=480]+bestaudio/best[height<=480]'
        elif video_quality == 'best':
            format_str = 'bestvideo+bestaudio/best'
        else:
            format_str = video_quality

        download_subs = self.config.get('download_original_subtitles', True)

        ydl_opts = {
            'format': format_str,
            "ratelimit": 1_500_000,           # 约 1.5MB/s
            'outtmpl': os.path.join(output_dir, '%(id)s.%(ext)s'),
            'merge_output_format': 'mp4',
            # 同步下载英文字幕 - 优先人工字幕，fallback 自动 CC
            'writesubtitles': download_subs,
            'writeautomaticsub': download_subs,
            'subtitleslangs': ['en'],
            # json3 提供逐字时间戳，可重建无重叠句子段；srv3/vtt 作为降级备选
            'subtitlesformat': 'json3/srv3/vtt',
            # 不指定 player_client：mweb/web 已被强制 SABR，交给 yt-dlp 默认客户端（登录态为 tv_downgraded，无需 PO Token）
            # 启用 Node.js 运行时以解决 n-challenge（EJS）
            # Python API 格式：{runtime: {config}}，空字典表示使用默认配置
            'js_runtimes': {'node': {}},
            # 从 GitHub 自动下载 EJS challenge solver 脚本（首次运行时下载并缓存）
            'remote_components': ['ejs:github'],
            'noplaylist': True,           # 忽略 URL 中的 &list= 参数，只下载单个视频
            # 有限重试：网络持续卡住时让本视频失败，由 main 放回队列下次再试
            'retries': self.http_retries,
            'fragment_retries': self.http_retries,
            'file_access_retries': 5,
            'socket_timeout': 60,
            # 分块下载（字节范围请求）：网络被限速/间歇性掉线时，失败只丢当前分块而非整个文件，
            # 也让"断点续传"真正生效（观察到不分块时经常 "Unable to resume" 从头计进度）
            'http_chunk_size': 5 * 1024 * 1024,  # 5MB/块
            'quiet': False,
            'no_warnings': False,
            'http_headers': {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                'Accept-Language': 'en-us,en;q=0.5',
                'Sec-Fetch-Mode': 'navigate',
            },
        }

        if self.config.get('proxy'):
            ydl_opts['proxy'] = self.config['proxy']
        if self.config.get('force_ipv4'):
            ydl_opts['source_address'] = '0.0.0.0'
        self._apply_cookies(ydl_opts)

        pot_provider = self.config.get('pot_provider', 'bgutil')
        if pot_provider == 'wpc':
            self._apply_wpc(ydl_opts)
        else:
            logger.debug("PO Token provider: bgutil")

        for attempt in range(self.max_retries):
            try:
                logger.info(f"下载视频+字幕 (尝试 {attempt + 1}/{self.max_retries})...")
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    dl_info = ydl.extract_info(url, download=True)

                actual_id = dl_info['id']

                # 填充视频元数据
                results['info'] = {
                    'id': dl_info.get('id'),
                    'title': dl_info.get('title'),
                    'duration': dl_info.get('duration'),
                    'description': dl_info.get('description'),
                    'uploader': dl_info.get('uploader'),
                    'uploader_id': dl_info.get('uploader_id'),   # e.g. '@SuperSimplePlay'
                    'upload_date': dl_info.get('upload_date'),
                }

                # 验证视频文件
                video_path = os.path.join(output_dir, f"{actual_id}.mp4")
                if os.path.exists(video_path) and os.path.getsize(video_path) > 0:
                    results['video'] = video_path
                    logger.info(f"视频下载成功: {video_path}")
                else:
                    raise Exception("视频文件不存在或为空")

                # 检查字幕文件（优先 json3，fallback srv3/vtt）
                if download_subs:
                    subtitle_file = os.path.join(output_dir, f"{actual_id}.en.json3")
                    if not os.path.exists(subtitle_file):
                        subtitle_file = os.path.join(output_dir, f"{actual_id}.en.srv3")
                    if not os.path.exists(subtitle_file):
                        subtitle_file = os.path.join(output_dir, f"{actual_id}.en.vtt")
                    if os.path.exists(subtitle_file):
                        available_subs = dl_info.get('subtitles', {})
                        is_manual = 'en' in available_subs
                        sub_type = "人工字幕" if is_manual else "自动字幕(CC)"
                        ext = os.path.splitext(subtitle_file)[1]
                        results['subtitles']['en'] = subtitle_file
                        logger.info(f"✓ en {sub_type}下载成功 ({ext}): {subtitle_file}")
                        if is_manual and ext == '.json3':
                            self._prefer_auto_if_partial(ydl_opts, url, subtitle_file, dl_info.get('duration'))
                    else:
                        logger.warning("✗ 未找到英文字幕（视频无字幕或字幕未生成）")
                        results['subtitles']['en'] = None

                return results

            except Exception as e:
                logger.error(f"下载失败 (尝试 {attempt + 1}): {str(e)}")
                if 'members-only content' in str(e):
                    raise MembersOnlyError(str(e)) from e
                if attempt < self.max_retries - 1:
                    wait_time = self.retry_delay * (2 ** attempt)
                    logger.info(f"等待 {wait_time}s 后重试...")
                    time.sleep(wait_time)

        return results
