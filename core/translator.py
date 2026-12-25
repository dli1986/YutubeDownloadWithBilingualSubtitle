"""
LLM翻译模块
通过 GitHub Copilot（默认）或本地 Ollama 翻译字幕，按视频类型调整翻译风格
"""

import re
import logging
import time
from typing import Dict, Optional
import pysrt

from .utils import join_words


logger = logging.getLogger(__name__)

_TAG_ONLY = re.compile(r'^\s*(\[[^\]]*\]\s*)+$')


def _needs_translation(text: str) -> bool:
    """[Music] 这类音效标签或不含英文字母的行，原样输出就是正确结果，无需单条重试。"""
    return bool(re.search(r'[A-Za-z]', text)) and not _TAG_ONLY.match(text)


class LLMTranslator:
    """LLM翻译器"""

    def __init__(self, config: Dict):
        self.config = config.get('translator', {})
        self.video_types_config = config.get('video_types', {})
        self.provider = self.config.get('default_provider', 'github_copilot')
        self.clients = {}
        if self.provider == 'github_copilot':
            self._init_copilot()

    def _init_copilot(self):
        try:
            import atexit
            from .providers.github_copilot import GithubCopilotProvider
            provider = GithubCopilotProvider(self.config.get('github_copilot', {}))
            if provider.initialize():
                self.clients['github_copilot'] = provider
                atexit.register(provider.shutdown)
        except Exception as e:
            logger.warning(f"GitHub Copilot客户端初始化失败: {e}")

    def get_translation_prompt(self, video_type: str, text: str) -> str:
        """根据视频类型生成翻译提示"""
        style = self.video_types_config.get(video_type, {}).get('translation_style', '准确翻译。')
        return f"""You are a professional subtitle translator. Translate each numbered English subtitle line into Simplified Chinese.
Translation style: {style}

RULES — follow exactly:
1. Output EXACTLY one line per input line with the same number: "N. Chinese translation". No explanations, no extra lines.
2. Consecutive lines are fragments of the same speech. Use the neighbouring lines as context so the Chinese reads naturally in sequence, but never merge, split or reorder lines.
3. Keep sound-effect tags like [Music] or [Applause] unchanged.
4. Use full-width Chinese punctuation (，。？！：；“”), put a space between Chinese and English words or digits, and keep proper nouns, brand names and technical terms (AI, API, GPU, Python, ...) in English.
5. Address the audience with 你, not 您, unless the speaker is explicitly formal.

{text}

Translation:"""

    def _ensure_ollama_client(self) -> bool:
        """确保Ollama客户端可用，必要时重试连接"""
        if 'ollama' in self.clients:
            return True
        try:
            import ollama
            host = self.config.get('ollama', {}).get('host', 'http://localhost:11434')
            client = ollama.Client(host=host)
            client.list()  # 验证连接
            self.clients['ollama'] = client
            logger.info(f"✓ Ollama客户端重连成功 ({host})")
            return True
        except Exception as e:
            logger.error(f"Ollama客户端重连失败: {e}")
            return False

    def _call_llm(self, prompt: str, temperature: Optional[float] = None,
                  max_tokens: int = 2000, timeout: int = 120, model: Optional[str] = None,
                  reasoning_effort: Optional[str] = None) -> Optional[str]:
        """调用当前 LLM 提供商，失败返回 None。temperature/max_tokens 只对 Ollama 生效，timeout/model/reasoning_effort 只对 Copilot 生效。"""
        try:
            if self.provider == 'github_copilot':
                client = self.clients.get('github_copilot')
                if client is None:
                    logger.error("GitHub Copilot客户端未初始化，请确认已完成认证")
                    return None
                result = client.call(prompt, timeout=timeout, model=model, reasoning_effort=reasoning_effort)
                return result.strip() if result else None
            if self.provider == 'ollama':
                if not self._ensure_ollama_client():
                    return None
                cfg = self.config.get('ollama', {})
                response = self.clients['ollama'].generate(
                    model=cfg.get('model', 'qwen2.5:7b'),
                    prompt=prompt,
                    options={
                        'temperature': cfg.get('temperature', 0.3) if temperature is None else temperature,
                        'num_predict': max_tokens,
                        'top_p': 0.9,
                        'top_k': 40,
                    },
                )
                return response['response'].strip()
            logger.error(f"不支持的提供商: {self.provider}")
        except Exception as e:
            logger.error(f"LLM 调用失败 ({self.provider}): {e}")
        return None

    def translate_title(self, title: str, video_type: str = 'general') -> str:
        """
        将英文视频标题翻译为中文（B站上传用）。
        - 保留技术术语、缩写、品牌名、人名等专有名词的原英文形式
        - 若标题已含大量中文（CJK > 30%）或翻译失败，返回原标题
        """
        # 已含较多中文 → 无需翻译
        cjk_count = sum(1 for c in title if '\u4e00' <= c <= '\u9fff')
        if len(title) > 0 and cjk_count / len(title) > 0.3:
            return title

        prompt = (
            "Translate the following English video title into Chinese for Bilibili (Chinese video platform).\n"
            "Rules:\n"
            "1. Keep in original English: acronyms (AI, LLM, RAG, GPU, API, etc.), brand names, "
            "product names, people's full names, @handles, programming languages and frameworks.\n"
            "2. Translate only common descriptive English words and phrases into natural Chinese.\n"
            "3. Output ONLY the translated title text. No quotes, no explanation, no prefix.\n\n"
            f"Title: {title}"
        )

        result = self._call_llm(prompt, temperature=0.1, max_tokens=120)
        if not result:
            logger.warning(f"标题翻译失败，使用原标题: {title!r}")
            return title

        translated = result.strip().strip('"').strip("'")
        logger.info(f"标题翻译: {title!r} → {translated!r}")
        return translated

    def translate_text(self, text: str, video_type: str = "general") -> Optional[str]:
        """翻译编号文本块（每行 "N. text"）"""
        temperature = self.config.get('ollama', {}).get('translation_temperature', 0.6)
        return self._call_llm(self.get_translation_prompt(video_type, text),
                              temperature=temperature, max_tokens=min(len(text) * 2, 4096))

    def translate_srt(self, input_srt: str, output_srt: str, video_type: str = "general",
                     batch_size: int = None) -> bool:
        """
        翻译SRT字幕文件
        batch_size: 每次调用翻译的字幕条数，默认从 config 读取
        """
        if batch_size is None:
            batch_size = self.config.get('batch_size', 40)
        try:
            subs = pysrt.open(input_srt, encoding='utf-8')
            translated_subs = pysrt.SubRipFile()
            
            total_batches = (len(subs) + batch_size - 1) // batch_size
            logger.info(f"开始翻译字幕，共 {len(subs)} 条，视频类型: {video_type}，{batch_size} 条/批，共 {total_batches} 批")
            
            start_time = time.time()
            
            # 批量处理字幕
            for i in range(0, len(subs), batch_size):
                batch = subs[i:i+batch_size]
                batch_num = i // batch_size + 1
                logger.info(f"翻译批次 {batch_num}/{total_batches}")
                
                # 合并批次中的文本
                batch_texts = [sub.text for sub in batch]
                combined_text = "\n".join([f"{j+1}. {text}" for j, text in enumerate(batch_texts)])
                
                # 翻译合并的文本，不足时以半批重试
                translated_combined = self.translate_text(combined_text, video_type)

                def _parse_numbered(raw: str) -> Dict:
                    """从LLM输出中提取编号行，返回 {1-based index: text}"""
                    numbered = {}
                    for line in raw.split('\n'):
                        m = re.match(r'^(\d+)\.\s*(.*)', line.strip())
                        if m:
                            num, txt = int(m.group(1)), m.group(2).strip()
                            txt = re.sub(r'^\s*>>\s*', '', txt)
                            txt = re.sub(r'\s*>>\s*', ' ', txt)
                            txt = txt.strip()
                            if txt:
                                numbered[num] = txt
                    return numbered

                if not translated_combined:
                    logger.warning(f"批次 {batch_num} 翻译失败，使用原文")
                    translated_texts = batch_texts
                else:
                    numbered = _parse_numbered(translated_combined)
                    missing = [j + 1 for j in range(len(batch)) if j + 1 not in numbered]

                    # 超过30%缺失时以半批重试
                    if missing and len(missing) > len(batch) * 0.3:
                        logger.warning(
                            f"批次 {batch_num} 仅收到 {len(numbered)}/{len(batch)} 条翻译，"
                            f"缺失 {missing}，以半批重试"
                        )
                        half = max(1, len(batch) // 2)
                        for retry_start in range(0, len(batch), half):
                            retry_slice = list(range(retry_start, min(retry_start + half, len(batch))))
                            retry_texts = [batch_texts[k] for k in retry_slice]
                            retry_combined = "\n".join(
                                [f"{local_j+1}. {t}" for local_j, t in enumerate(retry_texts)]
                            )
                            retry_result = self.translate_text(retry_combined, video_type)
                            if retry_result:
                                retry_numbered = _parse_numbered(retry_result)
                                for local_j, global_j in enumerate(retry_slice):
                                    if global_j + 1 not in numbered and local_j + 1 in retry_numbered:
                                        numbered[global_j + 1] = retry_numbered[local_j + 1]

                    # 按批次位置映射；缺失的条目暂时回退到英文原文
                    translated_texts = [
                        numbered.get(j + 1, batch_texts[j])
                        for j in range(len(batch))
                    ]

                # 逐条验证：结果与英文原文相同说明未翻译，单独重试一次
                for j in range(len(batch)):
                    if translated_texts[j] == batch_texts[j] and _needs_translation(batch_texts[j]):
                        single_prompt = f"1. {batch_texts[j]}"
                        single_result = self.translate_text(single_prompt, video_type)
                        if single_result:
                            single_numbered = _parse_numbered(single_result)
                            if 1 in single_numbered:
                                translated_texts[j] = single_numbered[1]
                                logger.debug(f"单条重试成功: 批次{batch_num} 第{j+1}条")

                # 创建翻译后的字幕项
                for j, sub in enumerate(batch):
                    translated_sub = pysrt.SubRipItem(
                        index=len(translated_subs) + 1,
                        start=sub.start,
                        end=sub.end,
                        text=translated_texts[j] if j < len(translated_texts) else sub.text
                    )
                    translated_subs.append(translated_sub)
            
            # 保存翻译后的字幕
            translated_subs.save(output_srt, encoding='utf-8')
            
            elapsed_time = time.time() - start_time
            logger.info(f"✓ 字幕翻译完成: {output_srt}")
            logger.info(f"  总耗时: {elapsed_time / 60:.1f} 分钟")
            logger.info(f"  平均速度: {len(subs) / elapsed_time * 60:.1f} 条/分钟")
            return True
            
        except Exception as e:
            logger.error(f"SRT翻译失败: {e}")
            return False

    def validate_breaks_llm(self, words: list, candidates: list) -> dict:
        """
        LLM soft advisor for subtitle break points.

        For each candidate boundary index (word_idx after which to break),
        asks the LLM whether it is semantically OK to start a new subtitle there.
        Returns {word_idx: bool}  True = LLM suggests breaking, False = keep together.

        This is ADVISORY ONLY — the caller applies votes with weight ≤ 0.25.
        Hard blocks (deterministic score == 0.0) are never sent here.
        Called only for ambiguous boundaries (score ∈ [0.30, 0.65]).

        Batched in groups of 50: latency grows super-linearly (measured 50 → 6 s, 200 → 144 s).
        """
        if not candidates or not words:
            return {}

        WINDOW = 6   # words of context each side of boundary
        BATCH  = 50
        copilot_cfg = self.config.get('github_copilot', {})
        vote_model = copilot_cfg.get('vote_model')
        vote_effort = copilot_cfg.get('vote_reasoning_effort')

        all_votes: dict = {}

        for batch_start in range(0, len(candidates), BATCH):
            batch = candidates[batch_start:batch_start + BATCH]
            items = []
            for n, idx in enumerate(batch, 1):
                lo  = max(0, idx - WINDOW + 1)
                hi  = min(len(words), idx + 1 + WINDOW)
                lft = join_words(words[lo:idx + 1])
                rgt = join_words(words[idx + 1:hi])
                items.append(f"{n}. «{lft}» | «{rgt}»")

            numbered = '\n'.join(items)
            prompt = (
                "You are reviewing subtitle segmentation for a spoken video.\n"
                "For each numbered break point, «left» is what ends one subtitle "
                "and «right» is what would start the next.\n"
                "Answer Y if it is a GOOD break (right starts a new complete thought) "
                "or N if it is a BAD break (would split a phrase mid-thought).\n\n"
                f"{numbered}\n\n"
                "Reply with ONLY one line per item — number, colon, Y or N. "
                "No explanations.\nExample:\n1: Y\n2: N\n3: Y"
            )

            # Non-thinking model answers in 3–6 s; 60 s only bounds rare hangs
            raw = self._call_llm(prompt, timeout=60, model=vote_model, reasoning_effort=vote_effort)
            if raw:
                for m in re.finditer(r'(\d+)\s*[:.)]\s*([YyNn])', raw):
                    n = int(m.group(1)) - 1
                    if 0 <= n < len(batch):
                        all_votes[batch[n]] = m.group(2).upper() == 'Y'

        logger.info(
            f"validate_breaks_llm: {len(candidates)} 候选 → "
            f"{sum(all_votes.values())} Y / {sum(not v for v in all_votes.values())} N"
        )
        return all_votes
