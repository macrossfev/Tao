#!/usr/bin/env python3
"""tao · 网络与代理（backend）— J 2026-12-24 批首班，功能非发布版.

范围（工单 network-1224/scope.md）：
- 三种模式：direct（直连，默认，保留旧配置）／reuse（复用已有 HTTP 混合代理，
  手填本机/内网地址:端口，用户主动检测确认）／mihomo（Tao 自管的独立 mihomo
  子进程，只管理自己拉起的可信本地二进制，回环私有端口避冲突）。
- 不下载/打包内核（缺内核清晰提示）、不改系统代理、不开 TUN、不动 DNS；
  内核只认 PATH 与固定白名单位置，不接受任意可执行路径（r2 验收收紧）。
- 订阅导入：HTTPS URL、clash://install-config?url=、clash-verge://install-config?url=、
  YAML 文本；拉取限 https、限跳数/体积/时限、拒绝内网地址绕行；YAML 一律
  safe_load 解析（外部 YAML 指令不执行），只按白名单字段提取受支持的节点，
  自生成受控配置（规则仅 MATCH 一条、选择组 TaoExit，组内不含 DIRECT——
  固定节点选择不回退直连）。订阅 URL 与订阅内容属敏感，加密强制：URL 只进
  保险箱代码表（net_sub_url）、内容只落 sops 密文；保险箱没配置/上锁一律
  拒绝保存并明说（无明文兜底，不在持久目录留明文订阅或运行配置；受控配置
  落 tmpfs，stop／起前清理，删不掉留痕不静默）。
- 路由策略（模型调用与连通检测共用同一函数 route_for）：启用代理后国外 AI
  默认走代理、国内（预设 cn_direct=True）与未知自定义默认直连，均可按模型
  覆盖；策略判代理而代理不可用时请求按原路失败并报「代理连不上」，
  绝不偷偷改直连（fail-closed）。策略按目的地（base_url 主机）判定，
  不凭模型名字猜。
- 出口选择是运行时状态（经 mihomo external-controller 改选择组），代码不写死节点。

接口（backend/main.py 挂 /api/network*）；席位侧经 CLI 供 tao_seat.sh 取代理：
    python3 network_proxy.py route --model <模型> --base-url <接口地址>
stdout 单行：direct 或 http://127.0.0.1:<port>；退出码 0/3（3＝策略要代理但拿不到
URL，脚本此时也不导出直连兜底——代理缺失就让它连不上，不静默改直连）。

可打桩点：_sec()／_llm()（保险箱与预设按模块属性惰性加载）、urlopen（拉取/检测）、
Popen／shutil.which（mihomo 子进程）。测试一律合成数据，不碰真订阅、真网络。
"""

from __future__ import annotations

import importlib.util
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from urllib.request import urlopen

APP_DIR = Path(os.environ.get("APP_DIR", "/app"))
DATA_DIR = APP_DIR / "data"
NET_DIR = DATA_DIR / "network"
CONFIG_PATH = DATA_DIR / "network-proxy.json"      # 非敏感配置（模式/路由/覆盖/选项）
RUNTIME_PATH = NET_DIR / "runtime.json"            # mihomo 运行态（pid/端口；不含密钥）
SUB_CACHE_SOPS = NET_DIR / "sub-cache.yaml.sops"   # 订阅内容唯一落盘形态：sops 加密
MIHOMO_LOG = NET_DIR / "mihomo.log"
# 自生成受控配置（含节点凭据）落 tmpfs，不进持久目录；含控制器密钥的元数据同处 0600。
# 清理边界：stop／start 起前各清一次；删不掉时把具体路径打进日志与运行态，不静默残留。
_TMP_ROOT = Path(os.environ.get("TAO_NET_TMP_ROOT", "/dev/shm/tao-net"))
_TMP_META = _TMP_ROOT / "runtime-meta.json"        # {ctrl_secret, config_path, stale_paths}
# 可信内核白名单（r2 验收：不接受任意可执行路径）——PATH 发现 + 下表固定位置
_KERNEL_TRUSTED_PATHS = ("/usr/local/bin/mihomo", "/app/bin/mihomo", "/app/deps/mihomo/mihomo")

MODES = ("direct", "reuse", "mihomo")
VIA = ("direct", "proxy")
GROUP_NAME = "TaoExit"                # 自生成配置里唯一的出口选择组
SUPPORTED_NODE_TYPES = ("ss", "ssr", "vmess", "vless", "trojan", "hysteria",
                        "hysteria2", "tuic", "socks5", "http", "snell",
                        "anytls", "wireguard")
MAX_SUB_BYTES = 5 * 1024 * 1024       # 订阅体积上限（5 MiB）
FETCH_TIMEOUT_S = 20                  # 订阅拉取时限
MAX_REDIRECTS = 3                     # 订阅拉取重定向上限
DETECT_TIMEOUT_S = 6                  # 复用代理检测时限
COMMON_PROXY_PORTS = (7890, 7897, 7891, 1080, 10808, 2080, 8080, 3128)  # 仅提示用
SELECT_TIMEOUT_S = 10.0               # mihomo 起动就绪等待
SCHED_TICK_S = 300.0                  # 定时更新线程的轮询步长

_LOCK = threading.RLock()
_proc: subprocess.Popen | None = None   # 本进程拉起的 mihomo
_sched_stop = threading.Event()

# 深链前缀（大小写不敏感）；url= 参数值才订阅源
_DEEP_LINK_RE = re.compile(r"^(clash|clash-verge)://install-config\?(.*)$", re.I)


