"""tao v0.21 · 首页「启动器」后端（README 三十四.5 第 1～5、7 条）.

- 四条代码表条目（真值只在 vault.sops）：llm_base_url／llm_api_key／llm_model／
  llm_auto_compact_window；llm_model = "auto"＝按角色分工沿用各席默认模型，
  否则单一模型全席共用。llm_auto_compact_window＝按接口地址匹配预设带出的
  CLAUDE_CODE_AUTO_COMPACT_WINDOW 建议值（第 50 班，README 四十.33.1）。
- 探测（亮灯）：urllib 向 <base_url>/v1/messages 发最小请求（max_tokens=8，
  同时带 Authorization: Bearer 与 x-api-key 两种鉴权头）；auto 模式两个预设模型
  各探一次、全通才亮灯；单一模型只探那一个。失败给人话，密钥串一律脱敏为 ***。
  请求体模型名经 _wire_model() 剥掉尾部 [1m] 再发——[1m] 是 harness 侧的 1M 上下文
  标注，harness 发请求前自己剥（服务端从不收带后缀的 ID）；登记与席位仍用带 [1m] 的原名。
- 状态机：unconfigured → locked → checking → ready／error。状态只放内存，
  不落盘、不缓存密钥；容器重启后内存为空，保险箱上锁时状态落 locked（解锁复验）。
- on_vault_state_change()：解锁／首次设置成功后由 main.py 调——后台线程探测，
  由未就绪变就绪时回调 on_lit()（main.py 提供，重启空闲席位）；上锁／重置作废内存结果。
- effective_model()：seat_cmd() 拼命令时取有效模型（只读内存，无 I/O）。
- current_creds()：遥测用——先容器环境，再启动器（未就绪回两个空串）。

依赖一律走模块属性，便于打桩：sec＝backend.secrets 模块、urlopen＝urllib.request.urlopen。
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.request import ProxyHandler, build_opener
from urllib.request import urlopen

# vault 导入双模式：包内（backend.llm_launcher）走相对导入；测试经 importlib
# 单文件加载本模块时无父包，回退同目录直载（与 backend/secrets.py 同姿势）。
try:
    from . import secrets as sec
except ImportError:  # noqa: BLE001 — 单文件加载（无父包）时走这里
    import importlib.util as _ilu

    _sec_spec = _ilu.spec_from_file_location(
        "studio_secrets", str(Path(__file__).resolve().parent / "secrets.py"))
    sec = _ilu.module_from_spec(_sec_spec)
    _sec_spec.loader.exec_module(sec)

# ---------------------------------------------------------------- 常量

REF_BASE = "llm_base_url"
REF_KEY = "llm_api_key"
REF_MODEL = "llm_model"
REF_ACW = "llm_auto_compact_window"
MODEL_AUTO = "auto"
# 智谱 GLM Coding Plan 的 Anthropic 兼容地址（公开地址；开发容器现用值）
PRESET_BASE_URL = "https://open.bigmodel.cn/api/anthropic"
PRESET_MODELS = ("glm-5.4[1m]", "glm-5.3-flash[1m]")
# 第 50 班（README 四十.33.1）：预设扩到五家可直连＋两家「下一版开放」灰卡。
# presets[0] 恒为智谱且 models＝PRESET_MODELS（旧单 test_v0210 钉死，兼容保留）。
# 字段口径出处＝R1 事实表（/root/.local/share/ucc/work/a08ebecb/r1/ai-presets-research.md，
# 2026-12-09 官方文档核对）；auto_compact_window＝各家官方 Claude Code 配置的建议值，
# Anthropic 官方未给建议值写空；灰卡 disabled＝前端不可选、只出「下一版开放」原因。
PRESETS = (
    {"id": "glm", "label": "智谱 GLM（Coding Plan）",
     "desc": "国产直连、按量或编程套餐都行，中文文档全，新手最省事",
     "base_url": PRESET_BASE_URL, "models": PRESET_MODELS,
     "key_url": "https://bigmodel.cn/usercenter/proj-mgmt/apikeys",
     "cn_direct": True, "pricing": "按量 8/28 元每百万 Token；套餐 49 元/月起（2026-12）",
     "auto_compact_window": "512000", "disabled": False, "disabled_reason": ""},
    {"id": "kimi", "label": "Kimi（月之暗面）",
     "desc": "国产直连、按量计费无订阅；K3 系上下文 1M",
     "base_url": "https://api.moonshot.cn/anthropic", "models": ("kimi-k3[1m]",),
     "key_url": "https://platform.kimi.com/console/api-keys",
     "cn_direct": True, "pricing": "按量计费、无订阅制（2026-12）",
     "auto_compact_window": "1000000", "disabled": False, "disabled_reason": ""},
    {"id": "deepseek", "label": "DeepSeek（深度求索）",
     "desc": "国产直连、按量美元计费；兼容层忽略项较多",
     "base_url": "https://api.deepseek.com/anthropic",
     "models": ("deepseek-flash[1m]", "deepseek-v4-pro"),
     "key_url": "https://platform.deepseek.com/api_keys",
     "cn_direct": True, "pricing": "按量、美元，非高峰减半（2026-12）",
     "auto_compact_window": "786432", "disabled": False, "disabled_reason": ""},
    {"id": "minimax", "label": "MiniMax（中国站）",
     "desc": "国产直连、按量或 M Plan 订阅；思考深度可调",
     "base_url": "https://api.minimax.cn/anthropic",
     "models": ("MiniMax-M4[1m]", "MiniMax-M3.1-Flash"),
     "key_url": "https://platform.minimax.cn/console/plan",
     "cn_direct": True, "pricing": "按量、美元；M Plan 订阅另算（2026-12）",
     "auto_compact_window": "524288", "disabled": False, "disabled_reason": ""},
    {"id": "anthropic", "label": "Anthropic（Claude 官方）",
     "desc": "协议本体、兼容性最好；需要海外网络",
     "base_url": "https://api.anthropic.com", "models": ("claude-sonnet-4-5",),
     "key_url": "https://console.anthropic.com/settings/keys",
     "cn_direct": False, "pricing": "按量、美元（2026-12）",
     "auto_compact_window": "", "disabled": False, "disabled_reason": ""},
    {"id": "openai", "label": "OpenAI（ChatGPT）",
     "desc": "大陆不在官方支持名单，要海外网络",
     "base_url": "https://api.openai.com/v1", "models": ("gpt-6.2-astra",),
     "key_url": "https://platform.openai.com/api-keys",
     "cn_direct": False, "pricing": "按量、美元；API credits 仅 Pro 订阅含（2026-12）",
     "auto_compact_window": "", "disabled": True,
     "disabled_reason": "官方只有 OpenAI 协议，直连要内置协议转换器，下一版开放"},
    {"id": "gemini", "label": "Google Gemini",
     "desc": "大陆不在可用地区；有免费档但内容用于改进产品",
     "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
     "models": ("gemini-4-hydrogen",),
     "key_url": "https://aistudio.google.com/apikey",
     "cn_direct": False, "pricing": "按量、美元；部分档免费（2026-12）",
     "auto_compact_window": "", "disabled": True,
     "disabled_reason": "官方只有 OpenAI 兼容层，直连要内置协议转换器，下一版开放"},
)
PROBE_TIMEOUT_S = 20
KEY_MAX_LEN = 4096
MODEL_MAX_LEN = 80
REG_TTL_S = 15.0          # 登记态读取缓存（不含密钥真值；save／保险箱状态变化时失效）

_lock = threading.Lock()
_probe_result: dict | None = None   # 最近一次真探测：ok/reason/http_status/base_url/model/checked_at
_probing = False                    # 后台探测进行中
_on_lit = None                      # 亮灯回调（main.py 注入，重启空闲席位）
_reg_cache: tuple[float, tuple] | None = None  # (时刻, ("ok",base,model)｜("none"/"locked"/"err",原因,""))
_route_hook = None                  # 路由策略钩子（main.py 注入 network_proxy.route_for；探测与模型调用共用）


def set_route_hook(fn) -> None:
    """注入路由策略函数 (base_url, model) -> {"via","proxy_url","reason"}；探测经它走代理."""
    global _route_hook
    _route_hook = fn


def _route(base: str, model: str) -> dict:
    """问路由策略（r2 验收收紧：钩子故障或返回不认识一律按「要代理没代理」处理，
    探测明报错不直连；没注入钩子才按直连——即未启用网络功能时的旧行为）."""
    if _route_hook is None:
        return {"via": "direct", "proxy_url": "", "reason": ""}
    try:
        r = _route_hook(base, model)
        if isinstance(r, dict) and r.get("via") in ("direct", "proxy"):
            return r
    except Exception:  # noqa: BLE001 — 策略读不了按 fail-closed，不偷偷直连
        pass
    return {"via": "proxy", "proxy_url": "", "reason": "路由策略出错（fail-closed）"}


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _redact(key: str, text: str) -> str:
    """对外文本脱敏：密钥串一律换 ***。"""
    if key and key in text:
        return text.replace(key, "***")
    return text


# ---------------------------------------------------------------- 登记态读取

def _reg_state() -> tuple[str, str, str]:
    """读「启动器登记了吗」（带 REG_TTL_S 内存缓存；缓存不含密钥真值）.

    回 ("ok", base_url, model)＝已登记到手（model 可为 auto）；
        ("none", 原因, "")＝确定未登记（条目不存在／保险箱没配置）；
        ("locked", 原因, "")＝保险箱上锁，登记态未知（重启后落 locked 等解锁复验）；
        ("err", 原因, "")＝保险箱读取失败。
    """
    global _reg_cache
    now = time.monotonic()
    with _lock:
        if _reg_cache and now - _reg_cache[0] < REG_TTL_S:
            return _reg_cache[1]
    out = _reg_state_uncached()
    with _lock:
        _reg_cache = (now, out)
    return out


def _reg_state_uncached() -> tuple[str, str, str]:
    try:
        sec.resolve(REF_KEY)                    # 只验在不在，真值即取即弃不缓存
        base = sec.resolve(REF_BASE).strip()
        model = sec.resolve(REF_MODEL).strip()
        return ("ok", base, model or MODEL_AUTO)
    except sec.SecretsError as e:
        if e.status in ("not_found", "unconfigured"):
            return ("none", "未登记模型凭据", "")
        if e.status == "locked":
            return ("locked", "保险箱已上锁，解锁后自动复验", "")
        return ("err", _redact("", e.detail), "")


def _invalidate_reg_cache() -> None:
    global _reg_cache
    with _lock:
        _reg_cache = None


# ---------------------------------------------------------------- 状态机

def status() -> dict:
    """启动器状态（不含密钥真值，也不含密钥长度以外的任何密钥信息）."""
    kind, base, model = _reg_state()
    env_token = os.environ.get("ANTHROPIC_AUTH_TOKEN") or ""
    if env_token and kind != "ok":
        # ① 容器环境凭据（服务器开发模式原样就绪；启动器没登记才轮到它）
        return _mk("ready", source="env",
                   base_url=(os.environ.get("ANTHROPIC_BASE_URL") or "").rstrip("/"),
                   model=os.environ.get("ANTHROPIC_MODEL") or MODEL_AUTO,
                   detail="容器环境凭据（服务器开发模式）")
    if kind == "none":
        return _mk("unconfigured", detail="未登记模型凭据：贴 API 密钥并保存后自动探测亮灯")
    if kind == "locked":
        return _mk("locked", detail="保险箱已上锁：解锁后自动复验亮灯")
    if kind == "err":
        return _mk("error", detail="保险箱读取失败：" + base)
    with _lock:
        probing, result = _probing, _probe_result
    if probing:
        return _mk("checking", base_url=base, model=model, detail="正在探测模型接口…")
    if result:
        ok = bool(result.get("ok"))
        return _mk("ready" if ok else "error", source="launcher",
                   base_url=result.get("base_url") or "", model=result.get("model") or "",
                   detail="接口实测可用" if ok else (result.get("reason") or "探测失败"),
                   checked_at=result.get("checked_at") or "")
    return _mk("checking", base_url=base, model=model, detail="正在探测模型接口…")


def _mk(state: str, source: str = "", base_url: str = "", model: str = "",
        detail: str = "", checked_at: str = "") -> dict:
    return {"state": state, "ready": state == "ready", "source": source,
            "base_url": base_url, "model": model, "detail": detail,
            "checked_at": checked_at}


# ---------------------------------------------------------------- 探测（亮灯）

def probe() -> dict:
    """经 sec.resolve 取三样 → 发最小请求；回 {"ok","reason","http_status","models_ok"}.

    resolve 失败（未登记／上锁／读不了）不落内存结果（状态由 status() 按 sec.state()
    判定）；真探测的最近一次结果落内存（容器重启即失）。
    """
    try:
        base = sec.resolve(REF_BASE).strip().rstrip("/")
        key = sec.resolve(REF_KEY)
        model = sec.resolve(REF_MODEL).strip() or MODEL_AUTO
    except sec.SecretsError as e:
        reason = {"not_found": "密钥未登记", "unconfigured": "保险箱未配置",
                  "locked": "保险箱未解锁", "rate_limited": "口令失败次数过多"}.get(
                      e.status, "保险箱读取失败")
        return {"ok": False, "reason": reason, "http_status": None, "models_ok": []}
    models = list(PRESET_MODELS) if model == MODEL_AUTO else [model]
    models_ok: list[dict] = []
    reason, http_status, proxied = "", None, False
    for m in models:
        rt = _route(base, m)
        if rt["via"] != "proxy":
            purl = ""
        elif rt["proxy_url"]:
            purl = rt["proxy_url"]
            proxied = True
        else:
            # 策略要代理而代理不可用：明确报错，绝不偷偷改直连（scope 第 3 条）
            reason = "策略要走代理，但代理不可用（未运行或没地址）；不自动改直连"
            models_ok.append({"model": m, "ok": False, "reason": reason})
            http_status = None
            break
        ok, why, code = _probe_one(base, key, m, purl)
        models_ok.append({"model": m, "ok": ok, "reason": why})
        if not ok:
            reason, http_status = why, code       # 报第一个不过的
            break
        http_status = code
    ok = not reason
    with _lock:   # resolve 已过、真发过请求：最近一次结果落内存（容器重启即失）
        global _probe_result
        _probe_result = {"ok": ok, "reason": reason, "http_status": http_status,
                         "base_url": base, "model": model, "checked_at": _now_iso(),
                         "proxied": proxied}
    return {"ok": ok, "reason": reason, "http_status": http_status, "models_ok": models_ok,
            "proxied": proxied}


_WIRE_1M_TAIL = re.compile(r"\[1m\]\s*$")   # 只认尾部字面 [1m]，大小写敏感


def _wire_model(model: str) -> str:
    """探测请求体的模型名：剥掉尾部字面 [1m] 再发（队长裁定 2026-12-06，第 30 班）.

    [1m] 是 harness（Claude Code）侧的 1M 上下文标注，harness 发请求前自己剥掉，
    服务端从不收到带后缀的 ID（在册 notes/2026-10-24-ucc-model-profiles-deepseek-minimax.md
    「[1m] 后缀必须保留」）；只有直连裸调 API 才须剥——本模块的探测就是这一处。
    剥完为空就原样返回；-1m、[2m]、[1M]、不在尾部的 [1m] 一律不碰。
    席位与预设的名字必须保留 [1m]（无 [1m] 时 harness 对第三方裸 ID 按 200k 算窗），
    所以 effective_model()/PRESET_MODELS 不走本函数。
    """
    stripped = _WIRE_1M_TAIL.sub("", model or "").strip()
    return stripped or (model or "")


def _probe_one(base: str, key: str, model: str, proxy_url: str = "") -> tuple[bool, str, int | None]:
    """对单一模型发一次最小请求；回 (通, 原因, HTTP 状态码). 对外文本不含密钥。

    proxy_url 非空时经该 HTTP 代理发（策略共用；代理故障＝连接错误，不改直连）。
    """
    body = json.dumps({"model": _wire_model(model), "max_tokens": 8,
                       "messages": [{"role": "user", "content": "回复：好"}]}).encode("utf-8")
    req = urllib.request.Request(
        base + "/v1/messages", data=body, method="POST",
        headers={"Content-Type": "application/json",
                 "anthropic-version": "2023-06-01",
                 "Authorization": "Bearer " + key,   # 两种鉴权头都带，官方与网关通吃
                 "x-api-key": key})
    try:
        if proxy_url:
            opener = build_opener(ProxyHandler({"http": proxy_url, "https": proxy_url}))
            resp_ctx = opener.open(req, timeout=PROBE_TIMEOUT_S)
        else:
            resp_ctx = urlopen(req, timeout=PROBE_TIMEOUT_S)
        with resp_ctx as resp:
            code = resp.getcode() or 0
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            err_text = e.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            err_text = ""
        return False, _classify_err(e.code, err_text, key), e.code
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
        why = getattr(e, "reason", "") or str(e)
        if proxy_url:
            return False, _redact(key, f"代理连不上或经代理出不了网（代理 {proxy_url}，{why}）；"
                                       "已按策略走代理，不自动改直连"), None
        return False, _redact(key, f"连不上接口地址（{why}）"), None
    try:
        data = json.loads(raw)
    except ValueError:
        return False, _redact(key, "接口返回非 JSON（HTTP 200）"), code
    if not data.get("content"):
        return False, _redact(key, "接口返回 200 但没有内容"), code
    return True, "", code


def _classify_err(code: int, err_text: str, key: str) -> str:
    if code in (401, 403):
        return "密钥不对"
    if code == 404:
        return "接口地址不对"
    if code == 400 and "model" in err_text.lower():
        return "模型名不对"
    return _redact(key, f"接口返回 {code}" + (f"：{err_text[:120]}" if err_text else ""))


# ---------------------------------------------------------------- 保存

def _acw_for_base(base_url: str) -> str:
    """按接口地址匹配可直连预设，回它的 auto_compact_window；未匹配／自定义回 ""."""
    b = (base_url or "").strip().rstrip("/")
    for p in PRESETS:
        if p.get("disabled"):
            continue
        if (p.get("base_url") or "").rstrip("/") == b:
            return str(p.get("auto_compact_window") or "")
    return ""


def _save_acw(base_url: str) -> None:
    """把匹配到的自动压缩窗口写入保险箱（REF_ACW）.

    有值才写（保险箱值校验不收空串）；未匹配或匹配到空值＝清掉旧条目（先
    resolve 确认在册再删，免得对没登记过的保险箱做多余动作）。resolve／删除
    失败一律静默——主流程三条凭据不受它影响。
    """
    acw = _acw_for_base(base_url)
    if acw:
        sec.ref_set(REF_ACW, acw, note="首页启动器")
        return
    try:
        sec.resolve(REF_ACW)
        sec.ref_delete(REF_ACW)
    except Exception:  # noqa: BLE001 — 没登记过／保险箱读不了＝本来就没有，忽略
        pass


def save(api_key: str, base_url: str, model: str) -> dict:
    """校验 → 写三条凭据代码表＋按址带出自动压缩窗口（备注「首页启动器」）→ 立即探测 → 回 status()。

    参数不合法抛 ValueError（一句中文）；真值只进保险箱，不落任何其他地方。
    llm_auto_compact_window：接口地址匹配上可直连预设就写它的建议值；未匹配或
    自定义＝清掉旧条目（vault 不收空值，删条目等效写空，第 50 班四十.33.1）。
    """
    api_key = (api_key or "").strip()
    base_url = (base_url or "").strip()
    model = (model or "").strip()
    if not api_key:
        raise ValueError("API 密钥不能为空")
    if any(ch.isspace() for ch in api_key):
        raise ValueError("API 密钥不能含空白字符")
    if len(api_key) > KEY_MAX_LEN:
        raise ValueError(f"API 密钥过长（上限 {KEY_MAX_LEN} 字符）")
    if not (base_url.startswith("http://") or base_url.startswith("https://")):
        raise ValueError("接口地址要以 http:// 或 https:// 开头")
    if any(ch.isspace() for ch in base_url):
        raise ValueError("接口地址不能含空白字符")
    if model != MODEL_AUTO:
        if not model:
            raise ValueError("模型名不能为空（选「按角色分工」或填一个模型名）")
        if len(model) > MODEL_MAX_LEN:
            raise ValueError(f"模型名过长（上限 {MODEL_MAX_LEN} 字符）")
    sec.ref_set(REF_BASE, base_url, note="首页启动器")
    sec.ref_set(REF_KEY, api_key, note="首页启动器")
    sec.ref_set(REF_MODEL, model, note="首页启动器")
    _save_acw(base_url)
    _invalidate_reg_cache()
    probe()
    return status()


# ---------------------------------------------------------------- 模型与凭据取用

def effective_model(seat_model: str) -> str:
    """单一模型模式且启动器就绪 → 启动器的模型；其余（auto／未就绪／环境来源）原样回。

    只读内存（最近一次探测结果），不做任何 I/O。
    """
    with _lock:
        result = _probe_result
    if result and result.get("ok"):
        m = result.get("model") or ""
        if m and m != MODEL_AUTO:
            return m
    return seat_model


def current_creds() -> tuple[str, str]:
    """给遥测用：先取容器环境，没有再取启动器（未就绪回两个空串）。"""
    base = (os.environ.get("ANTHROPIC_BASE_URL") or "").rstrip("/")
    token = os.environ.get("ANTHROPIC_AUTH_TOKEN") or ""
    if base and token:
        return base, token
    with _lock:
        result = _probe_result
    if result and result.get("ok"):
        try:
            return sec.resolve(REF_BASE).strip().rstrip("/"), sec.resolve(REF_KEY)
        except sec.SecretsError:
            return "", ""
    return "", ""


# ---------------------------------------------------------------- 保险箱状态变化复验

def set_on_lit(cb) -> None:
    """注入亮灯回调（main.py 提供，负责重启空闲席位）。"""
    global _on_lit
    _on_lit = cb


def on_vault_state_change() -> None:
    """解锁／首次设置成功、上锁、重置后由 main.py 调（内部按 sec.state() 分流）.

    解锁 → 后台线程探测（不阻塞接口回包），由未就绪变就绪且回调在时调 on_lit()；
    上锁 → 状态回 locked；重置 → 回 unconfigured（内存结果作废即随 sec.state()）。
    """
    _invalidate_reg_cache()
    if sec.state() != "unlocked":
        with _lock:
            global _probe_result
            _probe_result = None
        return
    threading.Thread(target=_probe_thread, daemon=True).start()


def ensure_probe() -> None:
    """已登记、没结果、没在探 → 起一次后台探测（GET /api/llm 兜底，避免 checking 卡住）。"""
    kind, _base, _model = _reg_state()
    if kind != "ok":
        return
    with _lock:
        if _probing or _probe_result is not None:
            return
    threading.Thread(target=_probe_thread, daemon=True).start()


def _probe_thread() -> None:
    global _probing
    with _lock:
        was_ready = bool(_probe_result and _probe_result.get("ok"))
        _probing = True
    try:
        r = probe()
    except Exception as e:  # noqa: BLE001 — 后台线程兜底，不让探测异常冒出去
        r = {"ok": False, "reason": f"探测异常：{e}", "http_status": None, "models_ok": []}
    finally:
        with _lock:
            _probing = False
    if r.get("ok") and not was_ready and _on_lit is not None:
        try:
            _on_lit()
        except Exception as e:  # noqa: BLE001
            print(f"[llm-launcher] on_lit 回调失败: {e}", file=sys.stderr, flush=True)
