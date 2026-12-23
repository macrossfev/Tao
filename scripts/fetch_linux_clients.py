#!/usr/bin/env python3
"""fetch_linux_clients.py — 取 QQ 与微信官方 Linux 安装包（README 三十一节；队长补令 2026-12-05）.

来源白名单（补令第 1 条）：
  - qq.com 本域或以 ``.qq.com`` 结尾的 https 主机
  - 精确主机 ``qqdl.gtimg.cn``（腾讯自家下载 CDN；whois 注册人＝深圳市腾讯计算机系统有限公司，
    NS＝ns1~ns4.qq.com——队长 2026-12-05 23:17 一手核实）

流程：
  1. 微信直链从官方页 https://linux.weixin.qq.com/ 解析（页面直接挂着 WeChatLinux_x86_64.deb）。
  2. QQ 原始 URL 每次从官方配置 https://im.qq.com/proxy/domain/qq-web.cdn-go.cn/im.qq.com_new/latest/rainbow/pcConfig.json
     的 Linux.x64DownloadUrl.deb 取——不在脚本里写死兜底链接；取不到或不在白名单内报错退出。
  3. qqdl.gtimg.cn 对无签名请求整站 403（实测）：签名只走官方接口
     https://im.qq.com/http2rpc/gotrpc/noauth/trpc.qqntv2.urlsign.UrlSign/GetSign
     （x-oidb 头照 nixpkgs qq 包同款）；返回的签名 URL 必须与原始 URL 同 scheme／主机／路径、
     只多查询参数，对不上即拒绝下载。签名 URL 带时效 token，不落盘、不进 manifest。
  4. sha256 钉死（下方 PINNED_SHA256）：已存在且相符的文件跳过（幂等）；下载后不符即拒绝；
     pcConfig 换版本导致 sha256 变化＝钉死值过期，报错停下，不自动换包。
  5. 写 static/installers/linux/manifest.json：文件名、来源 URL（原始、不带签名）、
     字节数、sha256、取包时间、版本号（从 deb control 读，标准库手工解 ar＋tar）。

只标准库；幂等可重跑。退出码 0＝成功，1＝来源／校验失败。
"""
from __future__ import annotations

import datetime as _dt
import gzip
import io
import json
import lzma
import re
import sys
import tarfile
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

SCRIPTS_DIR = Path(__file__).resolve().parent
OUT_DIR = SCRIPTS_DIR.parent / "static" / "installers" / "linux"

WECHAT_PAGE = "https://linux.weixin.qq.com/"
WECHAT_FILENAME = "WeChatLinux_x86_64.deb"
QQ_PCCONFIG = (
    "https://im.qq.com/proxy/domain/qq-web.cdn-go.cn/"
    "im.qq.com_new/latest/rainbow/pcConfig.json"
)
QQ_FILENAME_RE = re.compile(r"^QQ_[\w.]+_amd64_\d+\.deb$")
GETSIGN_URL = (
    "https://im.qq.com/http2rpc/gotrpc/noauth/trpc.qqntv2.urlsign.UrlSign/GetSign"
)
_GETSIGN_HEADERS = {
    "Content-Type": "application/json",
    # nixpkgs qq 包同款；无此头返回 retcode 4001 "not authorized"
    "x-oidb": json.dumps({"uint32_command": "0x9b8e", "uint32_service_type": 1}),
}

# sha256 钉死（补令第 4 条）：2026-12-05 首次取包实算。
# 换版本＝这里的钉死值过期，脚本报错停下，不自动换包。
PINNED_SHA256 = {
    WECHAT_FILENAME: "d5b21c6e21186a58b2c2fd41712a4ef90f9452735931a6b8500e85c5b0913b0b",
    "QQ_3.2.36_261202_amd64_01.deb": "a294bfa86aa1c660734a061301ee3fe39b3349d707cd27f7bbaf0cb3d6621ec9",
}

# 回环／官方域请求不走环境代理（studio-browser 同款姿势）。
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class SourceError(Exception):
    """来源／校验失败（退出码 1）。"""


# ---------------------------------------------------------------- 白名单校验
def host_allowed(host: str | None) -> bool:
    """白名单＝qq.com 本域或以 .qq.com 结尾，或恰为 qqdl.gtimg.cn（补令第 1 条）."""
    if not host:
        return False
    host = host.lower()
    return host == "qq.com" or host.endswith(".qq.com") or host == "qqdl.gtimg.cn"


