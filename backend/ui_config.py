#!/usr/bin/env python3
"""v0.25.0 界面配置（README 四十.5）：简洁／专业模式、主题、显示哪几位伙伴、打开了哪些功能。

存一份 JSON（APP_DIR/data/ui-config.json，随数据卷走）。这里只管读写与校验，不碰 FastAPI。
口径：AI 密钥、接口地址、模型、保险箱口令一律不进这份文件——密钥与口令另有存放处；
接口地址刻意不写，免得导入别人的配置后把本机的密钥发到别的地址去。
第 42 班（README 四十.4.4、4.6）：伙伴清单至少留一位（页面与向导都拦，这里兜底）；
伙伴项的 name＝用户改过的称呼（全是空格当没改过，称呼跟着主题走）、face＝皮肤包里第几个头像、avatar＝上传图缩到长边 256 后的 data:image/。
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

KIND = "tao-ui-config"
KIND_LEGACY = "ntd-herdr-studio-ui-config"   # 读兼容，RENAME-2b 起：旧标记的存档能读；写入只写 KIND 新值
SCHEMA = 1
MAX_BYTES = 4 * 1024 * 1024
MODES = ("simple", "pro")
# 功能开关：id → （中文名，分组）；默认全关。
# 第 47 班甲后半（README 四十.20 B1）：「发送前清屏」「快捷指令按钮」两个开关撤掉——
# 输入区两个模式同一套、五样控件都出，不再按开关藏；老配置里存了的，读出来自动丢掉。
FEATURES = {
    "terminal": ("看终端", "对话"), "model": ("选模型和思考深度", "对话"), "ctx": ("看上下文用量", "对话"),
    "mount": ("打开工作文件夹", "文件与电脑"), "screen": ("看屏幕", "文件与电脑"),
    "squad": ("全队同屏", "团队与进阶"), "wo": ("工单板", "团队与进阶"), "skills": ("技能", "团队与进阶"),
    "git": ("版本管理", "团队与进阶"), "feishu": ("飞书通道", "团队与进阶"), "vault": ("密码锁", "团队与进阶"),
}
# 简洁模式默认显示：队长席与常驻席；帮手席不显示（README 四十.8 第 ④ 件）。键＝席位 label（与皮肤包 roles 同一套）
DEFAULT_PARTNER_ROLES = ("cap1", "solo1", "wiki", "vnc", "mechanics")
# 读兼容：旧角色键读出来认成新键（README 四十四.3）。旧名清点与哨兵 tests/test_seat_names.py 把这一行列为允许项
LEGACY_ROLE_KEYS = {"Audrey": "cap1", "haro": "solo1", "Wiki": "wiki"}
WORKBENCH = {"simple": "tao-chat", "pro": "tao-code"}
DEFAULT_THEME = WORKBENCH["simple"]
RETIRED_THEMES = ('electric-mascot', 'ntd-default', 'sanguo', 'shanhaijing', 'tao-clean', 'tao-fengshen', 'tao-moe')

MAX_PARTNERS = 60
MAX_AVATAR_CHARS = 400000           # 长边 256 像素的图片转成 data:image/ 后远小于此


class ConfigError(ValueError):
    """配置不对；str(e) 是给人看的原因。"""


def path() -> Path:
    return Path(os.environ.get("APP_DIR", "/app")) / "data" / "ui-config.json"


def pack_ok(theme: str) -> bool:
    """主题留空表示「用默认」；写了就得是字符串。"""
    return theme is None or theme == "" or isinstance(theme, str)


def default_config(pack_ids):
    """还没配置时的样子：简洁模式、默认主题、默认显示五位伙伴、功能全关。"""
    ids = [p for p in (pack_ids or []) if isinstance(p, str)]
    theme = DEFAULT_THEME if DEFAULT_THEME in ids else (ids[0] if ids else "")
    return {"kind": KIND, "schema": SCHEMA, "mode": "simple", "theme": theme,
            "partners": [{"role": r} for r in DEFAULT_PARTNER_ROLES], "features": []}


def _partner(p):
    if not isinstance(p, dict) or not isinstance(p.get("role"), str) or not p.get("role").strip() or len(p["role"]) > 64:
        return None
    out = {"role": p["role"].strip()}
    name = p.get("name")
    if isinstance(name, str):
        name = name.strip()   # v0.25.0 第 42 班：全是空格的名字当没改过（伙伴页把名字清空＝用回主题里的称呼）
    if name not in (None, ""):
        if not isinstance(name, str) or len(name) > 40:
            return None
        out["name"] = name
    face = p.get("face")
    if face not in (None, ""):
        if not isinstance(face, int) or isinstance(face, bool) or not 0 <= face <= 15:
            return None
        out["face"] = face
    avatar = p.get("avatar")
    if avatar not in (None, ""):
        if not isinstance(avatar, str) or not avatar.startswith("data:image/") or len(avatar) > MAX_AVATAR_CHARS:
            return None
        out["avatar"] = avatar
    return out


def role_is_helper(role) -> bool:
    """配置里的角色键是不是帮手：去首尾空格、转小写后以 footman 开头（照前端 roleKeyOf 的
    前缀判法；第 47 班甲后半 README 四十.20 A0）。"""
    return str(role or "").strip().lower().startswith("footman")


def validate(data, pack_ids):
    """校验一份配置（导入或页面保存的都走这里）；pack_ids＝本机皮肤包 id（字符串）列表，None 表示不核主题。不对就抛 ConfigError 并说明原因；对就回规范化后的配置。"""
    if not isinstance(data, dict) or data.get("kind") not in (KIND, KIND_LEGACY):
        raise ConfigError("这不是这个工作台的配置文件（缺少 %s 标记）" % KIND)
    if data.get("schema") != SCHEMA:
        raise ConfigError("这个配置文件的版本（%s）这份工作台还不认识" % data.get("schema"))
    mode = data.get("mode", "simple")
    if mode not in MODES:
        raise ConfigError("界面只能选「对话台」或「编程台」")
    theme = data.get("theme")
    ids = [p for p in (pack_ids or []) if isinstance(p, str)]
    if mode == "pro" and theme == "tao-multi":
        theme = WORKBENCH[mode]
    if (not ids or WORKBENCH[mode] in ids) and (theme in RETIRED_THEMES or theme in tuple(WORKBENCH.values()) or theme in (None, "")):
        theme = WORKBENCH[mode]
    if not pack_ok(theme) or (theme and ids and theme not in ids):
        raise ConfigError("文件里的主题「%s」这里没有" % theme)
    raw = data.get("partners", [])
    if not isinstance(raw, list) or len(raw) > MAX_PARTNERS:
        raise ConfigError("文件里的伙伴清单读不懂")
    partners, seen = [], set()
    for p in raw:
        q = _partner(p)
        if q is None:
            raise ConfigError("文件里的伙伴清单读不懂")
        q["role"] = LEGACY_ROLE_KEYS.get(q["role"], q["role"])
        if role_is_helper(q["role"]):
            # 第 47 班甲后半（README 四十.20 A7）：帮手角色键的条目直接丢——简洁模式不列帮手席，
            # 旧配置把帮手勾成伙伴的，读出来就滤掉；结构坏的还是照样报错。
            continue
        if q["role"] not in seen:
            seen.add(q["role"])
            partners.append(q)
    if not partners:
        # v0.25.0 第 42 班：至少留一位伙伴——页面上的开关与向导都拦，这里兜底（空清单存进去首页就一位伙伴都没有了）。
        # 第 47 班起这里只管保存与导入（save／PUT 照旧报）；读档丢完空了走 load() 的回默认（不算坏档）。
        raise ConfigError("至少留一位伙伴")
    feats = data.get("features", [])
    if not isinstance(feats, list) or any(not isinstance(f, str) for f in feats):
        raise ConfigError("文件里的功能清单读不懂")
    # 功能项只收本机认识的，其余丢掉；不报错
    return {"kind": KIND, "schema": SCHEMA, "mode": mode, "theme": theme or "",
            "partners": partners, "features": [f for f in feats if f in FEATURES and f]}


def load(pack_ids):
    """读配置。文件不存在 → 默认值并标 initialized=False；文件损坏 → 同样回默认值、带 load_error，坏文件原样留着；
    伙伴清单丢完帮手条目后空了 → 不算坏档：回默认五位伙伴、initialized 仍是 True（不进向导；第 47 班甲后半 README
    四十.20 A7）——文件里本来就没写伙伴的旧档照旧算坏档走（进向导，test_v0250_ui_onboard 钉着的口径）。"""
    p = path()
    if not p.exists():
        return dict(default_config(pack_ids), initialized=False)
    data = None
    try:
        # 存档不按本机现有皮肤包核主题：别的电脑存的配置拿到这里也要能读，主题包不在由页面回落到默认
        data = json.loads(p.read_text(encoding="utf-8"))
        return dict(validate(data, None), initialized=True)
    except ConfigError as e:
        if "至少留一位伙伴" in str(e):
            raw = data.get("partners") if isinstance(data, dict) else None
            if isinstance(raw, list) and raw:
                # 旧配置写过伙伴、全是帮手被丢完：回默认五位，界面照常用
                return dict(default_config(pack_ids), initialized=True)
        return dict(default_config(pack_ids), initialized=False, load_error=str(e)[:200])
    except (OSError, ValueError) as e:
        return dict(default_config(pack_ids), initialized=False, load_error=str(e)[:200])


def save(data, pack_ids):
    """校验后整份覆盖写入：先写临时文件再原子替换，权限 0600。回写进去的那份。"""
    cfg = validate(data, pack_ids)
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".ui-config-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return cfg
