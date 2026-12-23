#!/usr/bin/env python3
"""v0.28.0 单测：开发镜像从依赖底包出发（DEPS-2a 班，2026-12-16；J 定「测和装要统一」）.

钉四组（标准库 unittest；不起容器、不跑 docker——真建镜像、全量清单比对归当班工单的实跑步骤）：
① 仓库根 Dockerfile 只管「底包＋源码」：FROM 的是构建脚本传进来的 DEPS_BASE（不写死默认值）；指令里不再装
   任何依赖（没有 apt-get、pip install、sops 下载、python 基底）；源码拷贝段与启动配置原样都在；
   工作目录与环境变量这两条跟着依赖段住到了 Dockerfile.deps 里；
② 开发镜像的唯一构建入口 scripts/build_dev_image.sh：读 deps/BASE、建前建后各过一次依赖闸、
   构建期不联网、不带代理；
③ 两处旧入口改走：scripts/up.sh 不再自己 docker build、不再带代理；scripts/build_product.sh 建前建后
   各过一次依赖闸、基底不在时用构建入口建（不再提示去跑 up.sh）、基底比源码旧被拦时自己重建（DEPS-3a）；
④ 四个钉着依赖段的旧单测改指 Dockerfile.deps（依赖段搬走后，钉要钉在依赖段所在的文件上）.

跑法（容器内或宿主）：python3 -I -B tests/test_deps_split.py
"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _effective(text: str) -> list:
    """算数的行：去掉空行与注释（# 开头），去行尾空白."""
    return [ln.rstrip() for ln in text.splitlines()
            if ln.strip() and not ln.lstrip().startswith("#")]


DOCKERFILE = _read("Dockerfile")
EFFECTIVE = _effective(DOCKERFILE)
BODY = "\n".join(EFFECTIVE)


class TestDockerfileSplit(unittest.TestCase):
    """① Dockerfile＝依赖底包＋源码."""

    def test_base_is_passed_in(self):
        froms = [ln for ln in EFFECTIVE if ln.startswith("FROM ")]
        self.assertEqual(froms, ["FROM ${DEPS_BASE}"], "开发镜像只许从构建脚本传进来的 DEPS_BASE 出发")
        self.assertIn("ARG DEPS_BASE", EFFECTIVE, "要有 ARG DEPS_BASE")
        self.assertNotIn("DEPS_BASE=", BODY, "DEPS_BASE 不写默认值——底包只认 deps/BASE 一处")

    def test_no_dependency_install(self):
        for absent in ("apt-get", "pip install", "requirements.txt", "curl ",
                       "python:3.12-slim", "sops", "age-keygen"):
            self.assertNotIn(absent, BODY, f"Dockerfile 的指令里不该再有 {absent}（依赖段在 Dockerfile.deps）")

    def test_source_copy_set_unchanged(self):
        copies = [ln.split()[1] for ln in EFFECTIVE if ln.startswith("COPY ")]
        self.assertEqual(copies, [
            "backend", "sandbox", "packs", "frontend", "scripts", "bin",
            "tao-agent/target-musl/x86_64-unknown-linux-musl/release/tao-agent", "tao-skills/",
        ], "源码拷贝段应与拆分前相同（八个 COPY，顺序不变）")

    def test_runtime_config_unchanged(self):
        for needle in ('ENV PATH="/app/bin:$PATH"', "EXPOSE 8410",
                       'CMD ["bash", "/app/scripts/entrypoint.sh"]',
                       "RUN chmod +x /app/scripts/*.sh /app/bin/*",
                       "RUN ln -s tao-agent /usr/local/bin/tao-msg"):
            self.assertIn(needle, EFFECTIVE, f"Dockerfile 应有：{needle}")

    def test_workdir_and_env_live_in_deps_dockerfile(self):
        deps_body = "\n".join(_effective(_read("Dockerfile.deps")))
        for needle in ("WORKDIR /app", "ENV PYTHONUNBUFFERED=1", "PIP_NO_CACHE_DIR=1", "TZ=Asia/Shanghai"):
            self.assertIn(needle, deps_body, f"工作目录与环境变量跟着依赖段住在 Dockerfile.deps：缺 {needle}")

    def test_no_proxy(self):
        self.assertNotIn("proxy", DOCKERFILE.lower(), "开发镜像的构建不带代理参数")


