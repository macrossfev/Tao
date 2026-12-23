#!/usr/bin/env python3
"""tao v0.15 · 密钥库（Vault）核心模块（README 第二十六节 1 小节＋第二十七节 1 小节）.

解决 `age -p` 在非特权容器里只认 /dev/tty、网页向导用不了的问题：
- age 私钥的口令保护改用「scrypt 派生密钥＋AES-256-GCM 认证加密」（纯 Python，
  cryptography 库），不依赖终端、服务器与 Windows 通用；
- `age-keygen` 只负责生成密钥对；公钥明文落 `.age.pub`（可公开）；
- 私钥密文落 `age.key.vault`（JSON：{v:1, kdf:"scrypt", n:15, salt, nonce, ct}，
  n 记录的是指数（实际 N=2**n），r=8、p=1 为代码常量；解密参数只认文件里记录的值，
  不信任调用方）；
- 凭据密文仍走 sops 标准格式：`sops -e/-d --input-type dotenv`，解密侧 SOPS_AGE_KEY
  只走子进程环境（不进 argv/文件）；加密侧公钥走 --age 参数（公钥本可公开）；
  解密保留三格式兜底（自动→dotenv→binary），兼容管理员旧入库姿势；
- v0.15 密钥代码表（README 27.1）：密文文件升级为通用代码表 `vault.sops`
  （dotenv，每行 `<名字>=<真值>`，元数据走 `__meta__` JSON 行），私钥保护沿用
  `age.key.vault`；内置条目 feishu_app_id／feishu_app_secret；旧 `feishu.env.sops`
  在解锁路径上自动迁入代码表并改名归档（一次性、幂等）；
- 旧格式 `age.key.age`（age -p 产物，仅服务器运维后门）只在本模块做存在性判断，
  解密仍由 secrets.py 的 pty 路径负责——网页向导只产生新格式。

口令防爆破（5 次错锁 60 秒）由封装层 secrets.py 沿用既有计数器，本模块保持无状态。
全部路径可被测试覆盖（模块属性 / 显式参数），测试一律临时目录。
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

SOPS_BIN = os.environ.get("SOPS_BIN", "sops")
AGE_KEYGEN_BIN = os.environ.get("AGE_KEYGEN_BIN", "age-keygen")
SECRETS_DIR = Path(os.environ.get("SECRETS_DIR", "/share/config/sops"))
PUB_PATH = SECRETS_DIR / ".age.pub"           # 公钥明文（可公开）
VAULT_KEY_PATH = SECRETS_DIR / "age.key.vault"  # 新格式：派生加密的 age 私钥
AGE_KEY_PATH = SECRETS_DIR / "age.key.age"    # 旧格式（运维后门，仅存在性判断）
CIPHER_PATH = SECRETS_DIR / "feishu.env.sops"          # 旧密文（v0.13/v0.14，迁移前）
VAULT_SOPS_PATH = SECRETS_DIR / "vault.sops"           # v0.15 代码表（现役）
LEGACY_ARCHIVE_SUFFIX = ".migrated"           # 旧密文迁移后改名 feishu.env.sops.migrated

# v0.15 代码表约定
BUILTIN_REFS = ("feishu_app_id", "feishu_app_secret")   # 内置条目（删除接口 403）
REF_NAME_RE = re.compile(r"^[a-z0-9_]{1,40}$")           # 名字规则（全小写）
META_KEY = "__meta__"   # 代码表里的元数据行（JSON：名字 → {note, added_at}）
RESERVED_NAME_PREFIXES = ("__", "sops_")   # 保留前缀（__ 开头／sops_ 开头）
REF_VALUE_MAX_LEN = 4096                   # 值长度上限（dotenv 单行值的合理界）

SCRYPT_R = 8
SCRYPT_P = 1
DERIVED_BITS = 32          # 派生密钥长度（字节）→ AES-256
N_EXP_MIN, N_EXP_MAX = 10, 20   # N=2**n 的合理区间；文件里超出即拒绝（防 tamper 放大耗时）
KEYGEN_TIMEOUT = 30
SOPS_TIMEOUT = 30


class VaultError(Exception):
    """status: 'bad_passphrase' | 'bad_params' | 'not_found' | 'crypto'."""

    def __init__(self, status: str, detail: str = ""):
        super().__init__(detail or status)
        self.status = status
        self.detail = detail or status


# ---------------------------------------------------------------- 文件级状态

def key_format(*, key_vault_path: Path | None = None,
               age_key_path: Path | None = None) -> str | None:
    """保险箱私钥格式：'vault'（新）｜'age'（旧，运维后门）｜None（未配置）."""
    kv = key_vault_path or VAULT_KEY_PATH
    ka = age_key_path or AGE_KEY_PATH
    if kv.is_file():
        return "vault"
    if ka.is_file():
        return "age"
    return None


def status(*, unlocked: bool = False,
           key_vault_path: Path | None = None,
           age_key_path: Path | None = None,
           pub_path: Path | None = None,
           cipher_path: Path | None = None,
           refs_path: Path | None = None) -> dict:
    """文件级三态＋文件存在性（unlocked 由持有内存私钥的封装层注入）."""
    fmt = key_format(key_vault_path=key_vault_path, age_key_path=age_key_path)
    pub = pub_path or PUB_PATH
    cipher = cipher_path or CIPHER_PATH
    if fmt is None:
        state = "unconfigured"
    else:
        state = "unlocked" if unlocked else "locked"
    return {
        "state": state,
        "format": fmt,
        "has_pub": pub.is_file(),
        "has_key_vault": (key_vault_path or VAULT_KEY_PATH).is_file(),
        "has_key_age": (age_key_path or AGE_KEY_PATH).is_file(),
        "has_cipher": cipher.is_file(),
        "has_refs": (refs_path or VAULT_SOPS_PATH).is_file(),
    }


# ---------------------------------------------------------------- 核心：建库／解锁

def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _unb64(s: str) -> bytes:
    return base64.b64decode(s.encode("ascii"))


def _derive(passphrase: str, salt: bytes, n_exp: int) -> bytes:
    kdf = Scrypt(salt=salt, length=DERIVED_BITS, n=2 ** n_exp, r=SCRYPT_R, p=SCRYPT_P)
    return kdf.derive(passphrase.encode("utf-8"))


def _load_vault_json(key_path: Path) -> dict:
    try:
        raw = key_path.read_bytes()
    except OSError as e:
        raise VaultError("not_found", f"读不到私钥文件: {type(e).__name__}") from None
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise VaultError("crypto", "私钥文件不是合法 JSON") from None
    if not isinstance(doc, dict) or doc.get("v") != 1 or doc.get("kdf") != "scrypt":
        raise VaultError("crypto", "私钥文件版本／KDF 不认识")
    n_exp = doc.get("n")
    if not isinstance(n_exp, int) or not (N_EXP_MIN <= n_exp <= N_EXP_MAX):
        raise VaultError("crypto", "scrypt 参数不合法（n 指数超界）")
    for f in ("salt", "nonce", "ct"):
        if not isinstance(doc.get(f), str) or not doc[f]:
            raise VaultError("crypto", f"私钥文件缺字段 {f}")
    return doc


def create(passphrase: str, *, base_dir: Path | None = None) -> str:
    """建库：age-keygen 生成密钥对 → 公钥明文落盘、私钥派生加密落盘。返回公钥.

    幂等覆盖（仅在调用方已确认「未配置」后调用；封装层持锁保证）。
    """
    if not passphrase:
        raise VaultError("bad_passphrase", "口令不能为空")
    d = base_dir or SECRETS_DIR
    try:
        p = subprocess.run([AGE_KEYGEN_BIN], capture_output=True, text=True,
                           timeout=KEYGEN_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError) as e:
        raise VaultError("crypto", f"age-keygen 执行失败: {type(e).__name__}") from None
    if p.returncode != 0:
        raise VaultError("crypto", f"age-keygen 失败 rc={p.returncode}")
    priv_text = p.stdout
    if "AGE-SECRET-KEY-" not in priv_text:
        raise VaultError("crypto", "age-keygen 输出里没有私钥")
    m = (re.search(r"age1[0-9a-z]{20,}", p.stderr or "")
         or re.search(r"age1[0-9a-z]{20,}", priv_text))
    if not m:
        raise VaultError("crypto", "取不到公钥")
    pub = m.group(0)
    salt = os.urandom(16)
    nonce = os.urandom(12)
    key = _derive(passphrase, salt, 15)
    ct = AESGCM(key).encrypt(nonce, priv_text.encode("utf-8"), None)
    doc = {"v": 1, "kdf": "scrypt", "n": 15,
           "salt": _b64(salt), "nonce": _b64(nonce), "ct": _b64(ct)}
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    pub_f, key_f = d / ".age.pub", d / "age.key.vault"
    pub_f.write_text(pub + "\n", encoding="utf-8")
    key_f.write_text(json.dumps(doc, indent=1), encoding="utf-8")
    os.chmod(pub_f, 0o600)
    os.chmod(key_f, 0o600)
    return pub


def unlock_key(passphrase: str, *, key_path: Path | None = None) -> str:
    """按文件记录的参数派生并解密私钥；口令错抛 VaultError('bad_passphrase')."""
    if not passphrase:
        raise VaultError("bad_passphrase", "口令不能为空")
    kp = key_path or VAULT_KEY_PATH
    doc = _load_vault_json(kp)
    try:
        key = _derive(passphrase, _unb64(doc["salt"]), doc["n"])
        pt = AESGCM(key).decrypt(_unb64(doc["nonce"]), _unb64(doc["ct"]), None)
    except InvalidTag:
        raise VaultError("bad_passphrase", "口令不对") from None
    except (ValueError, TypeError):
        raise VaultError("crypto", "私钥密文字段不合法") from None
    text = pt.decode("utf-8", "replace")
    if "AGE-SECRET-KEY-" not in text:
        raise VaultError("crypto", "解出的私钥内容不合法")
    return text


# ---------------------------------------------------------------- sops 封装

def seal_secret(pub: str, env_text: str, *, out_path: Path | None = None,
                sops_bin: str | None = None) -> None:
    """`sops -e --age <pub> --input-type dotenv --output-type dotenv` 落密文（0600）.

    明文只经临时文件（0600，用完即删）；公钥走 --age 参数（公钥本可公开）。
    """
    op = out_path or CIPHER_PATH
    bin_ = sops_bin or SOPS_BIN
    op.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="vault-seal-", suffix=".env")
    tf = Path(tmp)
    try:
        os.write(fd, env_text.encode("utf-8"))
        os.close(fd)
        os.chmod(tf, 0o600)
        p = subprocess.run(
            [bin_, "-e", "--age", pub,
             "--input-type", "dotenv", "--output-type", "dotenv",
             "--output", str(op), str(tf)],
            capture_output=True, text=True, timeout=SOPS_TIMEOUT)
        if p.returncode != 0:
            raise VaultError("crypto",
                             f"sops -e 失败 rc={p.returncode}: {(p.stderr or '')[:120]}")
    finally:
        try:
            tf.unlink()
        except OSError:
            pass
    try:
        os.chmod(op, 0o600)
    except OSError:
        pass


def open_secret(private_key: str, path: Path | None = None,
                *, sops_bin: str | None = None) -> str:
    """`sops -d` 解密（三格式兜底：自动→dotenv→binary）；SOPS_AGE_KEY 走子进程环境."""
    cp = path or CIPHER_PATH
    bin_ = sops_bin or SOPS_BIN
    env = dict(os.environ)
    env["SOPS_AGE_KEY"] = private_key
    env.pop("SOPS_AGE_KEY_FILE", None)
    last_err = ""
    for fmt in (None, "dotenv", "binary"):
        cmd = [bin_, "-d"]
        if fmt:
            cmd += ["--input-type", fmt, "--output-type", fmt]
        cmd.append(str(cp))
        try:
            p = subprocess.run(cmd, env=env, capture_output=True, text=True,
                               timeout=SOPS_TIMEOUT)
        except subprocess.TimeoutExpired:
            last_err = f"sops -d 超时（{fmt or '自动格式'}）"
            continue
        if p.returncode == 0:
            return p.stdout
        last_err = f"sops 解密失败（rc={p.returncode}，{fmt or '自动格式'}）"
    raise VaultError("crypto", last_err)


def parse_env(blob: str) -> dict[str, str]:
    """dotenv 极简解析（键=值；去引号；忽略注释与空行）。与 secrets.py 旧实现一致."""
    out: dict[str, str] = {}
    for line in blob.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip("'\"")
    return out


def clear_files(*, base_dir: Path | None = None) -> None:
    """清保险箱全部文件（pub/vault/旧 key/旧密文/代码表/迁移归档）；封装层 reset 用；缺件跳过."""
    d = base_dir or SECRETS_DIR
    for name in (".age.pub", "age.key.vault", "age.key.age", "feishu.env.sops",
                 "vault.sops", "feishu.env.sops.migrated"):
        try:
            (d / name).unlink()
        except FileNotFoundError:
            pass


# ---------------------------------------------------------------- v0.15 密钥代码表

def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def validate_ref_name(name: str) -> str:
    """名字规则 `^[a-z0-9_]{1,40}$`＋保留名拦截；不合规抛 VaultError('bad_params')，合规返回原名.

    保留名：`__meta__`（元数据行）、`__` 开头（元数据命名空间）、`sops_` 开头与
    `sops` 本名（sops 自身保留，加密时会被当元数据拒绝）。
    """
    if not isinstance(name, str) or not REF_NAME_RE.match(name or ""):
        raise VaultError("bad_params",
                         "名字须为小写字母／数字／下划线，1～40 位（^[a-z0-9_]{1,40}$）")
    if (name == META_KEY or name == "sops"
            or name.startswith(RESERVED_NAME_PREFIXES)):
        raise VaultError("bad_params",
                         "名字是保留名：__meta__／__ 开头／sops／sops_ 开头不可用")
    return name


def validate_ref_value(value: str) -> str:
    """值校验：非空、不含换行（\\n／\\r）、长度 ≤ 4096；不合规抛 VaultError('bad_params')，合规原样返回.

    dotenv 按行解析：值里带换行会被拆成多行，等于向表里注入新条目——写死整张表，
    所以换行在写入口就拒掉（多行内容请先转成单行，如 PEM 压成一行再登记）。
    """
    if not isinstance(value, str) or not value:
        raise VaultError("bad_params", "值不能为空")
    if "\n" in value or "\r" in value:
        raise VaultError("bad_params", "值不能包含换行；多行内容请先转成单行")
    if len(value) > REF_VALUE_MAX_LEN:
        raise VaultError("bad_params",
                         f"值过长（上限 {REF_VALUE_MAX_LEN} 字符，当前 {len(value)}）")
    return value


def _parse_table(blob: str) -> tuple[dict[str, str], dict]:
    """代码表明文 → (values, meta)；表内重名拒绝（结构性错误，防静默覆盖）.

    值按第一个 `=` 切分后原样保留——不 strip、不去引号（sops 对 dotenv 值逐字节
    原样，应用层再 strip 会悄悄改掉存进去的值）。坏的 `__meta__` 行不致命：
    向 stderr 告警、meta 置空，值照常读出（元数据可丢，真值不能丢）。
    """
    values: dict[str, str] = {}
    meta: dict = {}
    seen: set[str] = set()
    for line in blob.splitlines():
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if not k:
            continue
        if k in seen:
            raise VaultError("crypto", f"代码表有重名条目: {k}")
        seen.add(k)
        if k == META_KEY:
            try:
                loaded = json.loads(v)
            except ValueError:
                loaded = None
            if not isinstance(loaded, dict):
                print("[vault] 代码表元数据行 __meta__ 不是合法 JSON 对象"
                      "（已忽略元数据，条目值不受影响）", file=sys.stderr, flush=True)
                continue
            meta = loaded
            continue
        values[k] = v
    return values, meta


def build_table_text(values: dict[str, str], meta: dict | None = None) -> str:
    """values＋meta → dotenv 明文（名字=value 每行一条；元数据走 __meta__ JSON 行）."""
    lines = [f"{k}={values[k]}" for k in values]
    if meta:
        lines.append(f"{META_KEY}={json.dumps(meta, ensure_ascii=False, sort_keys=True)}")
    return "\n".join(lines) + "\n"


def load_refs(private_key: str, path: Path | None = None, *,
              sops_bin: str | None = None) -> tuple[dict[str, str], dict]:
    """解密代码表 → (values, meta)；表内重名／元数据坏一律 VaultError."""
    cp = path or VAULT_SOPS_PATH
    return _parse_table(open_secret(private_key, cp, sops_bin=sops_bin))


def save_refs(pub: str, values: dict[str, str], meta: dict | None = None, *,
              path: Path | None = None, sops_bin: str | None = None) -> None:
    """整表重新加密落盘（0600）：先写临时文件再原子替换；名字与值全部过校验.

    建库与每次增删改后都整表重写——代码表永远只有这一个现役密文文件。
    值在这里再校验一遍（防御纵深）：换行值进了 dotenv 就等于注入新条目。
    """
    for k in values:
        validate_ref_name(k)
        validate_ref_value(values[k])
    text = build_table_text(values, meta)
    final = path or VAULT_SOPS_PATH
    bin_ = sops_bin or SOPS_BIN
    final.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="vault-refs-", suffix=".sops.tmp",
                               dir=str(final.parent))
    os.close(fd)
    tmp_p = Path(tmp)
    try:
        seal_secret(pub, text, out_path=tmp_p, sops_bin=bin_)
        os.chmod(tmp_p, 0o600)
        os.replace(tmp_p, final)
    except BaseException:
        try:
            tmp_p.unlink()
        except OSError:
            pass
        raise
    try:
        os.chmod(final, 0o600)
    except OSError:
        pass


def _archive_legacy_cipher(old: Path) -> None:
    """旧密文改名归档（feishu.env.sops → .migrated，重复迁移时覆盖）；0600."""
    dst = old.with_name(old.name + LEGACY_ARCHIVE_SUFFIX)
    os.replace(old, dst)
    try:
        os.chmod(dst, 0o600)
    except OSError:
        pass


def migrate_legacy(private_key: str, pub: str, *, sops_bin: str | None = None,
                   base_dir: Path | None = None) -> bool:
    """旧 `feishu.env.sops` 自动迁入代码表 `vault.sops`（一次性、幂等）。返回是否迁移.

    前置：调用方已解锁（private_key 已在内存）。步骤：解旧文件取 FEISHU_* 两行 →
    以内置名字写入代码表 → 校验新表可解且两条齐全 → 旧文件改名 `.migrated` 归档
    （保留作回退）。任一步失败：清掉半程新表，旧文件原样保留，抛 VaultError。
    已有 `vault.sops` 而旧文件残留时：只归档、不重写新表（幂等收尾），返回 False。
    """
    d = base_dir or SECRETS_DIR
    old = d / "feishu.env.sops"
    new = d / "vault.sops"
    if not old.is_file():
        return False
    if new.is_file():
        _archive_legacy_cipher(old)
        return False
    creds = _parse_table(open_secret(private_key, old, sops_bin=sops_bin))[0]
    app_id = creds.get("FEISHU_APP_ID", "")
    app_secret = creds.get("FEISHU_APP_SECRET", "")
    if not app_id or not app_secret:
        raise VaultError("crypto", "旧密文里缺 FEISHU_APP_ID／FEISHU_APP_SECRET，未迁移")
    now = _now_iso()
    values = {BUILTIN_REFS[0]: app_id, BUILTIN_REFS[1]: app_secret}
    meta = {
        BUILTIN_REFS[0]: {"builtin": True, "note": "飞书 App ID", "added_at": now},
        BUILTIN_REFS[1]: {"builtin": True, "note": "飞书 App Secret", "added_at": now},
    }
    try:
        save_refs(pub, values, meta, path=new, sops_bin=sops_bin)
        chk, _meta = load_refs(private_key, new, sops_bin=sops_bin)
        if not chk.get(BUILTIN_REFS[0]) or not chk.get(BUILTIN_REFS[1]):
            raise VaultError("crypto", "迁移校验失败：新代码表两条内置条目不齐")
    except VaultError:
        try:
            new.unlink()
        except FileNotFoundError:
            pass
        raise
    _archive_legacy_cipher(old)
    return True
