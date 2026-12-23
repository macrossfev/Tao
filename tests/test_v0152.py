#!/usr/bin/env python3
"""v0.15.2 单测：「待登记」接口（README 27.3 GET /api/vault/pending）
＋wiki 规程出厂文件版本化落盘（entrypoint 出厂逻辑，README 27.6）.

纪律（同 test_vault_redact.py）：
- 全部文件操作在临时目录，绝不碰真实 /share/llmwiki、真实保险箱、真实审计（哨兵守护）；
- REST 级直接调 FastAPI 路由函数（无 HTTP、audit 打桩、零真实审计写）；
- 规程出厂逻辑从 scripts/entrypoint.sh 真源抽取 heredoc 后按真实调用姿势跑——
  容器重建时出厂迁移跑的就是这份代码，测试不另写一份逻辑。

跑法（容器内或宿主）：python3 tests/test_v0152.py   （标准库 unittest）
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("APP_DIR", str(ROOT))

# ---------------------------------------------------------------- 真实 /share 哨兵
# 本项目的 share 区（容器里就是 /share，宿主上是仓库内的 share/）——测试全程不许碰。
_REAL_WIKI = ROOT / "share" / "llmwiki"


def _share_snapshot() -> "dict[str, str] | None":
    if not _REAL_WIKI.is_dir():
        return None
    snap: dict[str, str] = {}
    for p in sorted(_REAL_WIKI.rglob("*")):
        try:
            rel = str(p.relative_to(_REAL_WIKI))
        except ValueError:
            continue
        try:
            st = p.stat()
            snap[rel] = f"file:{st.st_size}:{st.st_mtime_ns}"
        except OSError:
            snap[rel] = "unreadable"
    return snap


_SHARE_SNAPSHOT: "dict[str, str] | None" = None


def setUpModule() -> None:
    global _SHARE_SNAPSHOT
    _SHARE_SNAPSHOT = _share_snapshot()


def tearDownModule() -> None:
    if _SHARE_SNAPSHOT is None:
        return
    after = _share_snapshot()
    if after != _SHARE_SNAPSHOT:
        changed = sorted(set(after.items()) ^ set((_SHARE_SNAPSHOT or {}).items()))
        raise AssertionError(f"测试运行改变了真实 { _REAL_WIKI }/（红线）：{changed[:6]}")


ENTRYPOINT = ROOT / "scripts" / "entrypoint.sh"


def _extract_heredoc(begin: str, end: str) -> str:
    """从 entrypoint.sh 抽出一段 heredoc 正文（含结尾换行，与 cat 写盘内容逐字一致）."""
    text = ENTRYPOINT.read_text(encoding="utf-8")
    m = re.search(re.escape(begin) + r"\n(.*?)\n" + re.escape(end) + r"(?:\n|$)", text, re.S)
    if not m:
        raise AssertionError(f"entrypoint.sh 里找不到 heredoc：{begin}")
    return m.group(1) + "\n"


# ---------------------------------------------------------------- GET /api/vault/pending
class TestVaultPending(unittest.TestCase):
    """27.3：未登记代码列出、已登记不列、未解锁只报 auto_、响应零真值."""

    def setUp(self):
        from backend import main as studio_main   # noqa: PLC0415
        self.m = studio_main
        self.tmp = Path(tempfile.mkdtemp(prefix="vault_pending_"))
        self.saved_git = studio_main.gs.GIT_ROOT
        self.saved_audit = studio_main.audit
        self.saved_refs = studio_main.sec.refs_list
        studio_main.gs.GIT_ROOT = self.tmp
        studio_main.audit = lambda *a, **k: None
        self.addCleanup(self._restore)

    def _restore(self):
        (self.m.gs.GIT_ROOT, self.m.audit, self.m.sec.refs_list) = (
            self.saved_git, self.saved_audit, self.saved_refs)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _wiki(self, files: dict) -> None:
        base = self.tmp / "llmwiki"
        for rel, text in files.items():
            p = base / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")

    def _unlock_refs(self):
        self.m.sec.refs_list = lambda: [
            {"name": "feishu_app_secret", "has_value": True, "added_at": "",
             "note": "", "builtin": True},
            {"name": "zz_top", "has_value": True, "added_at": "", "note": "",
             "builtin": False},
        ]

    def test_unregistered_listed_registered_not(self):
        self._wiki({
            "raw/a.md": "见 {{vault:auto_ab12cd34}} 与 {{vault:feishu_app_secret}}。\n",
            "notes/b.md": "另一处 {{vault:auto_ab12cd34}} 在第一行\n{{vault:zz_top}} 已登记不列\n",
            "_meta/c.md": "还有 {{vault:never_seen}} 没登记\n",
        })
        self._unlock_refs()
        r = self.m.api_vault_pending()
        names = [it["name"] for it in r["items"]]
        self.assertEqual(r["total"], len(r["items"]))
        self.assertIn("auto_ab12cd34", names)
        self.assertIn("never_seen", names)
        self.assertNotIn("feishu_app_secret", names, "已登记的不列")
        self.assertNotIn("zz_top", names, "已登记的不列")
        # 文件与行号齐
        first = r["items"][0]
        self.assertTrue(str(first["path"]).endswith(".md"))
        self.assertGreaterEqual(first["line"], 1)

    def test_locked_only_auto_listed(self):
        self._wiki({
            "raw/a.md": "{{vault:auto_ab12cd34}} 和 {{vault:feishu_app_secret}} "
                        "还有 {{vault:custom_code}}\n",
        })
        def _locked():
            raise self.m.sec.SecretsError("locked", "保险箱未解锁")
        self.m.sec.refs_list = _locked
        r = self.m.api_vault_pending()
        names = [it["name"] for it in r["items"]]
        self.assertEqual(names, ["auto_ab12cd34"], "未解锁时只报 auto_ 开头的代码")

    def test_unconfigured_only_auto_listed(self):
        self._wiki({"raw/a.md": "{{vault:auto_ab12cd34}} 和 {{vault:custom_code}}\n"})
        def _unconf():
            raise self.m.sec.SecretsError("unconfigured", "保险箱未配置")
        self.m.sec.refs_list = _unconf
        r = self.m.api_vault_pending()
        names = [it["name"] for it in r["items"]]
        self.assertEqual(names, ["auto_ab12cd34"])

    def test_crypto_error_mapped_explicitly_never_401(self):
        """拿不到代码表且状态不在降级白名单 → 走显式错误码映射表；401 只留给门禁."""
        self._wiki({"raw/a.md": "{{vault:auto_ab12cd34}}\n"})
        def _boom():
            raise self.m.sec.SecretsError("crypto", "解不开（测试桩）")
        self.m.sec.refs_list = _boom
        with self.assertRaises(self.m.HTTPException) as cm:
            self.m.api_vault_pending()
        self.assertNotEqual(cm.exception.status_code, 401)
        self.assertEqual(cm.exception.status_code, self.m._REDACT_ERR_CODE["crypto"])

    def test_response_carries_no_value_field(self):
        """响应只有 path／line／name，结构上就不存在真值字段."""
        self._wiki({"raw/a.md": "{{vault:auto_ab12cd34}}\n"})
        self._unlock_refs()
        r = self.m.api_vault_pending()
        self.assertTrue(r["items"])
        for it in r["items"]:
            self.assertEqual(set(it.keys()), {"path", "line", "name"})
        blob = json.dumps(r, ensure_ascii=False)
        self.assertNotIn("value", blob)

    def test_empty_wiki_zero_pending(self):
        self._wiki({})
        self._unlock_refs()
        r = self.m.api_vault_pending()
        self.assertEqual(r["total"], 0)
        self.assertEqual(r["items"], [])


# ---------------------------------------------------------------- 规程出厂文件版本化落盘
class TestFactoryProcedureFiles(unittest.TestCase):
    """entrypoint 出厂逻辑（抽取真源 heredoc 原样跑）：旧版迁移、主人段落保留、幂等."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="factory_"))
        self.ensure = self.tmp / "studio_factory_ensure.py"
        self.ensure.write_text(_extract_heredoc(
            "cat > /tmp/studio_factory_ensure.py <<'PYEOF_FACTORY'", "PYEOF_FACTORY"),
            encoding="utf-8")
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    # 出厂块与旧版锚（都从 entrypoint.sh 真源抽，改了 heredoc 测试自动跟着变）
    CRED_V2 = _extract_heredoc(
        "cat > /tmp/factory-sop-凭据-v2.md <<'EOF_FACTORY_CRED_V2'", "EOF_FACTORY_CRED_V2")
    CRED_LEGACY = _extract_heredoc(
        "cat > /tmp/factory-sop-凭据-legacy.md <<'EOF_FACTORY_CRED_OLD'", "EOF_FACTORY_CRED_OLD")
    IN_V2 = _extract_heredoc(
        "cat > /tmp/factory-sop-收录-v2.md <<'EOF_FACTORY_IN_V2'", "EOF_FACTORY_IN_V2")
    IN_LEGACY1 = _extract_heredoc(
        "cat > /tmp/factory-sop-收录-legacy1.md <<'EOF_FACTORY_IN_OLD1'", "EOF_FACTORY_IN_OLD1")
    IN_LEGACY2 = _extract_heredoc(
        "cat > /tmp/factory-sop-收录-legacy2.md <<'EOF_FACTORY_IN_OLD2'", "EOF_FACTORY_IN_OLD2")

    def _ensure(self, target: Path, name: str, *legacies: str) -> str:
        block = self.tmp / "block.md"
        block.write_text({"sop-凭据": self.CRED_V2, "sop-收录": self.IN_V2}[name],
                         encoding="utf-8")
        legacy_files = []
        for i, lt in enumerate(legacies):
            lp = self.tmp / f"legacy{i}.md"
            lp.write_text(lt, encoding="utf-8")
            legacy_files.append(str(lp))
        p = subprocess.run(
            [sys.executable, str(self.ensure), str(target), name, "2",
             str(block), *legacy_files],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        return p.stdout

    def test_cred_legacy_whole_file_migrated(self):
        """旧版凭据规程整页（出厂自有）→ v2 代码表版四条."""
        t = self.tmp / "sop-凭据.md"
        t.write_text(self.CRED_LEGACY, encoding="utf-8")
        self._ensure(t, "sop-凭据", self.CRED_LEGACY)
        out = t.read_text(encoding="utf-8")
        self.assertIn("<!-- studio-factory: sop-凭据 v=2 -->", out)
        self.assertIn("{{vault:名字}}", out)                 # ① 只写代码
        self.assertIn("密钥库", out)                          # ② 主人面板登记
        self.assertIn("vault resolve", out)                   # ③ 取用
        self.assertIn("commit.sh", out)                       # ④ 自动替换
        self.assertIn("每月一次", out)
        self.assertNotIn("feishu.env.sops", out, "旧口径（sops 文件指针）应被换掉")
        self.assertNotIn("搜密钥特征词", out)
        self.assertTrue(out.endswith("<!-- studio-factory-end -->\n"))

    def test_cred_legacy_with_master_paragraph_kept(self):
        """旧版文件里主人自己加的段落：迁移后保留."""
        t = self.tmp / "sop-凭据.md"
        t.write_text(self.CRED_LEGACY + "\n主人自己加的段落：另记一点事。\n",
                     encoding="utf-8")
        self._ensure(t, "sop-凭据", self.CRED_LEGACY)
        out = t.read_text(encoding="utf-8")
        self.assertIn("<!-- studio-factory: sop-凭据 v=2 -->", out)
        self.assertIn("主人自己加的段落：另记一点事。", out)

    def test_lower_version_block_upgraded_keeps_outside(self):
        """已有 v1 块 → 只换块升级到 v2，块外（主人）内容保留."""
        t = self.tmp / "sop-凭据.md"
        t.write_text("头部主人内容\n<!-- studio-factory: sop-凭据 v=1 -->\n"
                     "旧内容 v1\n<!-- studio-factory-end -->\n尾部主人内容\n",
                     encoding="utf-8")
        self._ensure(t, "sop-凭据")
        out = t.read_text(encoding="utf-8")
        self.assertIn("<!-- studio-factory: sop-凭据 v=2 -->", out)
        self.assertNotIn("旧内容 v1", out)
        self.assertIn("头部主人内容", out)
        self.assertIn("尾部主人内容", out)

    def test_idempotent_second_run_unchanged(self):
        """同一文件跑两遍出厂逻辑：第二遍内容逐字不变."""
        t = self.tmp / "sop-凭据.md"
        t.write_text(self.CRED_LEGACY, encoding="utf-8")
        self._ensure(t, "sop-凭据", self.CRED_LEGACY)
        first = t.read_bytes()
        out = self._ensure(t, "sop-凭据", self.CRED_LEGACY)
        self.assertEqual(t.read_bytes(), first)
        self.assertEqual(out.strip(), "")  # 第二遍静默（无更新输出）

    def test_master_file_without_any_marker_untouched(self):
        """无标记、锚文本也不命中 → 视为主人自有内容，原样不动."""
        t = self.tmp / "sop-凭据.md"
        content = "主人手写的规程，没有任何出厂标记。\n"
        t.write_text(content, encoding="utf-8")
        self._ensure(t, "sop-凭据", self.CRED_LEGACY)
        self.assertEqual(t.read_text(encoding="utf-8"), content)

    def test_missing_file_gets_block(self):
        """文件不存在 → 直接写入出厂块."""
        t = self.tmp / "sub" / "sop-凭据.md"
        self._ensure(t, "sop-凭据")
        out = t.read_text(encoding="utf-8")
        self.assertTrue(out.startswith("<!-- studio-factory: sop-凭据 v=2 -->\n"))

    def test_in_collection_patch_replaced_master_kept(self):
        """收录规程：v0.13 增补段（出厂自有）换成 v2 口径块，主人段落保留."""
        t = self.tmp / "sop-收录.md"
        t.write_text("# 入库闸规程\n\n三问……\n\n" + self.IN_LEGACY1 + "\n主人加的收尾段\n",
                     encoding="utf-8")
        self._ensure(t, "sop-收录", self.IN_LEGACY1, self.IN_LEGACY2)
        out = t.read_text(encoding="utf-8")
        self.assertIn("<!-- studio-factory: sop-收录 v=2 -->", out)
        self.assertIn("入库自动替换", out)
        self.assertIn("不确定名字就留空", out)
        self.assertNotIn("落条目前搜密钥特征词", out, "旧口径段应被换掉")
        self.assertNotIn("AGE-SECRET-KEY", out)
        self.assertIn("主人加的收尾段", out)
        self.assertIn("# 入库闸规程", out)

    def test_in_collection_old_base_clause_replaced(self):
        """收录规程旧底稿形态（无增补段、句在正文中）→ 同口径句换成 v2 块."""
        t = self.tmp / "sop-收录.md"
        t.write_text("# 入库闸规程\n- 脱敏红线：不写口令、令牌、密钥、内网地址、"
                     "账号与真实人名；" + self.IN_LEGACY2 + "\n",
                     encoding="utf-8")
        self._ensure(t, "sop-收录", self.IN_LEGACY1, self.IN_LEGACY2)
        out = t.read_text(encoding="utf-8")
        self.assertIn("<!-- studio-factory: sop-收录 v=2 -->", out)
        self.assertNotIn("AGE-SECRET-KEY", out)

    def test_entrypoint_fresh_base_embeds_version_block(self):
        """新装底稿（收录 base heredoc）内嵌 v2 块：新文件自带版本标记."""
        base = _extract_heredoc(
            'cat > "$LLWIKI/_meta/sop-收录.md" <<\'EOF_LLWIKI_IN\'', "EOF_LLWIKI_IN")
        self.assertIn("<!-- studio-factory: sop-收录 v=2 -->", base)
        self.assertIn("{{vault:名字}}", base)
        self.assertNotIn("AGE-SECRET-KEY", base, "新底稿不再带旧「搜密钥特征」口径")

    def test_factory_docs_never_carry_resolvable_code(self):
        """出厂块里的 {{vault:名字}} 是中文占位，不会被代码扫描器当未登记代码命中."""
        pending_rx = re.compile(r"\{\{vault:([A-Za-z0-9_]+)\}\}")
        for blob in (self.CRED_V2, self.IN_V2):
            self.assertIsNone(pending_rx.search(blob), blob[:80])


if __name__ == "__main__":
    unittest.main(verbosity=2)