class TestBuildDevEntry(unittest.TestCase):
    """② 唯一构建入口 scripts/build_dev_image.sh."""

    def setUp(self):
        self.script = _read("scripts/build_dev_image.sh")

    def test_reads_base_and_gates_twice(self):
        self.assertIn('deps_gate.py" current', self.script, "底包镜像名从 deps/BASE 读（deps_gate.py current）")
        self.assertGreaterEqual(self.script.count('deps_gate.py" check'), 2, "建前（底包）、建后（成品）各过一次依赖闸")

    def test_build_offline_without_proxy(self):
        for needle in ("--network none", '--build-arg "DEPS_BASE=',
                       '-f "$APP_DIR/Dockerfile"', "--no-cache"):
            self.assertIn(needle, self.script, f"构建入口应有：{needle}")
        for absent in ("http_proxy", "https_proxy", "--network host", "apt-get", "pip install"):
            self.assertNotIn(absent, self.script, f"构建入口不该出现 {absent}（源码层不联网、不装依赖）")


class TestOldEntriesRewired(unittest.TestCase):
    """③ 两处旧入口改走."""

    def test_up_sh_uses_entry(self):
        up = _read("scripts/up.sh")
        self.assertIn('scripts/build_dev_image.sh" "$IMAGE"', up, "up.sh 建镜像应走 scripts/build_dev_image.sh")
        for absent in ("docker build", "http_proxy", "https_proxy", "PROXY_ARGS"):
            self.assertNotIn(absent, up, f"up.sh 不该再出现 {absent}——构建只归构建入口")

    def test_build_product_sh_gates_and_uses_entry(self):
        bp = _read("scripts/build_product.sh")
        self.assertGreaterEqual(bp.count('deps_gate.py" check'), 2, "建前（基底）、建后（成品）各过一次依赖闸")
        self.assertIn('scripts/build_dev_image.sh" "$BASE_IMAGE"', bp, "基底不在时应由构建入口建")
        self.assertNotIn("bash scripts/up.sh", bp, "不再提示去跑 up.sh（那一跑会删开发容器、重写凭据文件）")
        self.assertIn("docker build", bp, "产品镜像那一步仍由本脚本自己 build")


    def test_build_product_sh_rebuilds_stale_base_itself(self):
        """基底比源码旧被拦：自己先普通重建、仍被拦再强制重建，各只一次（DEPS-3a，2026-12-16）."""
        bp = _read("scripts/build_product.sh")
        plain = 'scripts/build_dev_image.sh" "$BASE_IMAGE"'
        forced = plain + " --no-cache"
        self.assertEqual(bp.count(plain), 3, "基底不在时建一次；被拦后普通重建一次、强制重建一次")
        self.assertEqual(bp.count(forced), 1, "强制重建只做一次")
        self.assertEqual(bp.count("stale_check"), 4, "定义一次、查三次：首查、普通重建后、强制重建后")
        first_stale = bp.index('product_assets.py" stale-check')
        plain_retry = bp.index(plain, bp.index(plain) + 1)      # 第二次出现＝被拦后的普通重建
        self.assertLess(first_stale, plain_retry, "先查、被拦才重建")
        self.assertLess(plain_retry, bp.index(forced), "普通重建后仍被拦才强制重建")
        self.assertLess(bp.index(forced), bp.index("[product] FAIL: 强制重建后基底仍比源码旧"), "强制重建后仍被拦才停")
        self.assertNotIn("先重建基底：bash scripts/build_dev_image.sh", bp, "不再让使用者手敲")



class TestOldPinsRepointed(unittest.TestCase):
    """④ 四个旧单测的钉改指 Dockerfile.deps."""

    FILES = ("tests/test_v0170.py", "tests/test_v0190.py", "tests/test_v0200.py", "tests/test_v0221.py")

    def test_pins_read_the_deps_dockerfile(self):
        for rel in self.FILES:
            src = _read(rel)
            self.assertIn('ROOT / "Dockerfile.deps"', src, f"{rel} 应读 Dockerfile.deps（系统包段在那里）")
            self.assertNotIn('ROOT / "Dockerfile")', src,
                             f"{rel} 还在读根 Dockerfile——依赖段已搬走，钉在那里会钉空")


if __name__ == "__main__":
    unittest.main(verbosity=2)
