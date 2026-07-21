"""
从 Windows Credential Manager 读取 copilot login 存储的 token，
写入项目根目录的 .env 文件。

用法：
    python scripts/update_copilot_token.py          # 提取并写入 .env
    python scripts/update_copilot_token.py --clear  # 删除旧凭证（然后手动运行 copilot login）

完整刷新 token 流程（CLI 无 logout 命令，需手动清除旧凭证）：
    python scripts/update_copilot_token.py --clear
    copilot login
    python scripts/update_copilot_token.py
"""

import ctypes
import ctypes.wintypes
import pathlib
import re
import sys


CRED_TYPE_GENERIC = 1


class FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.wintypes.DWORD),
                ("dwHighDateTime", ctypes.wintypes.DWORD)]


class CREDENTIAL(ctypes.Structure):
    _fields_ = [
        ("Flags",              ctypes.wintypes.DWORD),
        ("Type",               ctypes.wintypes.DWORD),
        ("TargetName",         ctypes.wintypes.LPWSTR),
        ("Comment",            ctypes.wintypes.LPWSTR),
        ("LastWritten",        FILETIME),
        ("CredentialBlobSize", ctypes.wintypes.DWORD),
        ("CredentialBlob",     ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist",            ctypes.wintypes.DWORD),
        ("AttributeCount",     ctypes.wintypes.DWORD),
        ("Attributes",         ctypes.c_void_p),
        ("TargetAlias",        ctypes.wintypes.LPWSTR),
        ("UserName",           ctypes.wintypes.LPWSTR),
    ]


def read_credential(target: str) -> tuple[str | None, str | None]:
    """Returns (token, last_written_utc_iso) or (None, None)."""
    advapi32 = ctypes.windll.advapi32
    advapi32.CredReadW.restype = ctypes.wintypes.BOOL
    advapi32.CredReadW.argtypes = [
        ctypes.wintypes.LPCWSTR,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.DWORD,
        ctypes.POINTER(ctypes.POINTER(CREDENTIAL)),
    ]
    ptr = ctypes.POINTER(CREDENTIAL)()
    ok = advapi32.CredReadW(target, CRED_TYPE_GENERIC, 0, ctypes.byref(ptr))
    if not ok:
        return None, None
    cred = ptr.contents
    raw = bytes(cred.CredentialBlob[i] for i in range(cred.CredentialBlobSize))

    # Windows Credential Manager stores strings as UTF-16LE.
    # Detect: if every second byte is 0x00, it's UTF-16LE; otherwise UTF-8.
    if len(raw) >= 2 and raw[1] == 0:
        token_str = raw.decode("utf-16-le").rstrip("\x00")
    else:
        token_str = raw.decode("utf-8").rstrip("\x00")

    # Convert FILETIME (100-ns intervals since 1601-01-01) to UTC datetime
    import datetime
    ft_low  = cred.LastWritten.dwLowDateTime
    ft_high = cred.LastWritten.dwHighDateTime
    ft = (ft_high << 32) | ft_low
    # FILETIME epoch: Jan 1 1601;  Unix epoch offset in 100-ns units
    EPOCH_DIFF = 116444736000000000
    ts = datetime.datetime(1970, 1, 1) + datetime.timedelta(microseconds=(ft - EPOCH_DIFF) // 10)
    written = ts.strftime("%Y-%m-%d %H:%M:%S UTC")

    advapi32.CredFree(ptr)
    return token_str, written


def delete_credential(target: str) -> bool:
    """从 Windows Credential Manager 删除指定凭证，返回是否成功。"""
    advapi32 = ctypes.windll.advapi32
    advapi32.CredDeleteW.restype = ctypes.wintypes.BOOL
    advapi32.CredDeleteW.argtypes = [
        ctypes.wintypes.LPCWSTR,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.DWORD,
    ]
    return bool(advapi32.CredDeleteW(target, CRED_TYPE_GENERIC, 0))


def main():
    # ── 0. --clear 模式：仅删除旧凭证 ────────────────────────────────────────
    clear_mode = "--clear" in sys.argv

    import json
    config_path = pathlib.Path.home() / ".copilot" / "config.json"
    username = None
    if config_path.exists():
        try:
            text = config_path.read_text(encoding="utf-8", errors="replace")
            # strip BOM and JS-style comments before JSON parsing
            text = text.lstrip("\ufeff")
            text = re.sub(r"(?m)^\s*//.*$", "", text)
            data = json.loads(text)
            last = data.get("lastLoggedInUser", {})
            username = last.get("login")
        except Exception as e:
            print(f"config.json 解析失败: {e}")

    if not username:
        print("无法从 ~/.copilot/config.json 读取用户名，请手动输入：", end=" ")
        username = input().strip()
        if not username:
            sys.exit("用户名不能为空")

    # CLI 不同版本使用的 target key 格式不同，依次尝试
    target_candidates = [
        f"https://github.com:{username}.copilot-cli",   # 新格式（v1.0.71+）
        f"copilot-cli/https://github.com:{username}",   # 旧格式
    ]

    if clear_mode:
        deleted = False
        for target in target_candidates:
            if delete_credential(target):
                print(f"✓ 已删除凭证: {target}")
                deleted = True
        if not deleted:
            print("未找到任何 copilot 凭证（可能已删除或从未写入）")
        print("现在运行: copilot login")
        print("授权完成后再运行: python scripts/update_copilot_token.py")
        sys.exit(0)

    token, written, target = None, None, None
    for candidate in target_candidates:
        t, w = read_credential(candidate)
        if t:
            token, written, target = t, w, candidate
            break

    print(f"读取凭证: {target or target_candidates[0]}")

    if not token:
        sys.exit(
            f"未找到凭证（尝试过: {target_candidates}）。\n"
            "请先执行完整刷新流程:\n"
            "  python scripts/update_copilot_token.py --clear\n"
            "  copilot login\n"
            "  python scripts/update_copilot_token.py"
        )

    print(f"Token     : [已找到，共 {len(token)} 字符，不显示]")
    print(f"写入时间  : {written}  ← 确认这是刚才 login 的时间")

    # ── 2. 写入 .env ─────────────────────────────────────────────────────────
    env_path = pathlib.Path(__file__).parent.parent / ".env"

    if env_path.exists():
        content = env_path.read_text(encoding="utf-8")
        # 替换已有的 COPILOT_GITHUB_TOKEN 行（含注释行）
        new_content = re.sub(
            r"(?m)^#?\s*COPILOT_GITHUB_TOKEN=.*$",
            f"COPILOT_GITHUB_TOKEN={token}",
            content,
        )
        if "COPILOT_GITHUB_TOKEN=" not in new_content:
            new_content += f"\nCOPILOT_GITHUB_TOKEN={token}\n"
    else:
        new_content = (
            "# GitHub Copilot\n"
            "COPILOT_ENABLED=true\n"
            f"COPILOT_GITHUB_TOKEN={token}\n"
        )

    env_path.write_text(new_content, encoding="utf-8")
    print(f"✓ Token 已写入 {env_path}")

    # ── 3. 验证 token 并列出可用模型 ─────────────────────────────────────────
    print("\n正在验证 token 并查询可用模型...")
    try:
        import asyncio
        from copilot import CopilotClient

        async def _list_models():
            async with CopilotClient(github_token=token) as client:
                return await client.list_models()

        models = asyncio.run(_list_models())
        print(f"✓ 认证成功，共 {len(models)} 个可用模型：\n")

        # 按名称前缀分组显示
        for m in models:
            mid = getattr(m, "id", None) or (m.get("id") if isinstance(m, dict) else str(m))
            print(f"  {mid}")

        print(
            "\n将上面的模型 ID 填入 config.yaml：\n"
            "  translator:\n"
            "    default_provider: \"github_copilot\"\n"
            "    github_copilot:\n"
            "      enabled: true\n"
            "      model: \"<在上面选一个 ID>\""
        )
    except ImportError:
        print("（github-copilot-sdk 未安装，跳过模型验证）")
    except Exception as e:
        print(f"✗ 模型查询失败: {e}")


if __name__ == "__main__":
    main()
