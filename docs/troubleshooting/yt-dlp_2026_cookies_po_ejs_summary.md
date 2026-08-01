# yt-dlp 2026 阶段性技术总结  
## —— Cookies 与 PO Token（bgutil Provider）问题复盘

---

## 一、背景

自 2025–2026 年起，YouTube 对 **web / mweb / ios** 客户端全面启用了  
**SABR（Server‑Based Adaptive Bitrate） + PO Token（Playback Origin Token）** 机制。

直接后果是：

- ✅ 仅依赖 cookies 的 yt‑dlp **不再能稳定下载视频**
- ❌ 传统“登录即可下载”的模型失效
- ✅ 下载链路被拆分为两个阶段：**登录态** 与 **播放授权**

---

## 二、问题一：Cookies 的使用与隔离

### 2.1 现象

- `--cookies-from-browser` 可正常获取网页和 player API
- 视频下载失败，报错：

```text
Only images are available for download
requires a GVS PO Token which was not provided
```

---

### 2.2 根因

- cookies 仅表示 **登录态**
- 视频播放需要 **PO Token（运行时 JS 生成）**
- PO Token 不存在于 cookies 中

**结论：** cookies 是必要条件，但不是充分条件。

---

### 2.3 正确方案

#### Profile 隔离原则

- 新装 Firefox
- 创建专用 profile（如 `yt_youtube`）
- 只登录新建 Google 账号
- 只访问 YouTube
- cookies 中不应出现公司域 / Okta / SSO

> cookies 数量多少无关紧要，关键看域名。

---

### 2.4 推荐配置

```python
ydl_opts = {
    "cookiesfrombrowser": ("firefox", "yt_youtube", None, None)
}
```

---

## 三、问题二：PO Token 与 bgutil Provider

### 3.1 现象

- cookies 正确
- client 进入（web / mweb）
- video formats 被移除
- 明确提示缺少 PO Token

---

### 3.2 PO Token 本质

- 运行时生成
- 依赖 JavaScript
- 与 session + client 强绑定
- 不可缓存

---

### 3.3 bgutil 架构（关键理解）

```
yt-dlp
  ↑ provider plugin
bgutil Python 包 (pip install)
  ↑ HTTP
Docker PO Server (4416)
```

三者缺一不可。

---

### 3.4 关键踩坑总结

1. **只跑 Docker、不装 Python 包 → 无效**  
2. **指望 yt-dlp 自动发现 HTTP server → 不会发生**  
3. **extractor_args 放在 youtube 下 → 会被忽略**

---

### 3.5 正确 extractor_args 写法

#### 默认端口（无需显式配置）

```python
ydl_opts = {
    'extractor_args': {
        'youtube': {
            'player_client': ['mweb', 'web']
        }
    }
}
```

前提：

```bash
pip install -U bgutil-ytdlp-pot-provider

# 标准启动（无企业代理环境）
docker run --name bgutil-provider --rm -p 4416:4416 brainicism/bgutil-ytdlp-pot-provider

# Cisco Umbrella 企业代理环境（SSL MITM）— 推荐：注入企业 CA 证书
# cert 路径为 Windows 导出后通过 WSL /mnt/c 挂载
docker run --name bgutil-provider --rm -p 4416:4416 \
  -e NODE_EXTRA_CA_CERTS=/cert/umbrella.pem \
  -v /mnt/c/Users/dli/AppData/Local/Temp/cisco_umbrella_root.pem:/cert/umbrella.pem \
  brainicism/bgutil-ytdlp-pot-provider

# Cisco Umbrella 企业代理环境 — 最简方案：禁用 Node.js SSL 验证（仅本机工具可接受）
docker run --name bgutil-provider --rm -p 4416:4416 \
  -e NODE_TLS_REJECT_UNAUTHORIZED=0 \
  brainicism/bgutil-ytdlp-pot-provider

https://github.com/Brainicism/bgutil-ytdlp-pot-provider
```

---

#### 自定义端口 / 地址

```python
ydl_opts = {
    'extractor_args': {
        'youtube': {
            'player_client': ['mweb', 'web']
        },
        'youtubepot-bgutilhttp': {
            'base_url': 'http://127.0.0.1:4416'
        }
    }
}
```

---

## 四、环境注意事项

- Docker 必须使用 `-p` 显式暴露端口
- Windows 可用 `curl http://127.0.0.1:4416` 验证
- WSL 注意 Docker credential / wincred 冲突

---

## 五、最终结论

| 层级 | 作用 | 必需 |
|----|----|----|
| Firefox 专用 profile | 登录态 | ✅ |
| cookiesfrombrowser | 会话输入 | ✅ |
| bgutil Python 插件 | provider | ✅ |
| Docker PO server | Token 计算 | ✅ |
| extractor_args | 启用机制 | ✅ |

---

### 工程判断

- ✅ 技术路线可行
- ❌ 成本和复杂度显著提升
- ✅ 适合实验 / 研究 / 偶用
- ❌ 不适合长期批量下载

---

**阶段性结论：**  
Cookies 与 PO Token 问题已完全厘清并解决，可作为 2026 年 yt-dlp 的稳定参考。

### 附录：EJS（JavaScript Challenge）支持

在 cookies 与 PO Token 均已正确配置的情况下，
YouTube 仍可能通过 JS challenge（n challenge）
阻断视频流格式。

解决方案为启用 yt-dlp 官方支持的 EJS 机制：

- 配置 JS runtime（Node.js）
- 启用 remote EJS solver

示例配置：

```python
'js_runtimes': {'node': {}},
'remote_components': ['ejs:github']
https://github.com/yt-dlp/yt-dlp/wiki/EJS
```

---

## 六、问题三：html5_generate_content_po_token 实验导致 403（2026-07-31）

