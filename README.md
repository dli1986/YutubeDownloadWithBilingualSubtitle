# YouTube双语字幕生成系统

一个强大的自动化工具，用于下载YouTube视频并生成高质量的中英双语字幕。支持YouTube和YouTube Kids平台，使用Whisper ASR和LLM技术，根据视频类型智能调整翻译风格。

## 📋 目录

- [功能特性](#功能特性)
- [技术栈](#技术栈)
- [完整处理链路](#完整处理链路)
- [系统架构](#系统架构)
- [安装部署](#安装部署)
- [配置说明](#配置说明)
- [使用方法](#使用方法)
- [技术方案](#技术方案)
- [常见问题](#常见问题)
- [开发说明](#开发说明)

## ✨ 功能特性

### 核心功能

1. **智能视频下载**
   - 支持YouTube和YouTube Kids平台
   - 自动延迟机制，突破SABR速率限制
   - 支持代理和Cookie认证
   - 自动重试和错误恢复

2. **高质量字幕生成**
   - 优先使用 YouTube 字幕（json3 词级时间轴）断句，没有字幕时用 Whisper 转录
   - LLM 翻译：默认 GitHub Copilot，可选本地 Ollama
   - 根据视频类型智能调整翻译风格
   - 精确的时间轴对齐

3. **视频类型识别**
   - **婴幼儿视频**：亲切温柔、简单易懂的语言
   - **科技分享**：准确专业的技术术语
   - **访谈节目**：轻松口语化的表达
   - **纪录片**：标准流畅的书面语

4. **智能缓存管理**
   - 记录已处理视频，避免重复下载
   - 失败重试机制
   - 可手动清除缓存重新处理

5. **灵活的输出选项**
   - 生成独立的SRT字幕文件
   - 可选择嵌入硬字幕到视频
   - 支持软字幕附加

6. **自动上传至 Bilibili**
   - 处理完成后自动投稿到B站
   - **B站标题自动翻译为中文**：LLM 翻译标题，保留技术术语/缩写/品牌名，翻译失败静默回退原英文
   - 根据视频类型和来源频道自动匹配合集、系列
   - 扫码登录，凭证本地持久化，无需每次登录
   - 上传状态写回缓存，支持断点续传和失败重试

7. **历史视频回填（backfill）**
   - 对指定频道（如儿童教育），每次运行自动从历史队列取一个旧视频处理
   - 无需人工翻查 YouTube 历史，渐进式覆盖过往内容
   - 按频道独立开关（`backfill: true`），技术/访谈类频道默认关闭

## 🛠️ 技术栈

### 核心技术

- **Python 3.10+**：主要开发语言
- **yt-dlp**：YouTube视频下载（需要 Node.js 处理 YouTube 的 JS 校验）
- **spaCy**：英文断句打分
- **OpenAI Whisper**：无字幕时的语音识别
- **GitHub Copilot SDK / Ollama**：大语言模型翻译
- **FFmpeg**：视频处理和字幕嵌入
- **pysrt**：字幕文件处理

### 依赖库

```
yt-dlp[default]>=2026.12.12  # YouTube下载
openai-whisper>=20231117     # 语音识别（无字幕时）
pysrt>=1.1.2                 # 字幕处理
spacy>=3.7                   # 英文断句（另需 en_core_web_sm 模型）
github-copilot-sdk>=1.0.0    # GitHub Copilot（默认 LLM）
ollama>=0.1.0                # 本地 LLM（可选）
bilibili-api-python          # B站上传
pyyaml>=6.0                  # 配置文件
python-dotenv>=1.0.0         # 环境变量
tqdm>=4.65.0                 # 进度条
```

## 🔄 完整处理链路

```
channels.yaml
    id: "@matthew_berman"
    type: "tech"
         │
         ▼
[channel_scanner.py] 启动时扫描频道，发现新视频
    → video_entry = {url, type:"tech", channel_id:"@matthew_berman"}
         │
         ▼
[main.py] process_video()
    1. 下载视频+字幕（yt-dlp）
    2. 字幕处理（json3→SRT，SemanticBreakScorer 语义分句）
    3. LLM翻译（GitHub Copilot / Ollama）
    4. 合并双语字幕
    5. ffmpeg 硬字幕嵌入 → output/tech/xxx.bilingual.mp4
    6. cache_manager.mark_processed()
         写入: title, type, output_video, channel_id
         upload_status = null（待上传）
         │
         ▼
[uploader/bilibili_uploader.py] upload_pending()
    从 cache 找 upload_status==null 的视频
    取 type="tech", channel_id="@matthew_berman"
         │
         ▼
    _build_meta() 查 bili_upload.yaml
    ┌─────────────────────────────────────┐
    │ tech:                               │
    │   tid: 231         → B站分区        │
    │   season_id: xxx   → 加入合集       │
    │   series_id:                        │
    │     "@matthew_berman": xxx → 系列   │
    │   tags: [AI, 双字幕, ...]           │
    │   title: {title}                    │
    │   desc: 原视频:{youtube_url}        │
    │   is_reprint: true → copyright=2   │
    └─────────────────────────────────────┘
         │
         ▼
    _upload_async()
    ① VideoUploader.start()      → 投稿（tid/tags/title/desc/copyright/source）
    ② _add_to_season(aid, cid)   → 投稿完成后立即加入合集（需 section_id）
    ③ _add_to_series(bvid)       → 过审后由下次运行主程序时自动补充
         │
         ▼
    cache_manager 写回
    upload_status = "uploaded", bvid = "BVxxx"
```

### 投稿必填项对照

| B站投稿必填项 | 来源 |
|---|---|
| 视频文件 | `output/<type>/xxx.bilingual.mp4`（ffmpeg 硬字幕输出） |
| 标题 | `title_template` 渲染后（最长80字自动截断） |
| 分区 tid | `bili_upload.yaml → <type>.tid` |
| 标签 | `bili_upload.yaml → <type>.tags` |
| 类型（转载/自制）| `is_reprint: true` → copyright=2，并附原链接 |
| 简介 | `desc_template` 渲染后（含原视频 URL） |

**合集（season）** 在投稿完成后**立即**自动添加，依赖 `section_id` 精确定位合集内分区，通过 `member.bilibili.com` API 直接写入，失败只打 warning 不影响投稿本身。

**系列（channel_series）** 需视频**过审后**才可通过 API 添加。主程序每次启动时会在阶段 [-1] 自动对上次遗留的 `series_fixed!=True` 视频补充系列。也可随时手动运行 `python main.py --fix-series` 强制触发。

---

## 🏗️ 系统架构

```
┌─────────────────────────────────────────────────────────────────┐
│                         主程序 (main.py)                          │
│                    流程编排 + 错误处理                             │
└──────────┬──────────────────────────────────────────────────────┘
           │
  ┌────────┴──────────────────────────────────────────────┐
  │  频道扫描 channel_scanner.py（启动时）                  │
  │  读取 channels.yaml → 发现新视频 → 注入 channel_id     │
  └────────┬──────────────────────────────────────────────┘
           │
  ┌────────┴───────┬──────────────┬──────────────┬──────────┐
  │                │              │              │          │
┌─▼──────┐  ┌─────▼───────┐  ┌──▼─────┐  ┌────▼────┐  ┌──▼──────┐
│下载模块  │  │转录模块      │  │翻译模块 │  │合并模块  │  │视频处理  │
│Downloader│  │Transcriber  │  │Translator│ │Merger   │  │Processor│
└─┬──────┘  └─────┬───────┘  └──┬─────┘  └────┬────┘  └──┬──────┘
  │ yt-dlp        │ Whisper/    │ Ollama/      │ pysrt    │ ffmpeg
  │               │ SemanticBreak│ Copilot      │          │
  └───────────────┴─────────────┴──────────────┴──────────┘
                                    │
                          ┌─────────▼─────────┐
                          │   缓存管理模块      │
                          │   Cache Manager    │
                          │  upload_status跟踪 │
                          └─────────┬─────────┘
                                    │
                          ┌─────────▼─────────┐
                          │  B站上传模块        │
                          │ BilibiliUploader   │
                          │ uploader/bilibili_uploader.py│
                          └───────────────────┘
```

### 模块说明

1. **downloader.py** - 视频下载模块
   - 使用yt-dlp下载视频和原始字幕
   - 实现延迟机制避免SABR限制
   - 支持代理和认证

2. **transcriber.py** - 断句与转录模块
   - json3 词级时间轴 → 断句（spaCy 打分 + 展示规则）→ SRT
   - 没有字幕时用 Whisper 转录

3. **translator.py** - LLM翻译模块
   - GitHub Copilot（默认）/ Ollama
   - 视频类型识别和风格调整
   - 40 条一批翻译（`batch_size`）；断点软投票 50 个候选一批
   - **标题翻译**：`translate_title()` 专用方法，低温度（0.1）确保稳定，保留专有名词

4. **subtitle_merger.py** - 字幕合并模块
   - 中英字幕按序号配对（中文逐条翻译自英文，时间轴相同）
   - 双语字幕生成

5. **video_processor.py** - 视频处理模块
   - FFmpeg封装
   - 硬/软字幕嵌入
   - 视频重封装和修复

6. **cache_manager.py** - 缓存管理模块
   - 已处理视频跟踪
   - 失败记录和重试
   - 上传状态跟踪（`upload_status` / `bvid`）
   - 统计信息

7. **channel_scanner.py** - 频道扫描模块
   - 读取 `channels.yaml` 订阅列表
   - 增量扫描，只返回新视频（archive 去重）
   - 注入 `channel_id` 字段供上传路由使用
   - **backfill**：对启用回填的频道，每次运行额外从历史队列（`channel_<id>.backfill_queue`）取一个旧视频入队

8. **uploader/bilibili_uploader.py** - B站上传模块
   - 扫码登录，凭证持久化（`cache/bili_cookies.json`）
   - 读取 `bili_upload.yaml` 规则，按 type + channel_id 路由合集/系列
   - 自动投稿 → 加合集 → 加系列
   - 失败重试，状态写回缓存

9. **utils.py** - 工具函数模块
   - 配置加载
   - 日志设置
   - 通用辅助函数

## 📦 安装部署

### 1. 环境要求

- Python 3.10 或更高版本
- Node.js（yt-dlp 处理 YouTube 的 JS 校验时必需）
- FFmpeg（用于视频处理）
- 至少4GB RAM（运行Whisper medium模型）
- GPU可选（加速Whisper转录）

### 2. 安装FFmpeg

**Windows:**
```powershell
# 使用Chocolatey
choco install ffmpeg

# 或手动下载并添加到PATH
# https://ffmpeg.org/download.html
```

**Linux:**
```bash
sudo apt update
sudo apt install ffmpeg
```

**macOS:**
```bash
brew install ffmpeg
```

### 3. 安装Python依赖

```bash
cd Subtitle
pip install -r requirements.txt
python -m spacy download en_core_web_sm
```

### 4. 启动 bgutil PO Token 服务（可选）

yt-dlp 2026.12.12 起，装好 Node.js 并使用登录 cookies 时一般不需要 PO Token；下载报 403 或 "Requested format is not available" 时再配置。本项目通过 [bgutil-ytdlp-pot-provider](https://github.com/coletdjnz/yt-dlp-youtube-oauth2) 插件和 Docker 服务自动获取 Token。

**步骤一：在 WSL 或 Linux 中启动 Docker 服务**

```bash
docker run -d \
  --name bgutil-pot \
  -p 4416:4416 \
  --restart unless-stopped \
  ghcr.io/nickovs/bgutil-ytdlp-pot-provider:latest
```

服务启动后监听 `127.0.0.1:4416`，yt-dlp 插件会自动连接，无需额外配置。

**步骤二：安装 yt-dlp 插件**

```bash
pip install bgutil-ytdlp-pot-provider
```

验证插件加载成功：

```bash
yt-dlp --version   # 运行时日志应显示 bgutil:http-x.x.x (external)
```

> **注意**：每次重启机器后需确认 Docker 服务正在运行（`docker ps`），否则下载时会因无法获取 PO Token 而失败。

### 5. 配置 GitHub Copilot（默认 LLM）

需要 GitHub Copilot 订阅。首次使用：

```bash
python -m copilot download-runtime   # 下载 Copilot CLI
gh auth login                        # 或运行 scripts/update_copilot_token.py 把 token 写入 .env
```

认证优先级：`COPILOT_GITHUB_TOKEN` > `GH_TOKEN` / `GITHUB_TOKEN`（可写在 `.env`）> copilot / gh CLI 已登录的凭证。

### 6. 安装Ollama（可选，替代 Copilot 的本地LLM）

访问 [Ollama官网](https://ollama.com/) 下载并安装，下载模型后把 `translator.default_provider` 改为 `ollama`：

```bash
ollama pull llama3.1:8b
```

## ⚙️ 配置说明

编辑 `config.yaml` 文件进行配置：

### 下载配置

```yaml
downloader:
  download_delay: 300      # 下载延迟（秒），避免SABR限制
  max_retries: 3           # 最大重试次数
  video_quality: "best"    # 视频质量
  proxy: null              # 代理设置（可选）
  cookies_file: null       # Cookie文件（可选）
```

### Whisper配置

```yaml
transcriber:
  model: "medium"          # 模型大小：tiny/base/small/medium/large
  device: "cpu"            # 设备：cpu/cuda
  language: "en"           # 语言代码
  fp16: false              # 是否使用FP16（需要GPU）
```

### LLM配置

```yaml
translator:
  default_provider: "github_copilot"  # github_copilot / ollama
  batch_size: 40                       # 每次 LLM 调用翻译的字幕条数

  caption_segmentation:
    enabled: true                      # 规则打分 + LLM 软投票；false = 旧的停顿+标点分句
    max_chars_per_line: 70

  github_copilot:
    model: "claude-sonnet-5"

  ollama:
    host: "http://localhost:11434"
    model: "llama3.1:8b"
```

### B站上传配置（bili_upload.yaml）

控制自动上传行为，支持按视频类型和来源频道精细路由：

```yaml
credentials:
  cookie_file: "./cache/bili_cookies.json"  # 首次 --bili-login 后自动生成

upload_rules:
  tech:
    tid: 231                # B站分区 ID（231=计算机技术）
    season_id: 8032035      # 合集 ID（投稿时加入）
    section_id: 8924619     # 合集内分区 ID（抓包获取，见 docs/bilibili_upload.md）
    # series_id 支持两种写法：
    # 写法1 - 标量：所有 tech 视频进同一个系列
    #   series_id: 5116045
    # 写法2 - 映射：按来源 YouTube 频道路由到不同系列
    series_id:
      "@matthew_berman": 5116045
      "@AIDailyBrief":   5116045
      _default: 5116045    # videos.txt 手动添加的走这里
    tags: ["AI", "双字幕", "YouTube"]
    # title_template 可用变量：
    #   {title}      → 中文标题（LLM 翻译，保留术语；失败时回退原英文）
    #   {title_en}   → 原英文标题（始终为英文）
    #   {youtube_url}→ YouTube 原链接
    #   {channel}    → 频道显示名
    title_template: "{title}"
    desc_template: "英文原视频：{youtube_url}\n双语字幕由AI自动生成。"
    is_reprint: true

  baby:
    tid: 254                # B站分区 ID（254=亲子）
    season_id: 8008303
    section_id: 8897999     # 合集内分区 ID（抓包获取，见 docs/bilibili_upload.md）
    series_id:             # 按来源频道分系列
      "@SuperSimpleSongs": 5116051
      "@SuperSimplePlay":  5116049
      "@msrachel":         5116054
      _default: null
    tags: ["少儿英语", "英语启蒙", "双字幕"]
    ...

behavior:
  upload_interval_secs: 30   # 上传间隔，避免触发限流
  max_retries: 3
```

**如何获取 season_id / series_id / section_id：**
- 合集 season_id：创作中心 → 合集管理 → 目标合集 URL 中的数字
- 系列 series_id：`space.bilibili.com/<uid>/lists/<series_id>?type=series` 中的数字
- 合集内分区 section_id：需要抓包，详见 [docs/bilibili_upload.md](docs/bilibili_upload.md#4-合集-section_id-获取方法抓包)

**如何扩展新分类：**

```yaml
# 1. channels.yaml 中将频道 type 改为新名称
- id: "@PyDataTV"
  type: "python"      # 原来是 tech

# 2. bili_upload.yaml 中取消注释并填入 ID
python:
  tid: 231
  season_id: null     # 建好合集后填入
  series_id: null     # 建好系列后填入
  ...
```

### 视频类型配置

视频类型由 `videos.txt` 中 URL 后的标注**人工指定**，类型名同时决定输出目录结构（`output/<类型>/`）。`config.yaml` 中每个类型只需配置翻译风格，新增类型无需修改任何代码：

```yaml
video_types:
  baby:
    translation_style: "使用简单、亲切、充满童趣的语言..."
  
  tech:
    translation_style: "使用准确、专业的技术术语..."
  
  # 新增类型只需追加 key + translation_style
  # sports:
  #   translation_style: "使用运动相关术语，语言简洁有力..."
```

## 🚀 使用方法

### 方式0：频道订阅（自动追踪新视频）

编辑 `channels.yaml`，填入要订阅的 YouTube 频道：

```yaml
channels:
  - id: "UCxxxxxxxxxxxxxx"      # UC 开头的 channel ID
    type: "tech"
    min_duration_mins: 20       # 过滤短视频/预告片

  - id: "@3blue1brown"          # 或 @handle 格式
    type: "documentary"
    min_duration_mins: 15

  - id: "UCyyyyyyyyyyyyyy"
    type: "zh"                  # 中文源频道走快速路径
    min_duration_mins: 20
```

每次运行 `python main.py` 时，程序会先自动扫描这些频道，把新视频加入处理队列。

#### 增量策略说明

```
首次订阅某频道（cache/ 下无对应 .archive 文件）
  → yt-dlp 拉取该频道全部历史视频 ID，写入 archive，但 不入队处理
  → 效果：以"今天"为追踪起点，不会处理堆积的历史内容

后续每次运行
  → yt-dlp 读取 archive，跳过已有 ID，只返回新发布的视频
  → 新视频 ID 立即写回 archive（防止下次重复入队，即使本次处理失败）
  → 新视频加入处理队列，走完整下载→转录→翻译→嵌入流程
```

> **为什么扫 200 条？**
> yt-dlp 只拉取元数据（不下载视频），速度极快（通常 < 3 秒/频道）。
> 正常频道每周发布 1-5 条，200 条足以覆盖数月积累，同时避免翻遍全部历史。
> 因为有 archive 过滤，实际返回的新视频条数通常是 0-5 条。

#### 历史视频回填（backfill）

对内容有长期价值的频道（如儿童教育），可启用 backfill，每次运行自动额外处理一个历史旧视频，无需手工翻查：

```yaml
channels:
  - id: "@SuperSimpleSongs"
    type: "baby"
    min_duration_mins: 30
    backfill: true           # 开启历史回填
    backfill_per_run: 1      # 每次取几个（可选，默认 1）
```

**工作原理：**
```
首次设置 backfill: true
  → 拉取频道完整历史（最旧优先），过滤已处理，写入 channel_<id>.backfill_queue

后续每次运行
  → 从队列头取 1 个未处理的旧视频，加入本次处理队列
  → 已通过 videos.txt 处理过的视频会被自动跳过（不重复处理）
  → 队列耗尽时自动停止并提示
```

> **适用场景**：儿童教育（@SuperSimpleSongs、@msrachel 等）历史内容同样有价值，且频道更新不快。
> 技术/访谈类频道（@matthew_berman 等）不启用，只追踪最新内容即可。

#### 文件说明

| 文件 | 用途 |
|------|------|
| `channels.yaml` | 频道订阅列表（人工维护） |
| `cache/channel_<id>.archive` | 每个频道独立的已处理 ID 档案 |
| `cache/channel_<id>.backfill_queue` | backfill 历史队列（`backfill: true` 时自动创建） |
| `videos.txt` | 一次性手动补充（仍完全有效） |

`videos.txt` 与 `channels.yaml` 并存：频道订阅负责自动追踪，`videos.txt` 用于手动添加单条视频（如特定历史内容）。

### 方式1：批量处理（推荐）

1. 编辑 `videos.txt` 添加视频URL：

```txt
# 格式: URL  type  [@channel]  [备注]   （@channel 可选，不填时自动从 yt-dlp 元数据识别）
https://www.youtube.com/watch?v=xxxxx baby @SuperSimplePlay 儿童学习视频
https://www.youtube.com/watch?v=yyyyy tech                  Python教程
https://www.youtube.com/watch?v=zzzzz interview             技术访谈
```

`@channel` 字段决定 B站上传时归入哪个系列（对应 `bili_upload.yaml` 中 `series_id` 映射）。
省略时程序从 yt-dlp 下载元数据中自动提取频道 handle（`uploader_id`），通常无需手填。

2. 运行主程序：

```bash
python main.py
```

### 方式2：处理单个视频

```bash
python main.py --url "https://www.youtube.com/watch?v=xxxxx" --type baby
```

### 命令行参数

```bash
python main.py --help

参数:
  --config CONFIG              配置文件路径（默认：./config.yaml）
  --videos VIDEOS              视频列表文件路径（默认：./videos.txt）
  --channels CHANNELS          频道订阅文件路径（默认：./channels.yaml）
  --url URL                    处理单个视频URL
  --type TYPE                  视频类型（对应 config.yaml 中 video_types 的 key，如 baby/tech/interview）
  --embed-only VIDEO_ID        仅重新嵌入字幕，跳过下载/转录/翻译
                               用途：ffmpeg参数调整后重新生成视频，不重新处理字幕
  --reprocess-subtitle VIDEO_ID  重新处理字幕流程（VTT→SRT→翻译→合并→嵌入），跳过视频下载
                               用途：修复字幕质量问题、更换翻译模型、调整翻译风格后重新翻译
  --bili-login                 扫码登录B站，生成凭证文件（首次使用必须执行一次）
  --upload-only                跳过下载/处理，仅对已处理但未上传的视频执行B站上传
  --mark-uploaded VIDEO_ID     手动标记某视频为已上传（补录历史），配合 --bvid 使用
  --bvid BVID                  配合 --mark-uploaded，填入已知的 BV 号（可选）
  --fix-series                 对已上传且 series_fixed!=True 的视频补充添加系列
                               （主程序每次启动时自动执行，此参数可强制手动触发）
```

### 分段处理示例

```bash
# 完整流程（下载 → 字幕 → 翻译 → 嵌入 → 上传，并自动补充上次遗留的系列归档）
python main.py

# 处理单个视频（含上传）
python main.py --url "https://www.youtube.com/watch?v=xxxxx" --type interview

# 只重新翻译+合并+嵌入（视频已下载，修复字幕内容问题）
python main.py --reprocess-subtitle VIDEO_ID

# 只重新嵌入（字幕已就绪，修复视频编码/路径问题）
python main.py --embed-only VIDEO_ID

# B站首次登录（只需运行一次，生成凭证文件）
python main.py --bili-login

# 仅执行B站上传（视频已处理完成，补传或测试上传）
python main.py --upload-only

# 手动标记已上传（补录历史视频，跳过上传直接记录 bvid）
python main.py --mark-uploaded VIDEO_ID --bvid BV1xxxxxx

# 手动触发系列归档（通常无需，主程序启动时已自动执行）
python main.py --fix-series
```

### B站上传状态

上传状态记录在 `cache/processed_videos.json` 中，每个视频的 `metadata` 包含：

```json
{
  "upload_status": "uploaded",   // null=待上传 / uploaded=成功 / upload_failed=失败
  "bvid": "BV1xx411c7mD",       // 上传成功后的B站视频ID
  "uploaded_at": "2026-05-02T..."
}
```

重新运行 `--upload-only` 会自动重试所有 `upload_status=null` 或 `upload_failed` 的视频。

### 输出结构

```
output/
└── <类型>/                      # 由 videos.txt 中标注的类型决定
    └── VIDEO_ID/
        ├── VIDEO_TITLE.bilingual.srt    # 双语字幕文件
        └── VIDEO_TITLE.bilingual.mp4    # 嵌入字幕的视频（可选）

cache/
└── VIDEO_ID/
    ├── VIDEO_ID.mp4                 # 原始视频（可用 cache_cleanup.py 清理）
    ├── VIDEO_ID.en.json3            # YouTube 原始字幕（json3，可清理）
    ├── subtitle.en.srt              # 转换后的英文字幕（保留，供 reprocess 使用）
    └── subtitle.zh.srt              # 中文翻译字幕（保留）
```

### cache 空间管理

每个视频处理完成后，`cache/<video_id>/` 下会保留原始 mp4（数百 MB）和原始字幕源文件。烧录上传全部成功后可安全清理：

```bash
# 预览将要释放的空间（不删除）
python tests/tools/cache_cleanup.py

# 确认执行清理（释放已上传视频的 cache mp4 和原始字幕源，保留 en/zh SRT）
python tests/tools/cache_cleanup.py --confirm
```

清理逻辑：仅删除 `upload_status=uploaded` 视频的 `.mp4 / .json3 / .vtt / .srv3`，保留 `subtitle.en.srt` 和 `subtitle.zh.srt`（供 `--reprocess-subtitle` fallback 使用）。去重逻辑基于 `processed_videos.json`，与 cache 文件夹是否存在无关，清理后不影响断点续传判断。

### 对某视频重跑完整流程（重新下载→翻译→烧录→上传）

```bash
# 1. 从 processed_videos.json 中移除该视频记录
python -c "
import json
with open('./cache/processed_videos.json', encoding='utf-8') as f: c = json.load(f)
c.pop('<VIDEO_ID>', None)
with open('./cache/processed_videos.json', 'w', encoding='utf-8') as f: json.dump(c, f, ensure_ascii=False, indent=2)
print('done')
"

# 2. 删除该视频的 cache 文件夹（可选，强制重新下载）
# Windows: rmdir /s /q cache\<VIDEO_ID>
# 若保留 cache 文件夹，下载步骤会跳过已存在的 mp4 和字幕

# 3. 重新运行（单视频）
python main.py --url "https://www.youtube.com/watch?v=<VIDEO_ID>" --type <type>
```

### 1. 突破YouTube SABR限制

**问题**：YouTube的SABR（Streaming API Bandwidth Restriction）机制限制连续下载字幕。

**解决方案**：
- 在每次下载之间添加可配置的延迟（默认300秒）
- 使用yt-dlp的Cookie认证绕过部分限制
- 支持代理轮换
- 实现智能重试机制

```python
def _wait_if_needed(self):
    """等待必要的时间间隔，避免触发SABR限制"""
    current_time = time.time()
    time_since_last = current_time - self.last_download_time
    
    if time_since_last < self.download_delay:
        wait_time = self.download_delay - time_since_last
        logger.info(f"等待 {wait_time:.0f} 秒以避免速率限制...")
        time.sleep(wait_time)
```

### 2. 智能字幕获取策略

**问题**：如何高效获取英文字幕？Whisper转录虽然准确但耗时长且消耗GPU。

**解决方案 - 两步策略**：

#### 步骤1：优先使用YouTube原始字幕
```python
# 1. 尝试下载YouTube原始字幕（包括人工字幕和自动生成CC）
# 2. 检查字幕类型（人工 or 自动）
# 3. 如果存在，直接使用，跳过Whisper转录
```

**优势**：
- ⚡ 极快 - 几秒钟即可获得
- 💰 省钱 - 不消耗GPU资源
- 📝 通常质量良好 - 特别是人工字幕

#### 步骤2：Whisper转录作为备选
```python
# 仅当没有原始字幕时才启用
if not downloaded_subtitle:
    # 使用Whisper ASR转录
    # 准确度高，但需要时间
```

**适用场景**：
- 视频没有任何字幕
- 需要最高准确度
- 处理专业术语较多的内容

**性能对比**：
| 方法 | 时间（1小时视频） | GPU占用 | 准确度 |
|------|-----------------|---------|--------|
| 原始字幕 | ~5秒 | 0% | 良好-优秀 |
| Whisper large-v3 | ~3-8分钟 | ~6GB | 优秀 |

**实现代码**：
```python
def _get_or_create_english_subtitle(self, video_id, video_path, downloaded_subtitle):
    # 优先使用下载的字幕
    if downloaded_subtitle and os.path.exists(downloaded_subtitle):
        logger.info("✓ 发现YouTube原始字幕，跳过Whisper转录")
        return convert_to_srt(downloaded_subtitle)
    
    # 备选方案：Whisper转录
    logger.info("✗ 未找到原始字幕，使用Whisper转录...")
    return whisper_transcribe(video_path)
```

### 3. 时间轴对齐算法

**挑战**：中英文字幕的时间轴可能不完全匹配。

**解决方案**：
- 计算时间重叠度
- 查找最佳匹配片段
- 使用阈值过滤低质量匹配

```python
def _calculate_overlap(self, sub1, sub2):
    """计算两个字幕的时间重叠度"""
    overlap_start = max(sub1.start.ordinal, sub2.start.ordinal)
    overlap_end = min(sub1.end.ordinal, sub2.end.ordinal)
    return max(0, overlap_end - overlap_start)
```

### 3. 时间轴对齐算法

**挑战**：中英文字幕的时间轴可能不完全匹配。

**解决方案**：
- 计算时间重叠度
- 查找最佳匹配片段
- 使用阈值过滤低质量匹配

```python
def _calculate_overlap(self, sub1, sub2):
    """计算两个字幕的时间重叠度"""
    overlap_start = max(sub1.start.ordinal, sub2.start.ordinal)
    overlap_end = min(sub1.end.ordinal, sub2.end.ordinal)
    return max(0, overlap_end - overlap_start)
```

### 4. 智能翻译风格调整

**目标**：根据视频类型提供合适的翻译风格。

**实现**：
- 关键词匹配识别视频类型
- 为每种类型定制翻译提示词
- 支持用户自定义风格

```python
# 婴儿视频 - 亲切温柔
translation_style: "使用简单、亲切、充满童趣的语言，适合婴幼儿..."

# 技术视频 - 准确专业
translation_style: "使用准确、专业的技术术语，保持严谨性..."

# 访谈视频 - 轻松口语
translation_style: "使用轻松、口语化的表达，保持对话的自然流畅感..."
### 4. 智能翻译风格调整

**目标**：根据视频类型提供合适的翻译风格。

**实现**：
- 关键词匹配识别视频类型
- 为每种类型定制翻译提示词
- 支持用户自定义风格

```python
# 婴儿视频 - 亲切温柔
translation_style: "使用简单、亲切、充满童趣的语言，适合婴幼儿..."

# 技术视频 - 准确专业
translation_style: "使用准确、专业的技术术语，保持严谨性..."

# 访谈视频 - 轻松口语
translation_style: "使用轻松、口语化的表达，保持对话的自然流畅感..."
```

### 5. 批量翻译优化

**问题**：逐条翻译字幕效率低、API调用次数多。

**优化**：
- 批量合并字幕进行翻译（默认5条一批）
- 减少API调用次数和成本
- 保持上下文连贯性

```python
# 合并批次中的文本
batch_texts = [sub.text for sub in batch]
combined_text = "\n".join([f"{j+1}. {text}" for j, text in enumerate(batch_texts)])

# 一次性翻译
translated_combined = self.translate_text(combined_text, video_type)
```

## ❓ 常见问题

### Q1: 下载速度慢或被限制？

**A:** 
- 增加 `download_delay` 配置（建议300-600秒）
- 使用代理服务器
- 使用YouTube账号Cookie认证
- 避免高峰时段下载

### Q2: Whisper转录速度慢？

**A:**
- 使用更小的模型（如`small`或`base`）
- 使用GPU加速（设置`device: cuda`）
- 优先使用YouTube原始字幕

### Q3: 翻译质量不理想？

**A:**
- 调整 `translation_style` 描述
- 换用更强的模型（`github_copilot.model`）
- 使用 Ollama 时可降低 `temperature`（Copilot SDK 不支持该参数）

### Q4: FFmpeg命令失败？

**A:**
- 确认FFmpeg已正确安装：`ffmpeg -version`
- Windows用户注意路径转义
- 检查视频文件是否损坏

### Q5: 内存不足？

**A:**
- 使用更小的Whisper模型
- 处理视频前先下载字幕
- 分批处理视频列表
- 增加系统虚拟内存

## 👨‍💻 开发说明

### 项目结构

```
Subtitle/
├── main.py                    # 主程序入口
├── config.yaml                # 系统配置（下载/转录/翻译/视频类型）
├── channels.yaml              # YouTube 频道订阅列表
├── bili_upload.yaml           # B站上传配置（分区/合集/系列/标签）
├── requirements.txt           # Python依赖
├── videos.txt                 # 手动视频URL列表
│
├── core/                      # 核心处理模块
│   ├── downloader.py          # 视频下载模块（yt-dlp）
│   ├── transcriber.py         # 转录模块（Whisper + SemanticBreakScorer）
│   ├── translator.py          # LLM翻译模块（GitHub Copilot / Ollama）
│   ├── subtitle_merger.py     # 字幕合并模块
│   ├── video_processor.py     # 视频处理模块（ffmpeg）
│   ├── cache_manager.py       # 缓存管理模块（含上传状态跟踪）
│   ├── channel_scanner.py     # 频道扫描模块（增量订阅）
│   └── utils.py               # 工具函数模块
│
├── uploader/                  # B站上传模块
│   └── bilibili_uploader.py   # 上传、合集添加、系列添加
│
├── tests/                     # 测试与诊断脚本（保留，不随主程序运行）
│   ├── test_scorer*.py        # SemanticBreakScorer 单元测试
│   ├── test_formats.py        # yt-dlp 下载格式诊断
│   ├── test_ollama.py         # Ollama 连通性测试
│   ├── test_subtitle_strategy.py
│   ├── analyze_srt*.py        # SRT 分析工具
│   ├── debug_scorer.py
│   └── tools/                 # 一次性运维工具脚本
│       ├── _diag_upload.py    # B站上传卡位诊断
│       └── _show_uploaded.py  # 重置上传状态工具
│
├── docs/                      # 文档
│   ├── bilibili_upload.md     # B站上传模块完整说明
│   └── troubleshooting/       # 故障排查专项文档
│
├── cache/                     # 缓存目录
│   ├── processed_videos.json  # 处理+上传状态记录
│   ├── bili_cookies.json      # B站登录凭证（--bili-login 生成）
│   ├── channel_<id>.archive   # 各频道已处理ID档案（增量去重）
│   └── VIDEO_ID/              # 各视频的原始缓存文件
│
├── output/                    # 输出目录
│   └── <type>/                # 按视频类型分目录
│       └── VIDEO_ID/
│           ├── TITLE.bilingual.srt   # 双语字幕
│           └── TITLE.bilingual.mp4  # 硬字幕视频
│
└── logs/                      # 日志目录
    └── subtitle_generator.log
```

### 添加新的LLM提供商

1. 在 `translator.py` 的 `__init__` 中初始化客户端
2. 在 `_call_llm` 中添加对应分支（所有翻译/标题/断句调用都经过这里）
3. 更新 `config.yaml` 添加配置项

### 自定义视频类型

在 `config.yaml` 中添加新类型：

```yaml
video_types:
  custom_type:
    keywords: ["keyword1", "keyword2"]
    translation_style: "你的翻译风格描述..."
```

### 扩展功能建议

- [ ] Web界面（Streamlit/Flask）
- [ ] 多语言支持（不仅限于中英）
- [ ] 字幕样式定制（字体、颜色、位置）
- [ ] 视频剪辑功能
- [ ] 云端部署支持
- [ ] 批量下载优化（并行处理）

## 📝 许可证

本项目仅供学习和研究使用。使用本工具下载内容时，请遵守YouTube的服务条款和版权法律。

## 🙏 致谢

- [yt-dlp](https://github.com/yt-dlp/yt-dlp) - 强大的YouTube下载工具
- [OpenAI Whisper](https://github.com/openai/whisper) - 优秀的语音识别模型
- [Ollama](https://ollama.com/) - 本地LLM运行环境
- [FFmpeg](https://ffmpeg.org/) - 视频处理瑞士军刀

## 📧 联系方式

如有问题或建议，请提交Issue或Pull Request。

---

**Happy Subtitle Generating! 🎬🎯**