class NetworkError(Exception):
    """status: bad_params | not_found | locked | fetch | parse | kernel | state."""

    def __init__(self, status: str, detail: str = ""):
        super().__init__(detail or status)
        self.status = status
        self.detail = detail or status


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _sec():
    """backend.secrets 惰性加载（包内相对导入；单文件测试直载同目录）."""
    try:
        from . import secrets as sec  # noqa: PLC0415 — 惰性，测试好打桩
        return sec
    except ImportError:
        spec = importlib.util.spec_from_file_location(
            "studio_secrets", str(Path(__file__).resolve().parent / "secrets.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod


def _llm():
    """backend.llm_launcher 惰性加载（测试比对用；路由主路径不再依赖它）."""
    try:
        from . import llm_launcher as llm  # noqa: PLC0415
        return llm
    except ImportError:
        spec = importlib.util.spec_from_file_location(
            "studio_llm", str(Path(__file__).resolve().parent / "llm_launcher.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod


# ---------------------------------------------------------------- 配置读写

def default_config() -> dict:
    """默认配置＝直连＋旧配置原样保留（scope：默认保留旧配置）."""
    return {
        "mode": "direct",
        "reuse": {"host": "", "port": 0, "confirmed": False},
        "mihomo": {"bin": "", "select_group": GROUP_NAME, "select_node": ""},
        "routing": {"foreign": "proxy", "cn": "direct", "unknown": "direct"},
        "overrides": {},                  # 模型名 → proxy|direct（auto/删掉＝跟默认）
        "sub": {"update_interval_hours": 0, "updated_at": "", "node_count": 0,
                "source_kind": "", "storage": "", "last_error": ""},
    }


def load_config() -> dict:
    """读配置文件；缺失/坏文件回默认（默认保留旧配置＝直连），不抛."""
    cfg = default_config()
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return cfg
    if not isinstance(data, dict):
        return cfg
    if isinstance(data.get("mode"), str):
        cfg["mode"] = data["mode"]
    if isinstance(data.get("overrides"), dict):
        cfg["overrides"] = {str(kk): str(vv) for kk, vv in data["overrides"].items()}
    for k in ("reuse", "mihomo", "routing", "sub"):
        if isinstance(data.get(k), dict):
            cfg[k].update({kk: vv for kk, vv in data[k].items() if kk in cfg[k]})
    if cfg["mode"] not in MODES:
        cfg["mode"] = "direct"
    return cfg


def save_config(cfg: dict) -> dict:
    """配置整体校验后原子落盘（0600）；不碰敏感真值."""
    if cfg.get("mode") not in MODES:
        raise NetworkError("bad_params", "模式只能是 直连／复用已有代理／独立 mihomo")
    if cfg["routing"].get("foreign") not in VIA or \
       cfg["routing"].get("cn") not in VIA or cfg["routing"].get("unknown") not in VIA:
        raise NetworkError("bad_params", "路由取值只能是 proxy／direct")
    ov = cfg.get("overrides") or {}
    clean_ov: dict[str, str] = {}
    for k, v in ov.items():
        name = str(k).strip()
        val = str(v).strip()
        if not name or len(name) > 80:
            raise NetworkError("bad_params", "模型覆盖里的模型名为空或过长")
        if val not in ("proxy", "direct"):
            raise NetworkError("bad_params", f"模型覆盖只能是 proxy／direct（{name}）")
        clean_ov[name] = val
    cfg["overrides"] = clean_ov
    if cfg["mode"] == "reuse":
        _validate_reuse(cfg["reuse"])
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = None, None
    import tempfile  # noqa: PLC0415 — 顶部已够多，局部用
    fd, tmp = tempfile.mkstemp(prefix="netcfg-", suffix=".json.tmp", dir=str(CONFIG_PATH.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=1)
        os.chmod(tmp, 0o600)
        os.replace(tmp, CONFIG_PATH)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:
        os.chmod(CONFIG_PATH, 0o600)
    except OSError:
        pass
    return cfg


def _validate_reuse(reuse: dict) -> None:
    """复用代理地址校验：仅本机／内网地址＋合理端口（公网地址拒掉）."""
    host = str(reuse.get("host") or "").strip().lower()
    try:
        port = int(reuse.get("port") or 0)
    except (TypeError, ValueError):
        raise NetworkError("bad_params", "代理端口要是数字") from None
    if not host:
        raise NetworkError("bad_params", "先填代理地址（本机或内网 IP）")
    if len(host) > 253:
        raise NetworkError("bad_params", "代理地址过长")
    if not (1024 <= port <= 65535):
        raise NetworkError("bad_params", "代理端口要在 1024～65535")
    infos: list[tuple] = []
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise NetworkError("bad_params", f"代理地址解析不了：{host}") from None
    ips = {i[4][0] for i in infos}
    for ip in ips:
        addr = ipaddress.ip_address(ip)
        if not (addr.is_private or addr.is_loopback or addr.is_link_local):
            raise NetworkError(
                "bad_params",
                "代理地址应是本机或内网（容器里宿主用 host.docker.internal 或宿主内网 IP），"
                f"不该是公网地址（{host}）")
    reuse["host"] = host
    reuse["port"] = port


# ---------------------------------------------------------------- 路由策略（共用）

# r3 验收：预设分桶改用本文件内置的真实地址表（主机 → 是否国内直连），不再惰性导入
# llm_launcher——那条链会拖 cryptography 等重模块，加载失败曾被吞成空桶，把国外预设
# 掉进 unknown 默认直连（fail-open）。表是公开 API 地址、非敏感；与 PRESETS 的漂移由
# tests/test_network_proxy.py 文本解析比对钉住（不依赖导入成功）。
PRESET_HOST_BUCKETS: dict[str, bool] = {
    "open.bigmodel.cn": True,                    # 智谱 GLM（国内直连预设）
    "api.moonshot.cn": True,                     # Kimi
    "api.deepseek.com": True,                    # DeepSeek
    "api.minimax.cn": True,                      # MiniMax 中国站
    "api.anthropic.com": False,                  # Anthropic（国外，默认代理）
    "api.openai.com": False,                     # OpenAI（国外，默认代理）
    "generativelanguage.googleapis.com": False,  # Google Gemini（国外，默认代理）
}


def _preset_hosts() -> dict[str, bool]:
    """预设分桶表（静态内置，无 I/O、无导入依赖、不会为空——drift 由测试钉住）."""
    return dict(PRESET_HOST_BUCKETS)


def _strip_1m(model: str) -> str:
    return re.sub(r"\[1m\]\s*$", "", model or "").strip()


def proxy_url(cfg: dict | None = None) -> str:
    """当前模式的代理地址（http://host:port）。mihomo 没在跑时回运行态里的
    端口拼 URL（连接时失败并明确报「代理未运行」，绝不回空导致偷偷直连）；
    两样都没有回空串（调用方按 direct 处理，只发生在 direct 模式）."""
    cfg = cfg or load_config()
    if cfg["mode"] == "reuse":
        host, port = cfg["reuse"].get("host"), cfg["reuse"].get("port")
        if host and port:
            return f"http://{host}:{port}"
        return ""
    if cfg["mode"] == "mihomo":
        rt = _read_runtime()
        port = rt.get("mixed_port")
        if port:
            return f"http://127.0.0.1:{port}"
        return ""
    return ""


def route_for(base_url: str, model: str = "", cfg: dict | None = None) -> dict:
    """模型调用与连通检测共用的路由判定（scope 第 3 条）.

    回 {"via": "direct"|"proxy", "proxy_url": str, "reason": str}。判定顺序：
    模式 direct → 一律直连；按模型覆盖 → 按目的地主机分桶（预设 cn_direct
    分国内外，未知自定义跟 routing.unknown）→ 策略 proxy 时给当前代理 URL
    （拿不到 URL 也报 proxy、URL 留空，由调用方明确报错，不改直连）。
    """
    cfg = cfg or load_config()
    host = (urllib.parse.urlparse(base_url or "").hostname or "").lower()
    via_direct = {"via": "direct", "proxy_url": "", "reason": "直连模式"}
    if cfg["mode"] == "direct":
        return via_direct
    m = (model or "").strip()
    ov = cfg.get("overrides") or {}
    pick = ov.get(m) or ov.get(_strip_1m(m)) or ""
    if not pick:
        buckets = _preset_hosts()
        if host in buckets:
            pick = cfg["routing"].get("cn" if buckets[host] else "foreign") or "direct"
            src = "国内直连预设" if buckets[host] else "国外代理预设"
        else:
            pick = cfg["routing"].get("unknown") or "direct"
            src = "自定义接口"
    else:
        src = "按模型覆盖"
    if pick == "direct":
        return {"via": "direct", "proxy_url": "", "reason": src + "：直连"}
    return {"via": "proxy", "proxy_url": proxy_url(cfg), "reason": src + "：走代理"}


# ---------------------------------------------------------------- 订阅：输入归一

def normalize_sub_input(raw: str) -> dict:
    """订阅输入归一：HTTPS URL／clash://install-config?url=／clash-verge://…／原样。

    深链只取 url= 参数值并完整保留内层参数（内层 URL 自己的 query 不截断——
    naive split('&') 会丢 token）；其余深链参数忽略（Tao 自生成配置，不吃外部指令）。
    """
    text = (raw or "").strip()
    if not text or len(text) > 4096:
        raise NetworkError("bad_params", "订阅内容为空或过长")
    m = _DEEP_LINK_RE.match(text)
    if m:
        qs = m.group(2)
        params = urllib.parse.parse_qs(qs, keep_blank_values=True)
        url = (params.get("url") or [""])[0].strip()
        if not url:
            raise NetworkError("bad_params", "深链里没有 url= 参数")
        return {"kind": "deep_link", "url": url}
    if text.startswith("https://"):
        return {"kind": "url", "url": text}
    if text.startswith("http://"):
        raise NetworkError("bad_params", "订阅只收 https://（明文 http 不收，防订阅内容与令牌被半路看见）")
    raise NetworkError("bad_params", "认不出订阅来源：要 https:// 链接、clash:// 或 clash-verge:// 深链")


def _assert_public_https(url: str) -> None:
    """拉取前置：仅 https；主机解析出的所有 IP 都不得是内网/回环/链路本地
    （拒绝内网绕行）。解析失败也拒."""
    parts = urllib.parse.urlparse(url)
    if parts.scheme != "https":
        raise NetworkError("bad_params", "订阅地址只收 https://")
    host = parts.hostname or ""
    if not host:
        raise NetworkError("bad_params", "订阅地址缺主机名")
    try:
        infos = socket.getaddrinfo(host, parts.port or 443, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise NetworkError("fetch", f"订阅域名解析不了：{host}") from None
    for info in infos:
        addr = ipaddress.ip_address(info[4][0])
        if not addr.is_global:
            raise NetworkError("fetch",
                               f"订阅地址指向内网／保留地址（{host} → {info[4][0]}），已拒绝")


class _PublicRedirectHandler(urllib.request.HTTPSHandler):
    """重定向兜底：每一跳都重新过 https＋公网校验，不给内网绕行留缝."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: N802
        try:
            _assert_public_https(newurl)
        except NetworkError as e:
            raise urllib.error.URLError(f"重定向被拒：{e.detail}") from None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_subscription(url: str) -> str:
    """限时限量的订阅拉取（文本）。重定向逐跳公网校验；超长截断判失败."""
    _assert_public_https(url)
    opener = urllib.request.build_opener(_PublicRedirectHandler())
    req = urllib.request.Request(url, headers={"User-Agent": "clash-verge/tao"})
    try:
        with opener.open(req, timeout=FETCH_TIMEOUT_S) as resp:
            code = resp.getcode() or 0
            raw = resp.read(MAX_SUB_BYTES + 1)
            ctype = (resp.headers.get("Content-Type") or "")
    except urllib.error.HTTPError as e:
        raise NetworkError("fetch", f"订阅拉取失败：HTTP {e.code}") from None
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
        why = getattr(e, "reason", "") or str(e)
        raise NetworkError("fetch", f"订阅连不上（{why}）") from None
    if code != 200:
        raise NetworkError("fetch", f"订阅拉取失败：HTTP {code}")
    if len(raw) > MAX_SUB_BYTES:
        raise NetworkError("fetch", f"订阅超过体积上限（{MAX_SUB_BYTES // 1024 // 1024} MiB）")
    text = raw.decode("utf-8", "replace")
    if "proxies:" not in text and "proxy-providers" in text:
        raise NetworkError("parse", "订阅是 proxy-providers 形式，Tao 暂不拉二级链接，请导出完整节点")
    return text


# ---------------------------------------------------------------- 订阅：安全解析

def _sanitize(v, depth: int = 0):
    """字段白名单式过滤：只留标量／纯标量列表／浅层字典，其他一律丢弃
    （外部 YAML 里的任何可执行结构到不了生成配置）。"""
    if depth > 4:
        return None
    if isinstance(v, bool) or isinstance(v, (int, float)) or v is None:
        return v
    if isinstance(v, str):
        return v if len(v) <= 2048 else v[:2048]
    if isinstance(v, list):
        out = [_sanitize(x, depth + 1) for x in v[:64]]
        return [x for x in out if x is not None]
    if isinstance(v, dict):
        out = {}
        for k, vv in list(v.items())[:64]:
            ks = str(k)
            if not ks or ks.startswith(("__", "!")):
                continue
            sv = _sanitize(vv, depth + 1)
            if sv is not None:
                out[ks[:64]] = sv
        return out
    return None


def parse_subscription(text: str) -> dict:
    """safe_load 解析订阅 → 节点白名单提取（不做任何指令执行）.

    回 {"nodes": [...], "raw_count": n}。节点必须是 dict、带 name/type/server、
    type 在受支持清单里；name 去重（重名追加序号）。非 dict 顶层／缺 proxies
    列表都按解析失败拒掉。
    """
    try:
        import yaml  # noqa: PLC0415
    except ImportError:
        raise NetworkError("state", "服务器缺 PyYAML，装好再导订阅") from None
    if len(text.encode("utf-8")) > MAX_SUB_BYTES:
        raise NetworkError("parse", "订阅内容超过体积上限")
    try:
        doc = yaml.safe_load(text)
    except Exception as e:  # noqa: BLE001 — yaml 异常族都当解析失败（含自定义标签拒绝）
        raise NetworkError("parse", f"订阅 YAML 解析不了（已按安全模式加载，外部指令不执行）：{e}") from None
    if not isinstance(doc, dict):
        raise NetworkError("parse", "订阅顶层不是键值结构")
    proxies = doc.get("proxies")
    if not isinstance(proxies, list) or not proxies:
        raise NetworkError("parse", "订阅里没有 proxies 节点列表")
    seen: set[str] = set()
    nodes: list[dict] = []
    for raw in proxies[:512]:
        if not isinstance(raw, dict):
            continue
        ntype = str(raw.get("type") or "").strip().lower()
        name = str(raw.get("name") or "").strip()
        server = str(raw.get("server") or "").strip()
        if ntype not in SUPPORTED_NODE_TYPES or not name or not server:
            continue
        if len(name) > 128:
            name = name[:128]
        base, i = name, 1
        while name in seen:
            i += 1
            name = f"{base}-{i}"
        seen.add(name)
        clean = _sanitize(raw) or {}
        clean["name"], clean["type"], clean["server"] = name, ntype, server
        nodes.append(clean)
    if not nodes:
        raise NetworkError("parse", "订阅里没有受支持的节点（type 白名单外全丢弃）")
    return {"nodes": nodes, "raw_count": len(proxies)}


def build_controlled_config(nodes: list[dict], mixed_port: int, ctrl_port: int,
                            secret: str) -> str:
    """自生成受控配置：规则只 MATCH 一条、出口只 TaoExit 选择组、回环绑定、关局域网
    共享；不写 DNS、不开 TUN、不碰系统代理。组内不放 DIRECT（r2 收紧：固定节点
    选择不回退直连——要直连请把模式设回 direct，不给代理层偷偷直连的口子）。"""
    lines = [
        "# Tao 自生成（network_proxy.py）——只当 Tao 自己的出口，不改系统任何网络设置",
        f"mixed-port: {mixed_port}",
        "bind-address: 127.0.0.1",
        "allow-lan: false",
        "mode: rule",
        "log-level: warning",
        "ipv6: false",
        f"external-controller: 127.0.0.1:{ctrl_port}",
        f"secret: {secret}",
        "proxies:",
    ]
    import json as _json  # noqa: PLC0415
    for n in nodes:
        lines.append("  - " + _json.dumps(n, ensure_ascii=False))
    lines += [
        "proxy-groups:",
        f"  - name: {GROUP_NAME}",
        "    type: select",
        "    proxies:",
    ]
    for n in nodes:
        lines.append(f"      - {n['name']}")
    lines += ["rules:", f"  - MATCH,{GROUP_NAME}"]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- 订阅：存储（加密优先）

def _vault_pub() -> str:
    try:
        return (_sec()._refs_pub() or "").strip()
    except Exception:  # noqa: BLE001 — 保险箱未配置/读不了＝没有公钥
        return ""


def store_subscription_url(url: str) -> str:
    """订阅 URL 只进保险箱代码表（net_sub_url）——加密强制，无明文兜底（r2 收紧）.

    保险箱未配置／上锁一律拒存并明说（先解锁／先建保险箱），不在任何目录留明文.
    """
    sec = _sec()
    st = sec.state()
    if st == "unlocked":
        try:
            sec.ref_set("net_sub_url", url, note="网络与代理")
            return "vault"
        except sec.SecretsError as e:
            raise NetworkError("state", f"订阅地址写保险箱失败：{e.detail}") from None
    if st == "locked":
        raise NetworkError("locked", "保险箱已上锁，订阅地址没有存：先在顶栏「🔑 密钥库」解锁再导"
                                     "（没有明文兜底，不解锁存不了）")
    raise NetworkError("state", "保险箱还没配置，订阅地址没有存：先在设置里建保险箱（加密强制，"
                                "不留明文），或改用「贴 YAML 文件」在本次会话里用")


def load_subscription_url() -> tuple[str, str]:
    """读已存订阅 URL（只认保险箱），回 (url, "vault")；没有回 ("", "")。"""
    sec = _sec()
    if sec.state() == "unlocked":
        try:
            url = sec.resolve("net_sub_url").strip()
            if url:
                return url, "vault"
        except sec.SecretsError:
            pass
    return "", ""


def store_subscription_content(text: str) -> str:
    """订阅内容只落 sops 密文（r3 验收收紧）：

    - 明文只走 sops 的 stdin 管道，不写进持久区任何文件（连临时文件都不落）；
    - 密文先写同目录暂存文件，sops 成功返回后 os.replace 原子替换正式缓存——
      失败/中途断掉旧版原样保留，暂存文件按有界清理收走；
    - 报错只带 rc 与异常类型，不回显 sops stderr（防敏感内容进日志/接口）。
    """
    NET_DIR.mkdir(parents=True, exist_ok=True)
    pub = _vault_pub()
    if not pub:
        raise NetworkError("state", "保险箱还没配置，订阅内容没有存（加密强制，不留明文）："
                                    "先建保险箱再导订阅")
    out = SUB_CACHE_SOPS
    bin_ = os.environ.get("SOPS_BIN", "sops")
    import tempfile  # noqa: PLC0415
    fd_out, staging = tempfile.mkstemp(prefix=".subcache-", suffix=".sops.tmp",
                                       dir=str(NET_DIR))
    os.close(fd_out)
    staging_p = Path(staging)
    try:
        try:
            os.chmod(staging_p, 0o600)
        except OSError:
            pass
        p = subprocess.run(
            [bin_, "-e", "--age", pub, "--input-type", "yaml",
             "--output-type", "yaml", "--output", str(staging_p)],
            input=text.encode("utf-8"), capture_output=True, timeout=30)
        if p.returncode != 0:
            raise NetworkError("state",
                               f"订阅加密落盘失败（sops rc={p.returncode}）；旧版订阅保留未动")
        if not staging_p.is_file() or staging_p.stat().st_size == 0:
            raise NetworkError("state", "订阅加密落盘失败（sops 没产出密文）；旧版订阅保留未动")
        os.replace(staging_p, out)          # 原子替换：成功密文才成为正式缓存
        staging = None                      # 已移走，finally 不再删
    finally:
        if staging is not None:
            _safe_unlink(staging_p)         # 有界清理；失败留痕 cleanup-stale.txt
    try:
        os.chmod(out, 0o600)
    except OSError:
        pass
    return "vault"


def load_subscription_text() -> tuple[str, str]:
    """读订阅内容（只认 sops 密文，先解），回 (文本, "vault")；没有回 ("", "")."""
    if SUB_CACHE_SOPS.is_file():
        sec = _sec()
        try:
            key = sec._refs_unlocked()
        except Exception as e:  # noqa: BLE001
            raise NetworkError("locked", f"保险箱未解锁，读不了加密订阅：{type(e).__name__}") from None
        vt = _sec_vault()
        try:
            return vt.open_secret(key, SUB_CACHE_SOPS), "vault"
        except Exception as e:  # noqa: BLE001
            raise NetworkError("state", f"订阅密文解不开：{type(e).__name__}") from None
    return "", ""


def _sec_vault():
    try:
        from . import vault as vt  # noqa: PLC0415
        return vt
    except ImportError:
        spec = importlib.util.spec_from_file_location(
            "studio_vault", str(Path(__file__).resolve().parent / "vault.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod


def import_subscription(raw: str = "", yaml_text: str = "") -> dict:
    """导入订阅（URL/深链二选一，或直接给 YAML 文本）→ 拉取/解析 → 加密存储.

    失败沿用旧版：任一步失败不动已存的 URL 与内容缓存。回给前端的状态字典
    （不含 URL、不含节点服务地址之外的任何真值；节点名/类型/数量可回）。
    """
    cfg = load_config()
    if yaml_text:
        text = yaml_text
        kind = "file"
        if len(text) > MAX_SUB_BYTES:
            raise NetworkError("bad_params", "YAML 内容超过体积上限")
    else:
        norm = normalize_sub_input(raw)
        url = norm["url"]
        kind = norm["kind"]
        text = fetch_subscription(url)
        store_subscription_url(url)
    parsed = parse_subscription(text)
    storage = store_subscription_content(text)
    cfg["sub"].update({
        "updated_at": _now_iso(), "node_count": len(parsed["nodes"]),
        "source_kind": kind, "storage": storage, "last_error": "",
        "update_interval_hours": cfg["sub"].get("update_interval_hours") or 0,
    })
    save_config(cfg)
    return {"ok": True, "node_count": len(parsed["nodes"]),
            "raw_count": parsed["raw_count"], "updated_at": cfg["sub"]["updated_at"],
            "source_kind": kind, "storage": storage,
            "names": [n["name"] for n in parsed["nodes"]][:200],
            "types": sorted({n["type"] for n in parsed["nodes"]})}


def refresh_subscription() -> dict:
    """按已存 URL 重新拉取；失败沿用旧版并记 last_error（不回 URL 真值）."""
    url, _src = load_subscription_url()
    if not url:
        raise NetworkError("not_found", "还没导入过订阅")
    try:
        return import_subscription(raw=url)
    except NetworkError as e:
        cfg = load_config()
        cfg["sub"]["last_error"] = f"{_now_iso()} {e.detail}"
        try:
            save_config(cfg)
        except NetworkError:
            pass
        raise


def subscription_status(cfg: dict | None = None) -> dict:
    cfg = cfg or load_config()
    return {
        "has_sub": bool(load_subscription_url()[0]),
        "updated_at": cfg["sub"].get("updated_at") or "",
        "node_count": cfg["sub"].get("node_count") or 0,
        "source_kind": cfg["sub"].get("source_kind") or "",
        "storage": cfg["sub"].get("storage") or "",
        "update_interval_hours": cfg["sub"].get("update_interval_hours") or 0,
        "last_error": cfg["sub"].get("last_error") or "",
    }


def start_scheduler() -> None:
    """定时更新线程（interval>0 才有效）；失败沿用旧版，错误记 last_error."""
    def _loop():
        while not _sched_stop.wait(SCHED_TICK_S):
            cfg = load_config()
            hours = int(cfg["sub"].get("update_interval_hours") or 0)
            if hours <= 0:
                continue
            upd = cfg["sub"].get("updated_at") or ""
            try:
                ts = time.mktime(time.strptime(upd[:16], "%Y-%m-%dT%H:%M")) if upd else 0
            except ValueError:
                ts = 0
            if ts and (time.time() - ts) < hours * 3600:
                continue
            try:
                refresh_subscription()
            except NetworkError:
                pass  # 失败沿用旧版，refresh_subscription 已记 last_error
            except Exception:  # noqa: BLE001 — 后台线程兜底
                pass
    threading.Thread(target=_loop, daemon=True, name="tao-net-sub").start()


def stop_scheduler() -> None:
    _sched_stop.set()


# ---------------------------------------------------------------- mihomo 子进程

def _write_runtime(rt: dict) -> None:
    """持久运行态只放 pid／端口／时间——控制器密钥与受控配置在 tmpfs，不进持久目录."""
    NET_DIR.mkdir(parents=True, exist_ok=True)
    RUNTIME_PATH.write_text(json.dumps(rt, ensure_ascii=False), encoding="utf-8")
    try:
        os.chmod(RUNTIME_PATH, 0o600)
    except OSError:
        pass


def _read_runtime() -> dict:
    try:
        rt = json.loads(RUNTIME_PATH.read_text(encoding="utf-8"))
        return rt if isinstance(rt, dict) else {}
    except (OSError, ValueError):
        return {}


def _clear_runtime() -> None:
    try:
        RUNTIME_PATH.unlink()
    except FileNotFoundError:
        pass


def _tmp_paths() -> tuple[Path, Path, Path]:
    """运行态只放真内存文件系统（r3 验收：普通临时目录是磁盘，不等于内存）.

    _TMP_ROOT（默认 /dev/shm/tao-net）不可用（无 tmpfs／写不进）→ 明确拒——
    起 mihomo 的路径会把 NetworkError 顶出去（清楚拒启，不落盘兜底）。
    回 (root, meta_path, config_path).
    """
    root = _TMP_ROOT
    try:
        root.mkdir(parents=True, exist_ok=True)
        os.chmod(root, 0o700)
        probe = root / ".w"
        probe.write_text("x", encoding="utf-8")
        probe.unlink()
    except OSError:
        raise NetworkError(
            "state",
            f"没有可用的内存目录（{_TMP_ROOT}，默认 /dev/shm）放受控配置："
            "拒绝启动 mihomo——受控配置含节点凭据，不落普通临时目录或持久区。"
            "确认容器挂了 tmpfs 再试") from None
    return root, root / "runtime-meta.json", root / "mihomo-config.yaml"


def _read_tmp_meta() -> dict:
    try:
        _root, meta, _cfgp = _tmp_paths()
    except NetworkError:
        return {}                       # 无内存目录＝无在途运行态可读
    try:
        d = json.loads(meta.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_tmp_meta(d: dict) -> None:
    _root, meta, _cfgp = _tmp_paths()
    meta.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    try:
        os.chmod(meta, 0o600)
    except OSError:
        pass


def _safe_unlink(p: Path) -> bool:
    """有界清理：删掉并核实；删不掉把具体路径留痕（cleanup-stale.txt）＋stderr，
    不静默残留也不炸主流程."""
    try:
        p.unlink()
        return True
    except FileNotFoundError:
        return True
    except OSError as e:
        print(f"[network] 清理失败（需人工看一眼）：{p}（{type(e).__name__}）",
              file=sys.stderr, flush=True)
        try:
            NET_DIR.mkdir(parents=True, exist_ok=True)
            with (NET_DIR / "cleanup-stale.txt").open("a", encoding="utf-8") as f:
                f.write(f"{_now_iso()} {p} {type(e).__name__}\n")
        except OSError:
            pass
        return False


def _cleanup_tmp(prev_meta: dict | None = None) -> None:
    """清上一轮 tmpfs 受控配置＋密钥元数据（stop 与 start 起前各跑一次）."""
    try:
        _root, meta, cfgp = _tmp_paths()
    except NetworkError:
        return                          # 无内存目录＝没东西可清
    _safe_unlink(cfgp)
    _safe_unlink(meta)
    if isinstance(prev_meta, dict):
        for k in ("config_path",):
            v = prev_meta.get(k)
            if v and v != str(cfgp):
                try:
                    _safe_unlink(Path(v))
                except Exception:  # noqa: BLE001
                    pass


def _pid_alive_mihomo(pid: int) -> bool:
    """pid 活着且 cmdline 确实是 mihomo（防 pid 复用误杀无关进程）."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        cmdline = (Path("/proc") / str(pid) / "cmdline").read_bytes().decode("utf-8", "replace")
    except OSError:
        return True  # 非 Linux 容器：存在即算
    return "mihomo" in cmdline or "clash" in cmdline


def find_kernel(cfg: dict | None = None) -> str:
    """内核发现只认可信来源（r2 验收收紧）：PATH（mihomo/clash-meta）＋固定白名单位置.

    不接受配置里填的任意可执行路径（防把任意二进制当内核拉起）；不下载内核。
    """
    for name in ("mihomo", "clash-meta"):
        p = shutil.which(name)
        if p:
            return p
    for cand in _KERNEL_TRUSTED_PATHS:
        if Path(cand).is_file() and os.access(cand, os.X_OK):
            return cand
    raise NetworkError(
        "kernel",
        "没找到 mihomo 内核：把内核放到 PATH（mihomo）或 /app/bin/mihomo；"
        "Tao 只用可信位置的内核，不收任意路径，也不会自动下载（内核分发许可另审）")


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


def _ctrl_request(port: int, secret: str, method: str, path: str,
                  body: dict | None = None, timeout: float = 2.0) -> tuple[int, str]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", method=method,
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers={"Authorization": "Bearer " + secret, "Content-Type": "application/json"})
    with urlopen(req, timeout=timeout) as resp:
        return resp.getcode() or 0, resp.read(65536).decode("utf-8", "replace")


def _stop_pid(pid: int) -> None:
    try:
        os.kill(pid, 15)
    except OSError:
        return
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if not _pid_alive_mihomo(pid):
            return
        time.sleep(0.2)
    try:
        os.kill(pid, 9)
    except OSError:
        pass


def stop() -> dict:
    """停 mihomo：先收本进程拉起的，再按运行态清上一进程留下的（幂等）；
    收尾清 tmpfs 受控配置与密钥元数据（有界清理，删不掉留痕）."""
    global _proc
    with _LOCK:
        prev_meta = _read_tmp_meta()
        if _proc is not None and _proc.poll() is None:
            try:
                _proc.terminate()
                _proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                try:
                    _proc.kill()
                except OSError:
                    pass
        _proc = None
        rt = _read_runtime()
        pid = int(rt.get("pid") or 0)
        if pid and _pid_alive_mihomo(pid):
            _stop_pid(pid)
        _clear_runtime()
        _cleanup_tmp(prev_meta)
    return {"ok": True}


def status() -> dict:
    """mihomo 运行态（不含控制器密钥真值）."""
    rt = _read_runtime()
    pid = int(rt.get("pid") or 0)
    running = bool(pid and _pid_alive_mihomo(pid))
    out = {"running": running, "pid": pid if running else 0,
           "mixed_port": rt.get("mixed_port") or 0,
           "kernel": "", "proxy_url": ""}
    try:
        out["kernel"] = find_kernel()
    except NetworkError as e:
        out["kernel"] = ""
        out["kernel_hint"] = e.detail
    if running:
        out["proxy_url"] = f"http://127.0.0.1:{rt.get('mixed_port')}"
    return out


def _apply_selection(ctrl_port: int, secret: str, group: str, node: str,
                     valid_names: list[str]) -> str:
    """应用固定节点选择并核实生效（r2：选择不许静默回退）.

    PUT 选择组 → GET 组当前值必须等于所选节点；不符（节点名失效、内核拒了）
    一律报错并列出可用节点名，绝不悄悄落到别的节点上。回生效节点名。
    """
    if not node:
        return ""
    _ctrl_request(ctrl_port, secret, "PUT",
                  "/proxies/" + urllib.parse.quote(group, safe=""),
                  {"name": node})
    _code, body = _ctrl_request(ctrl_port, secret, "GET",
                                "/proxies/" + urllib.parse.quote(group, safe=""))
    now = ""
    try:
        now = str(json.loads(body).get("now") or "")
    except ValueError:
        pass
    if now != node:
        raise NetworkError(
            "state",
            f"固定节点没生效（当前生效：{now or '未知'}）。可用节点：{('、'.join(valid_names[:30]))}"
            "；修正「固定节点」名字再启动")
    return now


def start(cfg: dict | None = None) -> dict:
    """起 mihomo：受控配置生成（tmpfs）→ 子进程 → 就绪轮询 → 应用并核实固定节点.

    前置：模式 mihomo、订阅已导入（有节点，密文可解）、内核在可信位置。
    起前清残留进程与上一轮 tmpfs 产物；失败路径一并清理。
    """
    global _proc
    cfg = cfg or load_config()
    if cfg["mode"] != "mihomo":
        raise NetworkError("bad_params", "模式不在「独立 mihomo」，不起内核")
    with _LOCK:
        rt = _read_runtime()
        old_pid = int(rt.get("pid") or 0)
        if old_pid and _pid_alive_mihomo(old_pid):
            _stop_pid(old_pid)
        _clear_runtime()
        _cleanup_tmp(_read_tmp_meta())
        text, _storage = load_subscription_text()
        if not text:
            raise NetworkError("not_found", "还没有订阅：先在设置里导入订阅或 YAML 文件")
        parsed = parse_subscription(text)
        bin_ = find_kernel(cfg)
        mixed_port, ctrl_port = _free_port(), _free_port()
        while mixed_port == ctrl_port:
            ctrl_port = _free_port()
        secret = os.urandom(16).hex()
        cfg_text = build_controlled_config(parsed["nodes"], mixed_port, ctrl_port, secret)
        _root, _meta_p, cfg_path = _tmp_paths()
        cfg_path.write_text(cfg_text, encoding="utf-8")
        try:
            os.chmod(cfg_path, 0o600)
        except OSError:
            pass
        _write_tmp_meta({"ctrl_secret": secret, "config_path": str(cfg_path),
                         "mixed_port": mixed_port, "ctrl_port": ctrl_port})
        NET_DIR.mkdir(parents=True, exist_ok=True)
        log_f = open(MIHOMO_LOG, "ab", buffering=0)  # noqa: SIM115 — 生命周期与子进程一致
        try:
            proc = subprocess.Popen(
                [bin_, "-f", str(cfg_path), "-d", str(NET_DIR)],
                stdout=log_f, stderr=subprocess.STDOUT,
                cwd=str(NET_DIR), start_new_session=True)
        except OSError as e:
            log_f.close()
            _cleanup_tmp({"config_path": str(cfg_path)})
            raise NetworkError("kernel", f"内核拉不起来：{type(e).__name__}：{e}") from None
        _proc = proc
        _write_runtime({"pid": proc.pid, "mixed_port": mixed_port,
                        "ctrl_port": ctrl_port, "started_at": _now_iso()})
        deadline = time.monotonic() + SELECT_TIMEOUT_S
        ready = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            try:
                code, _ = _ctrl_request(ctrl_port, secret, "GET", "/version", timeout=1.0)
                if code == 200:
                    ready = True
                    break
            except Exception:  # noqa: BLE001 — 未就绪继续等
                time.sleep(0.3)
        if not ready:
            stop()
            raise NetworkError("kernel",
                               "内核起了但控制器一直不通（端口冲突或内核版本不兼容）；"
                               "日志见 data/network/mihomo.log")
        node = (cfg["mihomo"].get("select_node") or "").strip()
        group = (cfg["mihomo"].get("select_group") or GROUP_NAME).strip() or GROUP_NAME
        try:
            _apply_selection(ctrl_port, secret, group, node,
                             [n["name"] for n in parsed["nodes"]])
        except NetworkError:
            stop()
            raise
        except Exception as e:  # noqa: BLE001 — 控制器抖动也按没生效处理，不起半成品
            stop()
            raise NetworkError("state", f"固定节点核实不了（{type(e).__name__}）：不启动半成品，"
                                        "重试或清空「固定节点」") from None
    return {"ok": True, "pid": proc.pid, "mixed_port": mixed_port,
            "proxy_url": f"http://127.0.0.1:{mixed_port}"}


# ---------------------------------------------------------------- 复用代理检测

def test_reuse_proxy(host: str, port: int) -> dict:
    """用户主动检测：经给定 HTTP 代理访问公网 https 探针，回 ok/耗时/一句话.
    只检测，不保存、不自动启用（启用要显式保存 mode=reuse）。"""
    reuse = {"host": host, "port": port, "confirmed": False}
    _validate_reuse(reuse)
    proxy = f"http://{reuse['host']}:{reuse['port']}"
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"https": proxy, "http": proxy}))
    req = urllib.request.Request("https://www.gstatic.com/generate_204")
    t0 = time.monotonic()
    try:
        with opener.open(req, timeout=DETECT_TIMEOUT_S) as resp:
            code = resp.getcode() or 0
    except urllib.error.HTTPError as e:
        return {"ok": False, "detail": f"代理通了但探针回 HTTP {e.code}（继续用前再确认）",
                "latency_ms": int((time.monotonic() - t0) * 1000)}
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
        why = getattr(e, "reason", "") or str(e)
        return {"ok": False, "detail": f"代理连不上或出不了网（{why}）", "latency_ms": None}
    ms = int((time.monotonic() - t0) * 1000)
    ok = code in (200, 204)
    return {"ok": ok,
            "detail": ("代理可用" if ok else f"探针回 HTTP {code}，先别启用") + f"，耗时 {ms} ms",
            "latency_ms": ms}


# ---------------------------------------------------------------- 汇总状态（API 用）

def overview() -> dict:
    """给 GET /api/network：配置（无敏感真值）＋订阅状态＋mihomo 状态＋当前路由摘要."""
    cfg = load_config()
    out = {
        "mode": cfg["mode"],
        "reuse": {"host": cfg["reuse"].get("host") or "", "port": cfg["reuse"].get("port") or 0,
                  "confirmed": bool(cfg["reuse"].get("confirmed")),
                  "common_ports": list(COMMON_PROXY_PORTS)},
        "mihomo": {"bin": cfg["mihomo"].get("bin") or "",
                   "select_group": cfg["mihomo"].get("select_group") or GROUP_NAME,
                   "select_node": cfg["mihomo"].get("select_node") or ""},
        "routing": dict(cfg["routing"]),
        "overrides": dict(cfg["overrides"]),
        "sub": subscription_status(cfg),
        "mihomo_status": status(),
        "common_ports_hint": "容器里访问宿主代理：Linux 用宿主内网 IP，Docker Desktop 用 host.docker.internal",
    }
    try:
        out["proxy_url"] = proxy_url(cfg) if cfg["mode"] != "direct" else ""
    except Exception:  # noqa: BLE001
        out["proxy_url"] = ""
    return out


# ---------------------------------------------------------------- CLI（tao_seat.sh 用）

def _cli(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[1] == "route":
        model, base = "", ""
        i = 2
        while i < len(argv):
            if argv[i] == "--model" and i + 1 < len(argv):
                model = argv[i + 1]
                i += 2
            elif argv[i] == "--base-url" and i + 1 < len(argv):
                base = argv[i + 1]
                i += 2
            else:
                i += 1
        if not base:
            sec = _sec()
            try:
                base = sec.resolve("llm_base_url").strip()
            except Exception:  # noqa: BLE001 — 没登记＝direct
                base = ""
        try:
            r = route_for(base, model)
        except Exception as e:  # noqa: BLE001 — 策略出错按 fail-closed：不导直连，让引擎阻止请求
            print(f"route policy error: {type(e).__name__}: {e}", file=sys.stderr)
            return 4
        if r["via"] == "proxy":
            if r["proxy_url"]:
                print(r["proxy_url"])
                return 0
            print("proxy required but unavailable (fail-closed, no direct fallback)", file=sys.stderr)
            return 3
        print("direct")
        return 0
    if len(argv) >= 2 and argv[1] == "stop":
        stop()
        return 0
    print("usage: network_proxy.py route --model M --base-url B | stop", file=sys.stderr)
    return 2


if __name__ == "__main__":
    import sys as _sys
    raise SystemExit(_cli(_sys.argv))
