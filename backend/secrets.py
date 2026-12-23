#!/usr/bin/env python3
"""tao v0.15 · 凭据保险箱薄封装（README 第二十六节 1～3 小节＋第二十七节 1/3 小节）.

- v0.14 起私钥优先走新格式 `age.key.vault`（scrypt＋AES-256-GCM，网页向导产物，
  核心逻辑在 vault.py）；无 vault 文件时回落旧格式 `age.key.age`（age -p 产物，
  pty 姿势原样保留，作服务器运维后门）。
- v0.15 起凭据存通用代码表 `vault.sops`（名字↔真值，README 27.1）；旧
  `feishu.env.sops` 在解锁路径上自动迁入代码表并改名归档（一次性、幂等，迁移前
  仍认旧文件）；内置条目 feishu_app_id／feishu_app_secret；取用走 refs_*／resolve
  薄封装（真值只在内存，审计只记名字与结果）。
- 明文只在内存，经环境变量注入子进程（SOPS_AGE_KEY 走环境、passphrase 不进 argv）。
- 三态：unconfigured（无密文文件）／locked（有密文但未解锁）／unlocked（飞书已加载）。
- 口令防爆破：连续 5 次错误锁 60 秒（unlock／reset 共用同一计数器）。
- setup（向导后端：建库→写代码表→立即解锁并启动飞书）与 reset（清保险箱）。
"""

from __future__ import annotations

import json
import os
import pty
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

# vault 导入双模式：包内（backend.secrets）走相对导入；测试经 importlib 单文件加载
# 本模块时无父包，回退同目录直载（与 test_v013.py 的加载姿势兼容）。
try:
    from . import vault as vt
except ImportError:  # noqa: BLE001 — 单文件加载（无父包）时走这里
    import importlib.util as _ilu

    _vt_spec = _ilu.spec_from_file_location(
        "studio_vault", str(Path(__file__).resolve().parent / "vault.py"))
    vt = _ilu.module_from_spec(_vt_spec)
    _vt_spec.loader.exec_module(vt)

SOPS_BIN = os.environ.get("SOPS_BIN", "sops")
AGE_BIN = os.environ.get("AGE_BIN", "age")
SECRETS_DIR = Path(os.environ.get("SECRETS_DIR", "/share/config/sops"))
CIPHER_PATH = SECRETS_DIR / "feishu.env.sops"   # 旧密文（v0.13/v0.14 产物；迁移前认它）
VAULT_SOPS_PATH = SECRETS_DIR / "vault.sops"    # v0.15 代码表（现役）
KEY_PATH = SECRETS_DIR / "age.key.age"          # 旧格式：passphrase 加密的 age 私钥（回落）
KEY_VAULT_PATH = SECRETS_DIR / "age.key.vault"  # 新格式：派生加密的 age 私钥（优先）
PUB_PATH = SECRETS_DIR / ".age.pub"             # 公钥明文（可公开）

FAIL_LOCK_LIMIT = 5
FAIL_LOCK_SECONDS = 60
PASSPHRASE_MIN_LEN = 6          # 与网页向导前端校验一致

_lock = threading.RLock()
_age_key = ""            # 解出的 age 私钥（仅内存；lock 清空）
_attempts = 0            # 连续口令错误计数（unlock／reset 共用）
_locked_until = 0.0      # 口令锁截止 epoch


# v0.23：保险箱还没配置时，首页启动器的三条登记先落在工作台数据目录的这个文件里
# （明文、0600；ZT 2026-12-07 定：接入 API 在前、飞书与保险箱配置在后）。
# 首次建保险箱时由 setup() 搬进代码表并删掉本文件；保险箱配置之后本文件不再参与。
# 第 50 班（README 四十.33.1）：登记条目加 llm_auto_compact_window（按接口地址
# 匹配预设带出的 CLAUDE_CODE_AUTO_COMPACT_WINDOW 建议值；不在本白名单里，
# 未配保险箱时 ref_set 会当 unconfigured 拒掉，启动器临时文件也会滤掉它）。
LAUNCHER_REFS = ("llm_base_url", "llm_api_key", "llm_model", "llm_auto_compact_window")


def _launcher_file() -> Path:
    return Path(os.environ.get("STUDIO_LLM_LAUNCHER_FILE", "/app/data/llm-launcher.json"))