### 6.1 现象

- 昨天正常，今天起部分视频全部 403
- 字幕下载成功（200 OK），视频流 403
- verbose 日志出现：

```text
[debug] [youtube] VIDEO_ID: Detected experiment to bind GVS PO Token to video ID for mweb client
```

- Rick Astley 等视频不受影响，仍可正常下载

---

### 6.2 根因

YouTube 在账号维度渐进式推送了 `html5_generate_content_po_token` 实验，要求 GVS PO Token 必须绑定到具体 **video ID**（而非 visitor_data）。

bgutil Docker server 虽然能正确生成 video_id-bound token，但生成的 BotGuard 指纹/attestation 无法通过 YouTube CDN 的严格验证，导致 403。

实验官方说明：

> https://github.com/yt-dlp/yt-dlp/wiki/PO-Token-Guide  
> "YouTube now binds PO Tokens to the video ID, so a new token needs to be generated for each video."

---

### 6.3 调试过程关键发现

1. **bgutil 链路本身完全正常**：Docker DEBUG 日志可见 `Generated IntegrityToken`、`Generating POT for VIDEO_ID`，token 正确生成
2. **yt-dlp 有一个 bug**：mweb 的 `PLAYER_PO_TOKEN_POLICY = PlayerPoTokenPolicy(required=False)`，导致 `_fetch_po_token` 在 `auto` 策略下直接返回 None，InnerTube API 调用不携带 PLAYER token，spc 与 pot 不兼容
3. **修复 yt-dlp bug 后（`_video.py` 第 2840 行）** spc 正确变化，但 403 依然存在，说明问题在 bgutil 的 token 质量

---

### 6.4 解决方案：WPC Provider

使用 `yt-dlp-getpot-wpc`，在**真实浏览器**（Chromium）中通过 YouTube 的 WebPoClient 生成 token，完全通过 CDN 验证。

**GitHub**: https://github.com/coletdjnz/yt-dlp-getpot-wpc  
**yt-dlp 官方 Guide 推荐为 bgutil 失败时的 fallback**

#### 安装

```bash
pip install -U yt-dlp-getpot-wpc
```

#### 前置条件

- **不能使用公司 MDM 管控的 Chrome**（DevTools Protocol 可能被禁用，且公司 Chrome 新标签页会被注入 Okta/SSO 门户，导致 nodriver 无法建立 WebSocket 控制连接，报错 `'NoneType' object has no attribute 'send'`；换家用网络也无效，因为问题在 Chrome 本身而非网络）
- 使用 portable Chromium（下载地址：https://download-chromium.appspot.com/?platform=Win_x64 ，解压后路径示例：`C:\Users\dli\Downloads\chrome-win\chrome-win\chrome.exe`）
- nodriver 版本需兼容 WPC（若出现 `'NoneType' object has no attribute 'send'`，降级 nodriver）：

```bash
pip install "nodriver<0.50"
```

#### 配置

```python
ydl_opts = {
    'extractor_args': {
        'youtube': {
            'player_client': ['mweb']
        },
        'youtubepot-wpc': {
            'browser_path': [r'C:\path\to\chromium\chrome.exe']
        },
    },
    'js_runtimes': {'node': {}},
    'remote_components': ['ejs:github'],
}
```

或在 `config.yaml` 中配置：

```yaml
downloader:
  wpc_browser_path: "C:/Users/dli/Downloads/chrome-win/chrome-win/chrome.exe"
```

#### 注意事项

- WPC 运行期间 Chromium 窗口保持打开，**不要手动关闭**
- 首次启动时 Google 会弹出 cookie consent，需手动点击 "Accept all"
- WPC 使用 guest session（无需 YouTube 登录），token 效果与登录账号相同
- **yt-dlp 插件优先级限制**：bgutil 作为已注册插件，在 yt-dlp 内部的 PO Token provider 列表中优先级高于 WPC。即使业务代码选择了 WPC 路径，若不主动处理，bgutil 仍会抢先生成 token（但其 token 无法通过 CDN 验证）。因此 `_apply_wpc()` 内部必须将 bgutil 重定向到不存在的端口（`127.0.0.1:9`，OS 立即拒绝连接），使 yt-dlp 的 provider 框架自动 fallback 到 WPC。这是 yt-dlp 插件机制的技术约束，不是业务逻辑的耦合。
- config.yaml 中通过 `pot_provider: "wpc"` 或 `"bgutil"` 切换，两套路径在业务代码层面完全独立

#### 验证

```bash
yt-dlp -v YOUTUBE_URL
# 预期输出包含：
# [debug] [youtube] [pot] PO Token Providers: ..., wpc-1.x.y (external)
# [youtube] [pot:wpc] Minting player PO Token for mweb using WebPoClient in browser
```

---

### 6.5 更新后的架构

```
yt-dlp
  ↑ provider（优先 bgutil，fallback WPC）
bgutil Python 包 (pip install)   /   yt-dlp-getpot-wpc (pip install)
  ↑ HTTP                              ↑ nodriver
Docker PO Server (4416)           Portable Chromium
```

---

### 6.6 更新后的最终结论

| 层级 | 作用 | 必需 |
|----|----|----|
| Firefox 专用 profile | 登录态（cookies） | ✅ |
| cookiesfrombrowser | 会话输入 | ✅ |
| bgutil Python 插件 | provider（首选） | ✅ |
| Docker PO server | Token 计算（首选） | ✅ |
| yt-dlp-getpot-wpc | provider（fallback） | ✅（当实验激活时） |
| Portable Chromium | Token 计算（fallback） | ✅（当实验激活时） |
| extractor_args | 启用机制 | ✅ |
| js_runtimes + remote_components | EJS n-challenge 解决 | ✅ |