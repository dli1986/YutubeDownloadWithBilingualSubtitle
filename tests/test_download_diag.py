"""
下载诊断测试 — 不影响主缓存，用临时目录
用法:
    python tests/test_download_diag.py [video_id]
默认测试视频: i90w52ZtioQ (SuperSimpleSongs, 公开视频)
"""

import sys
import os
import shutil
sys.stdout.reconfigure(encoding='utf-8')
import tempfile
import yaml
import yt_dlp

# 让 import core.* 能找到项目根
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

VIDEO_ID = sys.argv[1] if len(sys.argv) > 1 else "i90w52ZtioQ"
URL = f"https://www.youtube.com/watch?v={VIDEO_ID}"

def load_config():
    cfg_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "config.yaml")
    with open(cfg_path, encoding="utf-8") as f:
        return yaml.safe_load(f)

def check_impersonation():
    print("\n[1] impersonation 后端检测")
    try:
        import curl_cffi
        print(f"  curl_cffi: {curl_cffi.__version__}")
        targets = yt_dlp.utils.ImpersonateTarget.all()
        print(f"  可用 targets: {[str(t) for t in list(targets)[:5]]}...")
    except ImportError:
        print("  curl_cffi: 未安装")
    except AttributeError:
        # yt-dlp 版本差异
        try:
            from yt_dlp.networking.impersonate import ImpersonateTarget
            print("  ImpersonateTarget 可导入")
        except ImportError:
            print("  ImpersonateTarget 不可导入（旧版 yt-dlp）")

def test_info_only(dl_cfg):
    """仅提取 info，不下载，检查格式列表"""
    print(f"\n[2] info 提取（不下载）: {URL}")
    opts = {
        'quiet': True,
        'no_warnings': False,
        'extractor_args': {'youtube': {'player_client': ['mweb', 'web']}},
        'js_runtimes': {'node': {}},
        'remote_components': ['ejs:github'],
    }
    browser = dl_cfg.get('cookies_from_browser')
    if browser:
        profile = dl_cfg.get('cookies_from_browser_profile')
        opts['cookiesfrombrowser'] = (browser, profile, None, None) if profile else (browser,)

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(URL, download=False)
    fmts = [f for f in info.get('formats', []) if f.get('height')]
    print(f"  标题: {info.get('title')}")
    print(f"  时长: {info.get('duration')}s")
    top = sorted(fmts, key=lambda x: x.get('height', 0), reverse=True)[:3]
    for f in top:
        print(f"  format {f['format_id']}: {f.get('height')}p  vcodec={f.get('vcodec','?')[:12]}  proto={f.get('protocol','?')}")
    return info

def test_download(dl_cfg, out_dir):
    """实际下载到临时目录"""
    print(f"\n[3] 实际下载测试 → {out_dir}")
    opts = {
        'format': 'bestvideo[height<=720]+bestaudio/best[height<=720]',
        'outtmpl': os.path.join(out_dir, '%(id)s.%(ext)s'),
        'merge_output_format': 'mp4',
        'writesubtitles': True,
        'writeautomaticsub': True,
        'subtitleslangs': ['en'],
        'subtitlesformat': 'json3/srv3/vtt',
        'extractor_args': {'youtube': {'player_client': ['mweb', 'web']}},
        'js_runtimes': {'node': {}},
        'remote_components': ['ejs:github'],
        'ratelimit': 1_500_000,
        'noplaylist': True,
        'retries': 3,
        'fragment_retries': 5,
        'socket_timeout': 30,
        'quiet': False,
        'no_warnings': False,
    }
    browser = dl_cfg.get('cookies_from_browser')
    if browser:
        profile = dl_cfg.get('cookies_from_browser_profile')
        opts['cookiesfrombrowser'] = (browser, profile, None, None) if profile else (browser,)

    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([URL])

    files = os.listdir(out_dir)
    print(f"\n  下载结果: {files}")
    for fn in files:
        size = os.path.getsize(os.path.join(out_dir, fn))
        print(f"  {fn}: {size/1024:.1f} KB")

if __name__ == "__main__":
    print(f"yt-dlp version: {yt_dlp.version.__version__}")
    print(f"测试视频: {URL}")

    cfg = load_config()
    dl_cfg = cfg.get('downloader', {})

    check_impersonation()

    try:
        test_info_only(dl_cfg)
    except Exception as e:
        print(f"  ERROR: {e}")
        sys.exit(1)

    tmp = tempfile.mkdtemp(prefix="subtitle_test_")
    try:
        test_download(dl_cfg, tmp)
        print("\n✓ 下载成功")
    except Exception as e:
        print(f"\n✗ 下载失败: {e}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        print(f"  临时目录已清理: {tmp}")