def _launcher_file_load() -> dict[str, str]:
    """读临时文件里启动器的三条；文件不在、读不了、格式不对都回空表（不抛）."""
    try:
        data = json.loads(_launcher_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: str(data[k]) for k in LAUNCHER_REFS if isinstance(data.get(k), str)}


def _launcher_file_save(values: dict[str, str]) -> None:
    """整表重写临时文件：先写临时文件、0600、原子替换；父目录不存在就建."""
    final = _launcher_file()
    final.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps({k: values[k] for k in LAUNCHER_REFS if k in values}, ensure_ascii=False)
    fd, tmp = tempfile.mkstemp(prefix="llm-launcher-", suffix=".json.tmp", dir=str(final.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, final)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _launcher_file_clear() -> None:
    try:
        _launcher_file().unlink()
    except FileNotFoundError:
        pass


# ---------------------------------------------------------------- 状态

def key_format() -> str | None:
    """'vault'（新）｜'age'（旧，运维后门）｜None（未配置）."""
    if KEY_VAULT_PATH.is_file():
        return "vault"
    if KEY_PATH.is_file():
        return "age"
    return None


def sops_ready() -> bool:
    """v0.15：认代码表 `vault.sops`；迁移前旧密文 `feishu.env.sops` 也算就绪."""
    return (VAULT_SOPS_PATH.is_file() or CIPHER_PATH.is_file()) and key_format() is not None


def unlocked() -> bool:
    with _lock:
        return bool(_age_key)


def state() -> str:
    """unconfigured | locked | unlocked（/api/health 的 secrets_state）."""
    if not sops_ready():
        return "unconfigured"
    return "unlocked" if unlocked() else "locked"


def status() -> dict:
    with _lock:
        return {
            "sops_ready": sops_ready(),
            "state": state(),
            "locked": state() == "locked",
            "format": key_format(),
            "feishu_loaded": unlocked(),
            "passphrase_wrong_attempts": _attempts,
            "lock_remaining_s": max(0, int(_locked_until - time.time())) if _locked_until else 0,
        }


# ---------------------------------------------------------------- 内部工具

def _note_fail() -> int:
    global _attempts
    _attempts += 1
    return _attempts


def _note_ok() -> None:
    global _attempts, _locked_until
    _attempts = 0
    _locked_until = 0.0


def lock_remaining() -> int:
    with _lock:
        return max(0, int(_locked_until - time.time())) if _locked_until else 0


def _rate_limited() -> bool:
    with _lock:
        return bool(_locked_until and _locked_until > time.time())


def _age_decrypt(passphrase: str) -> tuple[int, bytes, str]:
    """旧格式回落：`age -d age.key.age`，passphrase 经 pty stdin 喂入（argv/文件不带明文）.

    age 1.x 拒绝非终端 stdin 的口令，故用 pty：返回 (rc, stdout, stderr)。
    """
    master, slave = pty.openpty()
    try:
        p = subprocess.Popen(
            [AGE_BIN, "-d", str(KEY_PATH)],
            stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
    finally:
        os.close(slave)
    try:
        os.write(master, (passphrase + "\n").encode("utf-8"))
        out, err = p.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        p.kill()
        out, err = p.communicate()
        return 124, b"", "age 超时"
    finally:
        try:
            os.close(master)
        except OSError:
            pass
    return p.returncode, out, err.decode("utf-8", "replace")


def _sops_decrypt() -> str:
    """`sops -d feishu.env.sops`（薄封装：核心在 vault.open_secret，三格式兜底不变）."""
    return vt.open_secret(_age_key, CIPHER_PATH, sops_bin=SOPS_BIN)


def _parse_env(blob: str) -> dict[str, str]:
    return vt.parse_env(blob)


def _extract_key(key_text: str) -> str:
    """从私钥文本里取 AGE-SECRET-KEY- 行；取不到抛 SecretsError('crypto')."""
    for line in key_text.splitlines():
        if line.strip().startswith("AGE-SECRET-KEY-"):
            return line.strip()
    raise SecretsError("crypto", "私钥文件里没有 age 私钥")


# ---------------------------------------------------------------- 三接口实现

class SecretsError(Exception):
    """status: 'rate_limited' | 'unconfigured' | 'already_unlocked' | 'already_configured'
    | 'bad_passphrase' | 'crypto' | 'locked' | 'not_found' | 'bad_params'
    | 'builtin_protected'."""

    def __init__(self, status: str, detail: str = "", remaining: int = 0):
        super().__init__(detail or status)
        self.status = status
        self.detail = detail or status
        self.remaining = remaining


def _load_feishu_creds() -> tuple[str, str]:
    """解锁路径取飞书两条：认代码表 `vault.sops`（现役）；
    无代码表时读旧密文 `feishu.env.sops` 并尝试自动迁移（失败只告警，不挡解锁）.

    v0.23：两条都空＝不用飞书。
    调用前置：sops_ready() 已过、_age_key 已在内存（持锁环境）。
    """
    global _age_key
    if VAULT_SOPS_PATH.is_file():
        if CIPHER_PATH.is_file():
            # 残留旧密文（重复迁移残留／半程异常）：归档收尾，不重写表（幂等）
            try:
                vt._archive_legacy_cipher(CIPHER_PATH)
            except OSError as e:
                print(f"[vault] 旧密文归档收尾失败（不影响解锁）: {e}",
                      file=sys.stderr, flush=True)
        values, _meta = vt.load_refs(_age_key, VAULT_SOPS_PATH, sops_bin=SOPS_BIN)
        app_id = values.get(vt.BUILTIN_REFS[0], "")
        app_secret = values.get(vt.BUILTIN_REFS[1], "")
        if bool(app_id) != bool(app_secret):
            raise SecretsError("crypto", "代码表里飞书两条只缺一（feishu_app_id／feishu_app_secret）")
        return app_id, app_secret   # 两条都空＝不用飞书（v0.23 起允许）
    blob = _sops_decrypt()
    # v0.15.1 一致性收尾：旧文件分支改用 _parse_table（原样取值，不 strip／不去引号）——
    # 与迁入代码表的写表口径一致，病态旧值（首尾空白／引号）首次解锁传给飞书的值
    # ＝之后 resolve 出来的值。
    creds = vt._parse_table(blob)[0]
    app_id = creds.get("FEISHU_APP_ID", "")
    app_secret = creds.get("FEISHU_APP_SECRET", "")
    if not app_id or not app_secret:
        raise SecretsError("crypto", "密文里缺 FEISHU_APP_ID／FEISHU_APP_SECRET")
    # v0.15 自动迁移：旧文件 → 代码表（一次性、幂等）。公钥缺失（旧 age 后门库）
    # 或迁移失败都不挡本次解锁——旧文件保留，下次解锁再试。
    if PUB_PATH.is_file():
        try:
            pub = PUB_PATH.read_text(encoding="utf-8").strip()
            vt.migrate_legacy(_age_key, pub, sops_bin=SOPS_BIN, base_dir=SECRETS_DIR)
        except vt.VaultError as e:
            print(f"[vault] 旧 feishu.env.sops 自动迁移未完成（旧文件保留，下次解锁重试）: "
                  f"{e.detail}", file=sys.stderr, flush=True)
    return app_id, app_secret


def unlock(passphrase: str, feishu_mod) -> dict:
    """解锁：age 私钥解到内存（vault 优先／旧格式 pty 回落）→ 取飞书两条（代码表
    优先，旧文件自动迁移）→ feishu.init＋start."""
    global _age_key, _locked_until
    passphrase = passphrase or ""
    if not passphrase:
        raise SecretsError("bad_passphrase", "口令不能为空")
    with _lock:
        if not sops_ready():
            raise SecretsError("unconfigured", "保险箱未配置（无密文文件）")
        if state() == "unlocked":
            raise SecretsError("already_unlocked", "已处于解锁状态")
        if _rate_limited():
            rem = lock_remaining()
            raise SecretsError("rate_limited", f"失败次数过多，请 {rem} 秒后再试", rem)
        if key_format() == "vault":
            try:
                key_text = vt.unlock_key(passphrase, key_path=KEY_VAULT_PATH)
            except vt.VaultError as e:
                if e.status == "bad_passphrase":
                    n = _note_fail()
                    if n >= FAIL_LOCK_LIMIT:
                        _locked_until = time.time() + FAIL_LOCK_SECONDS
                        raise SecretsError("rate_limited",
                                           f"连续 {n} 次口令错误，锁定 60 秒",
                                           FAIL_LOCK_SECONDS)
                    raise SecretsError("bad_passphrase", "口令不对",
                                       remaining=FAIL_LOCK_LIMIT - n)
                raise SecretsError("crypto", e.detail)
            _age_key = _extract_key(key_text)
        else:
            rc, out, err = _age_decrypt(passphrase)
            if rc != 0:
                n = _note_fail()
                if n >= FAIL_LOCK_LIMIT:
                    _locked_until = time.time() + FAIL_LOCK_SECONDS
                    raise SecretsError("rate_limited",
                                       f"连续 {n} 次口令错误，锁定 60 秒", FAIL_LOCK_SECONDS)
                raise SecretsError("bad_passphrase", "口令不对", remaining=FAIL_LOCK_LIMIT - n)
            _age_key = _extract_key(out.decode("utf-8", "replace"))
        try:
            app_id, app_secret = _load_feishu_creds()
        except SecretsError:
            _age_key = ""
            raise
        except vt.VaultError as e:
            _age_key = ""
            _note_fail()
            raise SecretsError("crypto", e.detail) from None
        # README 24.3：写入本进程 os.environ（进程内存；/proc/PID/environ 不受影响），
        # 再热加载飞书。lock 时一并清除。
        if app_id and app_secret:
            os.environ["FEISHU_APP_ID"] = app_id
            os.environ["FEISHU_APP_SECRET"] = app_secret
        else:
            os.environ.pop("FEISHU_APP_ID", None)
            os.environ.pop("FEISHU_APP_SECRET", None)
        _note_ok()
    feishu_mod.init(app_id, app_secret)   # 两条都空时飞书通道未启用，start() 直接返回
    feishu_mod.start()
    return status()


def lock(feishu_mod) -> dict:
    """上锁（应急）：停飞书长连接、清内存私钥与明文、os.environ 摘除。"""
    with _lock:
        global _age_key
        _age_key = ""
        os.environ.pop("FEISHU_APP_ID", None)
        os.environ.pop("FEISHU_APP_SECRET", None)
    feishu_mod.reset_credentials()
    return status()


# ---------------------------------------------------------------- v0.14 向导两接口实现

def setup(app_id: str, app_secret: str, passphrase: str, feishu_mod) -> dict:
    """向导后端（README 26.2 步骤 3；v0.15 改直写代码表）：建库→写代码表→立即解锁（有飞书凭据才启动飞书）.

    v0.23：飞书凭据可都空；启动器临时文件里的三条搬进代码表后删文件。
    全程持锁防并发重复建库；中途任何失败都清掉本半程产物（不留坏库）。
    """
    created = False
    imported: dict[str, str] = {}
    try:
        with _lock:
            if sops_ready():
                raise SecretsError("already_configured", "保险箱已配置；如需重置先调 reset")
            if len(passphrase or "") < PASSPHRASE_MIN_LEN:
                raise SecretsError("bad_passphrase",
                                   f"口令至少 {PASSPHRASE_MIN_LEN} 位")
            # v0.23（ZT 2026-12-07 定）：飞书凭据可选——要填就都填，不用飞书就都留空
            if bool(app_id) != bool(app_secret):
                raise SecretsError("bad_params", "飞书 App ID 和 App Secret 要填就都填；不用飞书就都留空")
            vt.create(passphrase, base_dir=SECRETS_DIR)
            created = True
            pub = PUB_PATH.read_text(encoding="utf-8").strip()
            now = vt._now_iso()
            values: dict[str, str] = {}
            meta: dict = {}
            if app_id:
                values[vt.BUILTIN_REFS[0]] = app_id
                values[vt.BUILTIN_REFS[1]] = app_secret
                meta[vt.BUILTIN_REFS[0]] = {"builtin": True, "note": "飞书 App ID", "added_at": now}
                meta[vt.BUILTIN_REFS[1]] = {"builtin": True, "note": "飞书 App Secret", "added_at": now}
            # v0.23：把临时文件里启动器的三条搬进保险箱
            imported = _launcher_file_load()
            for k in LAUNCHER_REFS:
                if k in imported:
                    values[k] = imported[k]
                    meta[k] = {"builtin": False, "note": "首页启动器", "added_at": now}
            vt.save_refs(pub, values, meta, path=VAULT_SOPS_PATH, sops_bin=SOPS_BIN)
    except vt.VaultError as e:
        if created:
            _cleanup_partial()
        # 名字／值校验不合规（bad_params，如凭据带换行）透传给接口回 400，不落 500
        raise SecretsError(e.status if e.status == "bad_params" else "crypto",
                           e.detail) from None
    try:
        st = unlock(passphrase, feishu_mod)   # vault 路径：解私钥→代码表→feishu
    except SecretsError:
        _cleanup_partial()
        raise
    _launcher_file_clear()   # 搬家成功才删明文文件
    st["launcher_imported"] = bool(imported)
    return st


def _cleanup_partial() -> None:
    """setup 半程失败：删掉本次建库产物（代码表／vault／pub；旧格式 age.key.age 不动）."""
    for f in (VAULT_SOPS_PATH, KEY_VAULT_PATH, PUB_PATH):
        try:
            f.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass


def reset(passphrase: str, feishu_mod) -> dict:
    """清空保险箱（删 vault／密文等四件，停飞书，绑定关系保留）；口令须先验对."""
    global _age_key, _locked_until
    passphrase = passphrase or ""
    if not passphrase:
        raise SecretsError("bad_passphrase", "口令不能为空")
    with _lock:
        fmt = key_format()
        if fmt is None and not CIPHER_PATH.is_file():
            raise SecretsError("unconfigured", "保险箱未配置，无需重置")
        if _rate_limited():
            rem = lock_remaining()
            raise SecretsError("rate_limited", f"失败次数过多，请 {rem} 秒后再试", rem)
        if fmt == "vault":
            try:
                vt.unlock_key(passphrase, key_path=KEY_VAULT_PATH)
            except vt.VaultError as e:
                if e.status == "bad_passphrase":
                    n = _note_fail()
                    if n >= FAIL_LOCK_LIMIT:
                        _locked_until = time.time() + FAIL_LOCK_SECONDS
                        raise SecretsError("rate_limited",
                                           f"连续 {n} 次口令错误，锁定 60 秒",
                                           FAIL_LOCK_SECONDS)
                    raise SecretsError("bad_passphrase", "口令不对",
                                       remaining=FAIL_LOCK_LIMIT - n)
                raise SecretsError("crypto", e.detail)
            _note_ok()
        elif fmt == "age":
            rc, _out, _err = _age_decrypt(passphrase)
            if rc != 0:
                n = _note_fail()
                if n >= FAIL_LOCK_LIMIT:
                    _locked_until = time.time() + FAIL_LOCK_SECONDS
                    raise SecretsError("rate_limited",
                                       f"连续 {n} 次口令错误，锁定 60 秒", FAIL_LOCK_SECONDS)
                raise SecretsError("bad_passphrase", "口令不对",
                                   remaining=FAIL_LOCK_LIMIT - n)
            _note_ok()
        else:
            # 只有密文、没有任何私钥文件（半坏状态）：放行清理（口令无法验证）
            pass
        _age_key = ""
        os.environ.pop("FEISHU_APP_ID", None)
        os.environ.pop("FEISHU_APP_SECRET", None)
        vt.clear_files(base_dir=SECRETS_DIR)
    feishu_mod.reset_credentials()
    return status()


# ---------------------------------------------------------------- v0.15 代码表取用（README 27.3）
# 薄封装：真值只在内存流转；审计由 REST 层记名字与结果，不记真值。

def _refs_unlocked() -> str:
    """取用前置闸：未配置 409（'unconfigured'）／未解锁 423（'locked'）；过闸回内存私钥."""
    if not sops_ready():
        raise SecretsError("unconfigured", "保险箱未配置（无代码表）")
    with _lock:
        key = _age_key
    if not key:
        raise SecretsError("locked", "保险箱未解锁")
    return key


def _refs_pub() -> str:
    if not PUB_PATH.is_file():
        raise SecretsError("crypto", "公钥文件缺失（.age.pub），无法重写代码表")
    return PUB_PATH.read_text(encoding="utf-8").strip()


def _refs_vt_error(e: vt.VaultError) -> SecretsError:
    if e.status == "bad_params":
        return SecretsError("bad_params", e.detail)
    return SecretsError("crypto", e.detail)


def refs_list() -> list[dict]:
    """列代码表：[{name, has_value, added_at, note, builtin}]——不回真值."""
    key = _refs_unlocked()
    try:
        values, meta = vt.load_refs(key, VAULT_SOPS_PATH, sops_bin=SOPS_BIN)
    except vt.VaultError as e:
        raise _refs_vt_error(e) from None
    names = sorted(values, key=lambda n: (n not in vt.BUILTIN_REFS, n))
    out = []
    for n in names:
        m = meta.get(n) if isinstance(meta.get(n), dict) else {}
        out.append({
            "name": n,
            "has_value": bool(values.get(n)),
            "added_at": str(m.get("added_at") or ""),
            "note": str(m.get("note") or ""),
            "builtin": n in vt.BUILTIN_REFS,
        })
    return out


def ref_set(name: str, value: str, note: str | None = None) -> dict:
    """新增／覆盖条目（解锁态）；整表重新加密落盘。内置条目允许覆盖（只有删除受保护）."""
    try:
        vt.validate_ref_name(name)
        vt.validate_ref_value(value)
    except vt.VaultError as e:
        raise _refs_vt_error(e) from None
    if not sops_ready():
        if name not in LAUNCHER_REFS:
            raise SecretsError("unconfigured", "保险箱未配置（无代码表）")
        vals = _launcher_file_load()
        vals[name] = value
        _launcher_file_save(vals)
        return {"ok": True, "name": name, "builtin": False, "storage": "file"}
    key = _refs_unlocked()
    try:
        values, meta = vt.load_refs(key, VAULT_SOPS_PATH, sops_bin=SOPS_BIN)
        m = dict(meta.get(name)) if isinstance(meta.get(name), dict) else {}
        m.setdefault("added_at", vt._now_iso())     # 覆盖保留原登记时间
        if note is not None:
            m["note"] = str(note)[:200]
        meta[name] = m
        values[name] = value
        vt.save_refs(_refs_pub(), values, meta, path=VAULT_SOPS_PATH, sops_bin=SOPS_BIN)
    except vt.VaultError as e:
        raise _refs_vt_error(e) from None
    return {"ok": True, "name": name, "builtin": name in vt.BUILTIN_REFS}


def ref_delete(name: str) -> dict:
    """删除条目；内置两条受保护（'builtin_protected'），查无此名 'not_found'."""
    try:
        vt.validate_ref_name(name)
    except vt.VaultError as e:
        raise _refs_vt_error(e) from None
    if name in vt.BUILTIN_REFS:
        raise SecretsError("builtin_protected", f"内置条目不可删除: {name}")
    if not sops_ready():
        # v0.23：保险箱没配置——启动器的三条可从临时文件删，其余条目照旧报未配置
        if name not in LAUNCHER_REFS:
            raise SecretsError("unconfigured", "保险箱未配置（无代码表）")
        vals = _launcher_file_load()
        if name not in vals:
            raise SecretsError("not_found", f"查无此条目: {name}")
        del vals[name]
        _launcher_file_save(vals)
        return {"ok": True, "name": name}
    key = _refs_unlocked()
    try:
        values, meta = vt.load_refs(key, VAULT_SOPS_PATH, sops_bin=SOPS_BIN)
        if name not in values:
            raise SecretsError("not_found", f"查无此条目: {name}")
        del values[name]
        meta.pop(name, None)
        vt.save_refs(_refs_pub(), values, meta, path=VAULT_SOPS_PATH, sops_bin=SOPS_BIN)
    except vt.VaultError as e:
        raise _refs_vt_error(e) from None
    return {"ok": True, "name": name}


def resolve(name: str) -> str:
    """取真值（解锁态）；查无此名 'not_found'。真值只回给调用方，不落任何文件."""
    try:
        vt.validate_ref_name(name)
    except vt.VaultError as e:
        raise _refs_vt_error(e) from None
    if not sops_ready():
        # v0.23：保险箱没配置——启动器的三条从临时文件取，其余条目照旧报未配置
        vals = _launcher_file_load()
        if name in vals:
            return vals[name]
        raise SecretsError("unconfigured", "保险箱未配置（无代码表）")
    key = _refs_unlocked()
    try:
        values, _meta = vt.load_refs(key, VAULT_SOPS_PATH, sops_bin=SOPS_BIN)
    except vt.VaultError as e:
        raise _refs_vt_error(e) from None
    if name not in values:
        raise SecretsError("not_found", f"查无此条目: {name}")
    return values[name]
