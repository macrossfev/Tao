#!/usr/bin/env python3
"""v0.16.0 单测：版本单一真源＋产品资产暂存（scripts/product_assets.py）
＋产品启动脚本 DRY_RUN（scripts/run_product.sh）＋引擎自更新关闭（README 二十八）.

纪律（同 test_v0152.py）：
- 全部文件操作在临时目录，绝不碰真实 /share/llmwiki、真实保险箱、真实审计（哨兵守护）；
- 暂存脚本用假资产根（PRODUCT_ASSET_ROOT／PRODUCT_INSTALLERS_DIR 指临时目录）；
- run_product.sh 只跑 DRY_RUN=1（只打印 docker 命令、不执行）。

跑法（容器内或宿主）：python3 tests/test_v0160.py   （标准库 unittest）
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("APP_DIR", str(ROOT))

# ---------------------------------------------------------------- 真实 /share 哨兵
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


def _run_stage(fake_root: Path, context: Path, installers_dir: str | None = None, tao: bool = False):
    env = dict(os.environ)
    env["PRODUCT_ASSET_ROOT"] = str(fake_root)
    if installers_dir is not None:
        env["PRODUCT_INSTALLERS_DIR"] = installers_dir
    else:
        env.pop("PRODUCT_INSTALLERS_DIR", None)
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "product_assets.py"),
         "stage", "--context", str(context)] + (["--tao"] if tao else []),
        capture_output=True, text=True, timeout=120, env=env,
    )


def _make_fake_root(base: Path, *, skills_extra: dict[str, bytes] | None = None) -> Path:
    """造一套假资产根（PRODUCT_ASSET_ROOT 布局），返回根路径."""
    (base / "engine").mkdir(parents=True)
    (base / "engine" / "ucc-glm53flash").write_bytes(b"#!/bin/sh\nfake-engine\n")
    (base / "engine" / "tao-agent").write_bytes(b"#!/bin/sh\nfake-tao-agent\n")
    tao_skills = base / "tao-skills"
    tao_skills.mkdir(parents=True)
    (tao_skills / "captain").mkdir()
    (tao_skills / "captain" / "SKILL.md").write_text("captain\n", encoding="utf-8")
    (base / "herdr").mkdir()
    (base / "herdr" / "herdr.real").write_bytes(b"fake-herdr")

    skills = base / "ucc-ro" / "skills"
    (skills / "alpha").mkdir(parents=True)
    (skills / "alpha" / "SKILL.md").write_text("alpha\n", encoding="utf-8")
    os.symlink("./alpha", skills / "link-to-alpha")          # 软链：原样保留
    pyc = skills / "__pycache__"                              # 必须被跳过
    (pyc).mkdir()
    (pyc / "x.pyc").write_bytes(b"\x00pyc")
    (skills / "beta.pyc").write_bytes(b"\x00pyc")
    for name, data in (skills_extra or {}).items():
        (skills / name).write_bytes(data)

    agents = base / "ucc-ro" / "agents"
    agents.mkdir(parents=True)
    (agents / "a1.md").write_text("agent\n", encoding="utf-8")
    cc = base / "ucc-ro" / "cc-continuity"
    cc.mkdir(parents=True)
    (cc / "c.md").write_text("continuity\n", encoding="utf-8")

    (base / "personality").mkdir(parents=True)
    (base / "personality" / "p1.md").write_text("p1\n", encoding="utf-8")
    (base / "personality" / "p2.md").write_text("p2\n", encoding="utf-8")
    (base / "ntd-avatars").mkdir(parents=True)
    (base / "ntd-avatars" / "av1.png").write_bytes(b"\x89PNG fake")

    inst = base / "installers"
    inst.mkdir(parents=True)
    payload = b"fake-installer-payload-0123456789"
    (inst / "pkg.bin").write_bytes(payload)
    (inst / "manifest.json").write_text(json.dumps([{
        "id": "pkg", "filename": "pkg.bin",
        "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest(),
    }]), encoding="utf-8")
    return base


class TestVersionSingleSource(unittest.TestCase):
    """① 三处版本相等：VERSION＝main.py 版本＝页面徽章，均 0.16.0."""

    def test_three_version_sources_equal(self):
        # v0.17（第 25 班）：本条只断言「三处相等」防版本漂移——具体数字的钉版断言
        # 归 tests/test_v0170.py（版本每班前进，硬编码数字每班必挂）。
        ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertEqual(len(ver.split()), 1, "VERSION 须单行无空格")
        main = (ROOT / "backend" / "main.py").read_text(encoding="utf-8")
        # RENAME-2a：version 改读 VERSION 文件（README 四十二.5）；title 钉对外显示名（RENAME-3a 改）
        m_fastapi = re.search(r'FastAPI\(title="Tao 工作台", version=APP_VERSION', main)
        m_appver = re.search(r'APP_VERSION\s*=\s*\(APP_DIR / "VERSION"\)\.read_text', main)
        m_health = re.search(r'"app_version":\s*"([^"]+)"', main)
        self.assertIsNotNone(m_fastapi)
        self.assertIsNotNone(m_appver, "main.py 缺 APP_VERSION=读 VERSION 的定义行")
        self.assertIsNotNone(m_health)
        badge = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
        m_badge = re.search(r'🛡 沙箱隔离 v([0-9.]+)', badge)
        self.assertIsNotNone(m_badge)
        self.assertEqual({ver, m_health.group(1), m_badge.group(1)},
                         {ver}, "三处版本（VERSION／main.py health／徽章）必须相等；接口自述版本走 APP_VERSION＝VERSION")


class TestProductAssetsStage(unittest.TestCase):
    """②③④⑤ scripts/product_assets.py stage：白名单、软链、跳过 pyc、安装包校验."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_stage_fake_root_context_shape(self):
        """② 假资产根暂存：顶层 11 项（tao-agent 在 engine/ 内）、ucc-ro 三目录、软链保留、pyc 不进、build-info 10 条."""
        fake = _make_fake_root(self.base / "assets")
        context = self.base / "ctx"
        r = _run_stage(fake, context)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        top = sorted(p.name for p in context.iterdir())
        # RENAME-2a：暂存补 VERSION（backend 读版本用，README 四十二.5）
        # RENAME-3c：暂存补 product.json（/api/health 指纹与 wsl_start.sh 探针读）
        self.assertEqual(top, ["Dockerfile.product", "VERSION", "build-info.json", "engine",
                               "herdr", "installers", "ntd-avatars", "personality",
                               "product.json", "tao-skills", "ucc-ro"], f"上下文顶层应为 11 项：{top}")
        self.assertEqual(sorted(p.name for p in (context / "ucc-ro").iterdir()),
                         ["agents", "cc-continuity", "skills"])
        link = context / "ucc-ro" / "skills" / "link-to-alpha"
        self.assertTrue(link.is_symlink(), "软链必须仍是软链")
        self.assertEqual(os.readlink(link), "./alpha", "软链指向必须不变")
        self.assertTrue((context / "ucc-ro" / "skills" / "alpha" / "SKILL.md").is_file())
        leftovers = [str(p) for p in context.rglob("__pycache__")] + \
                    [str(p) for p in context.rglob("*.pyc")]
        self.assertEqual(leftovers, [], f"__pycache__／*.pyc 不得进上下文：{leftovers}")
        info = json.loads((context / "build-info.json").read_text(encoding="utf-8"))
        # v0.17：build-info 的 version 应与仓库 VERSION 一致（数字钉版归 test_v0170）
        self.assertEqual(info["version"],
                         (ROOT / "VERSION").read_text(encoding="utf-8").strip())
        self.assertEqual(len(info["assets"]), 10, "build-info assets 应恰 10 条")
        names = [a["name"] for a in info["assets"]]
        self.assertEqual(names, ["engine", "tao-engine", "tao-skills", "herdr", "skills",
                                 "agents", "cc-continuity", "personality", "ntd-avatars",
                                 "installers"])
        self.assertTrue((context / "Dockerfile.product").is_file())
        self.assertIn("ARG BASE", (context / "Dockerfile.product").read_text(encoding="utf-8"))

    def test_stage_tao_flavor_drops_team_assets(self):
        """PKG-2（2026-12-17「原始状态包」）：stage --tao 是 Tao 纯净版——班子的五样不进上下文，
        顶层 8 项、build-info assets 恰 5 条；不带 --tao 的原版照旧十项（见上一条用例）."""
        fake = _make_fake_root(self.base / "assets")
        context = self.base / "ctx-tao"
        r = _run_stage(fake, context, tao=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        top = sorted(p.name for p in context.iterdir())
        self.assertEqual(top, ["Dockerfile.product", "VERSION", "build-info.json", "engine",
                               "herdr", "installers", "product.json", "tao-skills"],
                         f"Tao 纯净版上下文顶层应为 8 项（没有 ucc-ro／personality／ntd-avatars）：{top}")
        info = json.loads((context / "build-info.json").read_text(encoding="utf-8"))
        names = [a["name"] for a in info["assets"]]
        self.assertEqual(names, ["engine", "tao-engine", "tao-skills", "herdr", "installers"],
                         "Tao 纯净版 build-info assets 应恰是这 5 条")
        self.assertIn("5 项资产", r.stdout, "完成那一行应报 5 项资产")

    def test_stage_rejects_dotenv_in_assets(self):
        """③ 假 skills 里混入 .env → 退出码 3、报出该路径."""
        fake = _make_fake_root(self.base / "assets",
                               skills_extra={".env": b"SECRET=x\n"})
        context = self.base / "ctx"
        r = _run_stage(fake, context)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn(".env", r.stderr + r.stdout)

    def test_stage_skips_git_and_pytest_cache(self):
        """K1 补做①：假 skills 里的 .git 目录／.git 文件／.pytest_cache 都不进上下文、退出 0."""
        fake = _make_fake_root(self.base / "assets")
        skills = fake / "ucc-ro" / "skills"
        (skills / ".git").mkdir()
        (skills / ".git" / "config").write_text("[core]\n", encoding="utf-8")
        (skills / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (skills / "alpha" / ".git").write_text("gitdir: /elsewhere\n", encoding="utf-8")  # .git 文件
        (skills / ".pytest_cache").mkdir()
        (skills / ".pytest_cache" / "CACHEDIR.TAG").write_text("tag\n", encoding="utf-8")
        context = self.base / "ctx"
        r = _run_stage(fake, context)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        hits = [str(p) for p in context.rglob(".git")] + \
               [str(p) for p in context.rglob(".pytest_cache")]
        self.assertEqual(hits, [], f".git／.pytest_cache 不得进上下文：{hits}")
        self.assertTrue((context / "ucc-ro" / "skills" / "alpha" / "SKILL.md").is_file(),
                        "跳过规则不得误伤正常技能文件")

    def test_buildinfo_file_count_matches_context(self):
        """K1 补做②：build-info 里 skills 的 file_count＝上下文 ucc-ro/skills 实际条目数（文件＋软链）."""
        fake = _make_fake_root(self.base / "assets")
        context = self.base / "ctx"
        r = _run_stage(fake, context)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        info = json.loads((context / "build-info.json").read_text(encoding="utf-8"))
        skills_count = next(a["file_count"] for a in info["assets"] if a["name"] == "skills")

        def count_entries(root: Path) -> int:
            n = 0
            for cur, dirs, files in os.walk(root, followlinks=False):
                dirs[:] = [d for d in dirs if d not in {".git", ".pytest_cache", "__pycache__"}
                           and not d.endswith(".pyc")]
                n += len(files)
                n += sum(1 for d in dirs if os.path.islink(os.path.join(cur, d)))
            return n

        self.assertEqual(skills_count, count_entries(context / "ucc-ro" / "skills"),
                         "file_count 必须等于上下文里实际暂存条目数（文件＋软链）")

    def test_stage_installers_missing_binary(self):
        """④ 假安装包目录只有 manifest.json → 退出码 2、提示含 fetch_installers.sh."""
        fake = _make_fake_root(self.base / "assets")
        only_manifest = self.base / "inst-bare"
        only_manifest.mkdir()
        (only_manifest / "manifest.json").write_text(
            json.dumps([{"id": "pkg", "filename": "pkg.bin", "size": 3,
                         "sha256": "0" * 64}]), encoding="utf-8")
        context = self.base / "ctx"
        r = _run_stage(fake, context, installers_dir=str(only_manifest))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("fetch_installers.sh", r.stdout + r.stderr)

    def test_stage_installers_sha_mismatch(self):
        """⑤ 假安装包内容与 manifest.json 的 sha256 不符 → 退出码 4."""
        fake = _make_fake_root(self.base / "assets")
        bad = self.base / "inst-bad"
        bad.mkdir()
        (bad / "pkg.bin").write_bytes(b"tampered-content")
        (bad / "manifest.json").write_text(json.dumps([{
            "id": "pkg", "filename": "pkg.bin", "size": 16,
            "sha256": hashlib.sha256(b"tampered-content").hexdigest()[:-1] + "0",
        }]), encoding="utf-8")
        context = self.base / "ctx"
        r = _run_stage(fake, context, installers_dir=str(bad))
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)


class TestRunProductDryRun(unittest.TestCase):
    """⑥ DRY_RUN=1：只打印 docker 命令——4 个数据目标、两条硬化开关、网络形态."""

    def _dry(self, extra_env: dict[str, str]) -> str:
        env = dict(os.environ)
        env["DRY_RUN"] = "1"
        env.update(extra_env)
        r = subprocess.run(["bash", str(ROOT / "scripts" / "run_product.sh"), "up"],
                           capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def test_dry_run_up_port_and_host_forms(self):
        """⑥ DRY_RUN=1：port 形态含硬化开关＋产品默认不设登录口令＋4 个数据目标；host 形态 --network host、无 -p。"""
        out = self._dry({
            "STUDIO_ENV_FILE": "/tmp/fake.env",
            "STUDIO_SHARE": "/tmp/fake-share",
        })
        for needle in ("--cap-drop ALL", "no-new-privileges:true",
                       "-p 127.0.0.1:8410:8410", "--env-file /tmp/fake.env",
                       "-e STUDIO_AUTH_REQUIRED=0",
                       "/tmp/fake-share:/share"):
            self.assertIn(needle, out, f"DRY_RUN 输出缺 {needle!r}")
        targets = re.findall(r"-v \S+?:(\S+)", out)
        self.assertEqual(sorted(t for t in targets),
                         ["/app/data", "/app/runtime", "/app/workspace", "/share"],
                         f"-v 容器侧目标应为 4 个数据目标各一次：{targets}")

        out_host = self._dry({
            "STUDIO_ENV_FILE": "/tmp/fake.env",
            "STUDIO_SHARE": "/tmp/fake-share",
            "STUDIO_NETWORK": "host",
        })
        self.assertIn("--network host", out_host)
        self.assertNotIn("-p ", out_host, "host 网络形态不得有 -p 端口映射")
        for out_ in (out, out_host):
            for banned in ("--privileged", "/opt/ucc-ro", "/root/.local", "/usr/local/bin"):
                self.assertNotIn(banned, out_, f"DRY_RUN 输出不得含 {banned!r}")

    def test_dry_run_up_custom_host_port(self):
        """K2 补做③：STUDIO_PORT=9000 → 映射 -p 9000:8410（宿主侧可改、容器内固定 8410）."""
        out = self._dry({
            "STUDIO_ENV_FILE": "/tmp/fake.env",
            "STUDIO_SHARE": "/tmp/fake-share",
            "STUDIO_PORT": "9000",
        })
        self.assertIn("-p 127.0.0.1:9000:8410", out)
        self.assertNotIn("-p 9000:9000", out, "容器侧必须钉 8410，不得随 STUDIO_PORT 变")

    def test_dry_run_up_bind_host_empty_falls_back(self):
        """第 30 班：STUDIO_BIND_HOST 显式置空 → 回旧行为，发布到所有网卡 -p 8410:8410."""
        out = self._dry({
            "STUDIO_ENV_FILE": "/tmp/fake.env",
            "STUDIO_SHARE": "/tmp/fake-share",
            "STUDIO_BIND_HOST": "",
        })
        self.assertIn("-p 8410:8410", out)
        self.assertNotIn("-p 127.0.0.1:8410:8410", out, "置空即回旧行为，不得再钉回环")


class TestEntrypointAutoupdaterOff(unittest.TestCase):
    """⑦ scripts/entrypoint.sh 含 DISABLE_AUTOUPDATER=1（引擎版本由镜像钉死）."""

    def test_entrypoint_disables_autoupdater(self):
        ep = (ROOT / "scripts" / "entrypoint.sh").read_text(encoding="utf-8")
        self.assertIn("export DISABLE_AUTOUPDATER=1", ep)


if __name__ == "__main__":
    unittest.main()
