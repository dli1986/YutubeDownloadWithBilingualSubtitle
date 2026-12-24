"""
字幕合并模块：把逐条对应的中英文 SRT 合并为双语 SRT
"""

import pysrt
import logging


logger = logging.getLogger(__name__)


class SubtitleMerger:
    """字幕合并器"""

    def merge_bilingual(self, en_srt_path: str, zh_srt_path: str, out_path: str) -> bool:
        """
        合并中英文字幕。zh SRT 由 translate_srt 按 en SRT 逐条生成（条数、时间轴一致），按序号配对。
        """
        try:
            subs_en = pysrt.open(en_srt_path, encoding='utf-8')
            subs_zh = pysrt.open(zh_srt_path, encoding='utf-8')
            
            logger.info(f"英文字幕: {len(subs_en)} 条")
            logger.info(f"中文字幕: {len(subs_zh)} 条")
            if len(subs_en) != len(subs_zh):
                logger.warning("中英文字幕条数不一致，缺少的中文行留空")

            merged = pysrt.SubRipFile()
            for i, en_sub in enumerate(subs_en):
                zh_text = subs_zh[i].text if i < len(subs_zh) else ''
                merged.append(pysrt.SubRipItem(
                    index=i + 1,
                    start=en_sub.start,
                    end=en_sub.end,
                    text=f"{en_sub.text}\n{zh_text}" if zh_text else en_sub.text,
                ))

            # 防御性终止时间钳位：确保相邻双语条目不重叠
            # （重叠会导致 libass 同时渲染多条，堆叠行数将字幕整个块推高）
            for i in range(len(merged) - 1):
                curr = merged[i]
                nxt  = merged[i + 1]
                if curr.end.ordinal > nxt.start.ordinal:
                    curr.end.ordinal = nxt.start.ordinal

            # 保存合并后的字幕
            merged.save(out_path, encoding='utf-8')
            logger.info(f"双语字幕合并完成: {out_path}, 共 {len(merged)} 条")
            return True

        except Exception as e:
            logger.error(f"字幕合并失败: {e}")
            return False
