"""
缓存管理模块
用于跟踪已处理的视频，避免重复下载和处理
"""

import json
import os
import logging
import threading
from pathlib import Path
from datetime import datetime
from typing import Dict, Optional
import hashlib


logger = logging.getLogger(__name__)


class CacheManager:
    """管理已处理视频的缓存（线程安全：流水线各阶段会并发写入）"""
    
    def __init__(self, db_file: str = "./cache/processed_videos.json"):
        self.db_file = Path(db_file)
        self.db_file.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.cache: Dict = self._load_cache()
    
    def _load_cache(self) -> Dict:
        """加载缓存数据库。文件存在但损坏时直接报错：当成空缓存继续跑会在下次保存时覆盖掉全部记录。"""
        if not self.db_file.exists():
            return {}
        try:
            with open(self.db_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        except json.JSONDecodeError as e:
            raise RuntimeError(f"缓存文件已损坏，请从备份或 git 历史恢复后再运行: {self.db_file} ({e})") from e
    
    def _save_cache(self):
        """原子写入：先写临时文件再替换，中途被打断也不会留下半个 JSON"""
        with self._lock:
            try:
                tmp = self.db_file.with_name(self.db_file.name + '.tmp')
                with open(tmp, 'w', encoding='utf-8') as f:
                    json.dump(self.cache, f, indent=2, ensure_ascii=False)
                os.replace(tmp, self.db_file)
            except Exception as e:
                logger.error(f"保存缓存失败: {e}")
    
    def get_video_id(self, url: str) -> str:
        """从URL提取或生成视频ID"""
        # 尝试从URL提取YouTube视频ID
        if "youtube.com/watch?v=" in url:
            video_id = url.split("watch?v=")[1].split("&")[0]
        elif "youtu.be/" in url:
            video_id = url.split("youtu.be/")[1].split("?")[0]
        else:
            # 如果不是标准YouTube URL，使用MD5哈希
            video_id = hashlib.md5(url.encode()).hexdigest()
        return video_id
    
    def is_processed(self, url: str) -> bool:
        """检查视频是否已处理（失败记录不算已处理，允许下次重试）"""
        video_id = self.get_video_id(url)
        entry = self.cache.get(video_id)
        return entry is not None and entry.get("status") != "failed"
    
    def mark_processed(self, url: str, metadata: Optional[Dict] = None):
        """标记视频为已处理"""
        video_id = self.get_video_id(url)
        with self._lock:
            self.cache[video_id] = {
                "url": url,
                "processed_at": datetime.now().isoformat(),
                "metadata": metadata or {}
            }
            self._save_cache()
    
    def mark_failed(self, url: str, error: str):
        """标记视频处理失败"""
        video_id = self.get_video_id(url)
        with self._lock:
            self.cache[video_id] = {
                "url": url,
                "failed_at": datetime.now().isoformat(),
                "error": error,
                "status": "failed"
            }
            self._save_cache()

    def mark_unavailable(self, url: str, reason: str):
        """标记为永久不可下载（如会员专属）：is_processed 视为已处理，不再重试"""
        video_id = self.get_video_id(url)
        with self._lock:
            self.cache[video_id] = {
                "url": url,
                "failed_at": datetime.now().isoformat(),
                "error": reason,
                "status": "unavailable"
            }
            self._save_cache()

    def update_metadata(self, video_id: str, **fields):
        """更新已有条目的 metadata 字段并保存（条目不存在时忽略）"""
        with self._lock:
            if video_id not in self.cache:
                return
            self.cache[video_id].setdefault('metadata', {}).update(fields)
            self._save_cache()

    def mark_uploaded(self, url: str, bvid: str):
        """标记视频已上传到B站"""
        self.update_metadata(self.get_video_id(url), upload_status='uploaded', bvid=bvid,
                             uploaded_at=datetime.now().isoformat())

    def mark_upload_failed(self, url: str, error: str):
        """标记视频上传B站失败"""
        self.update_metadata(self.get_video_id(url), upload_status='upload_failed', upload_error=error)
    
    def get_statistics(self) -> Dict:
        """获取缓存统计信息"""
        total = len(self.cache)
        successful = sum(1 for entry in self.cache.values() if not entry.get("status"))
        failed = sum(1 for entry in self.cache.values() if entry.get("status") == "failed")
        
        return {
            "total": total,
            "successful": successful,
            "failed": failed
        }