def validate_source_url(url: str) -> str:
    """https 且主机在白名单内；通过返回 url，不通过抛 SourceError."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not host_allowed(parts.hostname):
        raise SourceError(f"来源 URL 不在白名单内: {url}")
    return url


def signed_url_consistent(original: str, signed: str) -> bool:
    """签名 URL 必须与原始 URL 同 scheme／主机／端口／路径、只多查询参数（补令第 3 条）."""
    a, b = urlsplit(original), urlsplit(signed)
    return (
        a.scheme == b.scheme
        and (a.hostname or "") == (b.hostname or "")
        and (a.port or (443 if a.scheme == "https" else 80))
        == (b.port or (443 if b.scheme == "https" else 80))
        and a.path == b.path
    )


# ---------------------------------------------------------------- 官方页解析
def _http_get(url: str, timeout: int = 30) -> bytes:
    with OPENER.open(url, timeout=timeout) as resp:
        return resp.read()


def resolve_wechat_url() -> str:
    """微信官方页解析 x86_64 deb 直链."""
    page = _http_get(WECHAT_PAGE).decode("utf-8", "replace")
    links = re.findall(r'https://[A-Za-z0-9./_-]+\.deb', page)
    cands = sorted({u for u in links if WECHAT_FILENAME in u})
    if not cands:
        raise SourceError(f"微信官方页 {WECHAT_PAGE} 没解析到 {WECHAT_FILENAME} 直链")
    if len(cands) != 1:
        raise SourceError(f"微信直链解析到多 candidates，停下不猜: {cands}")
    return validate_source_url(cands[0])


def resolve_qq_url() -> tuple[str, str]:
    """QQ 原始 URL 从官方 pcConfig 取，返回 (url, version)。不写死兜底链接."""
    data = json.loads(_http_get(QQ_PCCONFIG).decode("utf-8", "replace"))
    linux = data.get("Linux") or {}
    url = (linux.get("x64DownloadUrl") or {}).get("deb") or ""
    version = str(linux.get("version") or "")
    if not url or not version:
        raise SourceError(f"pcConfig 没有 Linux.x64DownloadUrl.deb／version: keys={sorted(data)}")
    validate_source_url(url)
    fname = url.rsplit("/", 1)[-1]
    if not QQ_FILENAME_RE.match(fname):
        raise SourceError(f"pcConfig 的 deb 文件名不像 x86_64 官方包: {url}")
    return url, version


def qq_sign(original: str) -> str:
    """官方 GetSign 换签名 URL；一致性不符即拒绝（补令第 3 条）."""
    req = urllib.request.Request(
        GETSIGN_URL,
        data=json.dumps({"url": original}).encode("utf-8"),
        headers=_GETSIGN_HEADERS,
        method="POST",
    )
    try:
        with OPENER.open(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception as exc:
        raise SourceError(f"GetSign 请求失败: {exc}") from exc
    if payload.get("retcode") != 0:
        raise SourceError(f"GetSign 返回失败: retcode={payload.get('retcode')} msg={payload.get('message')!r}")
    signed = ((payload.get("data") or {}).get("url") or "")
    if not signed or not signed_url_consistent(original, signed):
        raise SourceError(f"签名 URL 与原始 URL 不一致，拒绝下载: original={original} signed={signed}")
    return signed


# ---------------------------------------------------------------- deb 工具
def sha256_file(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def deb_control_version(path: Path) -> str:
    """读 deb（ar 归档）里 control.tar.{xz,gz} 的 Version 字段，只标准库."""
    with open(path, "rb") as f:
        if f.read(8) != b"!<arch>\n":
            raise SourceError(f"不是合法 deb(ar) 文件: {path}")
        while True:
            hdr = f.read(60)
            if len(hdr) < 60:
                break
            name = hdr[0:16].decode("ascii", "replace").strip().rstrip("/")
            size = int(hdr[48:58].decode("ascii", "replace").strip() or 0)
            if name.startswith("control.tar"):
                blob = f.read(size)
                if name.endswith(".xz"):
                    raw = lzma.decompress(blob)
                elif name.endswith(".gz"):
                    raw = gzip.decompress(blob)
                else:
                    raise SourceError(f"control.tar 压缩格式不支持: {name}")
                tf = tarfile.open(fileobj=io.BytesIO(raw), mode="r:")
                ctrl = next(m for m in tf.getmembers() if m.name.lstrip("./") == "control")
                text = tf.extractfile(ctrl).read().decode("utf-8", "replace")
                for line in text.splitlines():
                    if line.startswith("Version:"):
                        return line.split(":", 1)[1].strip()
                raise SourceError(f"control 里没有 Version 字段: {path}")
            f.seek((f.tell() + size + 1) & ~1, 0)  # ar 成员 2 字节对齐
    raise SourceError(f"deb 里没找到 control.tar: {path}")


# ---------------------------------------------------------------- 取包
def _download(url: str, dest: Path, pinned: str) -> None:
    tmp = dest.with_suffix(dest.suffix + ".part")
    h = __import__("hashlib").sha256()
    try:
        with OPENER.open(url, timeout=120) as resp, open(tmp, "wb") as out:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                h.update(chunk)
                out.write(chunk)
        digest = h.hexdigest()
        if digest != pinned:
            raise SourceError(
                f"sha256 不符即拒绝（钉死值过期或包被换）: {dest.name} "
                f"got={digest} pinned={pinned}"
            )
        tmp.replace(dest)
    finally:
        if tmp.exists():
            tmp.unlink()


def fetch_one(filename: str, source_url: str, download_url: str) -> dict:
    """取一个包：已在且 sha 相符跳过；否则下载＋校验。返回 manifest 条目."""
    dest = OUT_DIR / filename
    pinned = PINNED_SHA256[filename]
    if dest.is_file() and sha256_file(dest) == pinned:
        print(f"[skip] {filename} 已存在且 sha256 相符")
        got_at = None
    else:
        print(f"[get ] {filename} ← {download_url}")
        got_at = _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S %z")
        _download(download_url, dest, pinned)
    if sha256_file(dest) != pinned:  # 跳过路径的兜底复核
        raise SourceError(f"本地文件 sha256 与钉死值不符: {dest}")
    version = deb_control_version(dest)
    entry = {
        "filename": filename,
        "source_url": source_url,
        "bytes": dest.stat().st_size,
        "sha256": sha256_file(dest),
        "version": version,
        "fetched_at": got_at,
    }
    if got_at is None:
        # 幂等跳过：沿用旧 manifest 的取包时间，没有就用文件 mtime
        old = _load_manifest()
        prev = next((e for e in old if e.get("filename") == filename), None)
        entry["fetched_at"] = (prev or {}).get("fetched_at") or _dt.datetime.fromtimestamp(
            dest.stat().st_mtime, _dt.timezone(_dt.timedelta(hours=8))
        ).strftime("%Y-%m-%d %H:%M:%S %z")
    return entry


def _load_manifest() -> list:
    p = OUT_DIR / "manifest.json"
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except (OSError, json.JSONDecodeError):
            pass
    return []


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    entries: dict[str, dict] = {e["filename"]: e for e in _load_manifest()}

    # 微信：官方页解析直链（qq.com 域，直下）
    wechat_url = resolve_wechat_url()
    print(f"[info] 微信直链: {wechat_url}")
    entries[WECHAT_FILENAME] = fetch_one(WECHAT_FILENAME, wechat_url, wechat_url)

    # QQ：pcConfig 取原始 URL → 白名单校验 → 官方 GetSign 签名后下载
    qq_url, pc_version = resolve_qq_url()
    print(f"[info] QQ 原始 URL: {qq_url} (pcConfig version {pc_version})")
    signed = qq_sign(qq_url)
    entries[qq_url.rsplit("/", 1)[-1]] = fetch_one(
        qq_url.rsplit("/", 1)[-1], qq_url, signed
    )

    # manifest 按文件名排序写盘（原始 URL，不带签名）
    out = [entries[k] for k in sorted(entries)]
    (OUT_DIR / "manifest.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    for e in out:
        print(f"[ok  ] {e['filename']} {e['bytes']}B sha256={e['sha256'][:16]}… version={e['version']} at={e['fetched_at']}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SourceError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        sys.exit(1)
