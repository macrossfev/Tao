#!/usr/bin/env python3
"""v0.28.0 单测：出包线走依赖闸（DEPS-2b 班，2026-12-16；J 定「测和装要统一」）.

钉三组（标准库 unittest；不起容器、不跑 docker——真建产品镜像、真导出、起一次性实例归当班工单的实跑步骤）：
① 纯净产品镜像的构建入口 scripts/build_product_tao.sh：先走 scripts/build_dev_image.sh 建开发镜像、
   查基底不比源码旧（被拦时自动强制重建一次再查，DEPS-3a）、暂存资产、按 Dockerfile.product.tao 构建
   （构建期不联网）、成品过依赖闸；
② 导出脚本 scripts/export_windows_wsl_tao.sh：导出前对要装进包的镜像过依赖闸，镜像不在时指到构建入口
   （不再留手敲的 docker build 命令）；标签可用 STUDIO_PRODUCT_IMAGE 覆盖（演练用）；组包那几步原样；
③ Dockerfile.product.tao：头注释指到构建入口、不再写手敲命令；指令段与定稿逐行相同——PKG-2 班（2026-12-17
   「原始状态包」）起不带班子的五样（共享技能库、子代理、cc-continuity、人格目录、ntd-avatars），构建入口暂存时带 --tao。

跑法（容器内或宿主）：python3 -I -B tests/test_deps_product_line.py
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


# 纯净 Tao 产品镜像的指令段——PKG-2 班（2026-12-17「原始状态包」）定稿：DEPS-2b 的 15 行去掉班子的五样
# COPY 行（共享技能库、子代理、cc-continuity、人格目录、ntd-avatars），剩这 10 行，一行都不许动
TAO_DOCKERFILE_INSTRUCTIONS = [
    "ARG BASE",
    "FROM ${BASE}",
    "COPY VERSION /app/VERSION",
    "COPY product.json /app/product.json",
    "ENV STUDIO_ENGINE=tao",
    "COPY --chmod=0755 engine/tao-agent /usr/local/bin/tao-agent",
    "RUN ln -sfn tao-agent /usr/local/bin/tao-msg",
    "COPY tao-skills/ /app/tao-skills/",
    "COPY --chmod=0755 herdr/herdr.real /usr/local/bin/herdr",
    "COPY build-info.json /app/BUILD_INFO.json",
]
# 班子的五样在原版镜像里的落点——纯净 Tao 版的指令段里不许再出现（出现就是把班子的东西又打进了包）
TEAM_ASSET_PATHS = ("/opt/ucc-ro", "cc-continuity", "/root/share/config/personality", "ntd-avatars")


class TestBuildProductTao(unittest.TestCase):
    """① 纯净产品镜像的构建入口."""

    def setUp(self):
        self.script = _read("scripts/build_product_tao.sh")

    def test_flow(self):
        for needle in ('build_dev_image.sh" "$DEV_TAG"',          # 开发镜像只从唯一入口建
                       'product_assets.py" stale-check',          # 基底比源码旧就拦
                       'product_assets.py" stage',                # 暂存资产
                       '-f "$APP_DIR/Dockerfile.product.tao"',    # 纯净版产品 Dockerfile
                       '--build-arg "BASE=${DEV_TAG}"',
                       'deps_gate.py" check "$PROD_TAG"'):        # 成品过依赖闸
            self.assertIn(needle, self.script, f"构建入口应有：{needle}")
        order = [self.script.index(k) for k in ('build_dev_image.sh" "$DEV_TAG"', 'product_assets.py" stale-check',
                                                'product_assets.py" stage', 'docker build --network none',
                                                'deps_gate.py" check "$PROD_TAG"')]
        self.assertEqual(order, sorted(order), "顺序应是：建开发镜像→查基底→暂存→build→过闸")

    def test_build_offline_without_proxy(self):
        self.assertIn("--network none", self.script, "产品镜像只拷资产，构建期不联网")
        for absent in ("http_proxy", "https_proxy", "--network host", "apt-get", "pip install"):
            self.assertNotIn(absent, self.script, f"构建入口不该出现 {absent}")


    def test_stage_uses_tao_flavor(self):
        """PKG-2（「原始状态包」）：纯净 Tao 版暂存资产带 --tao（不带班子的五样）——恰一次；不带 --tao 的暂存不许有."""
        self.assertEqual(self.script.count('product_assets.py" stage --context "$CONTEXT" --tao'), 1,
                         "构建入口暂存资产应恰一次带 --tao")
        self.assertNotIn('stage --context "$CONTEXT"\n', self.script, "不带 --tao 的暂存会把班子的五样带进纯净版")

    def test_stale_base_auto_force_rebuild_once(self):
        """基底比源码旧被拦：自动强制重建一次再查，不让使用者手敲（DEPS-3a，2026-12-16）."""
        forced = 'scripts/build_dev_image.sh" "$DEV_TAG" --no-cache'
        self.assertEqual(self.script.count(forced), 1, "强制重建只做一次")
        self.assertEqual(self.script.count("stale_check"), 3, "定义一次、查两次：首查、强制重建后")
        first_stale = self.script.index('product_assets.py" stale-check')
        self.assertLess(first_stale, self.script.index(forced), "先查、被拦才重建")
        self.assertLess(self.script.index(forced), self.script.index('product_assets.py" stage'), "重建后查过了才往下暂存")
        self.assertLess(self.script.index(forced), self.script.index("[product-tao] FAIL: 强制重建后基底仍比源码旧"), "强制重建后仍被拦才停")
        self.assertNotIn("就强制重建：bash scripts/build_dev_image.sh", self.script, "不再让使用者手敲")



class TestExportScript(unittest.TestCase):
    """② 导出脚本导出前过闸."""

    def setUp(self):
        self.script = _read("scripts/export_windows_wsl_tao.sh")

    def test_gate_before_export(self):
        self.assertIn('deps_gate.py" check "${IMAGE}"', self.script, "导出前要对要装进包的镜像过依赖闸")
        gate = self.script.index('deps_gate.py" check "${IMAGE}"')
        export = self.script.index('docker export "${CNAME}"')
        self.assertLess(gate, export, "闸要在导出 rootfs 之前")
        self.assertIn("build_product_tao.sh", self.script, "镜像不在时指到构建入口")
        self.assertIn("STUDIO_PRODUCT_IMAGE", self.script, "标签可覆盖（演练导出临时标签的镜像用）")

    def test_no_hand_typed_build(self):
        for absent in ("docker build --network host --build-arg BASE=", "--build-arg BASE=${PRODUCT_IMAGE_DEV}"):
            self.assertNotIn(absent, self.script, f"导出脚本不该再写手敲的构建命令：{absent}")

    def test_packaging_steps_untouched(self):
        for needle in ('docker export "${CNAME}" | gzip -1', "映射工作文件夹到桌面.bat", 'sha256sum "${ROOTFS_REL}" "prereq/${MSI_NAME}" "映射工作文件夹到桌面.bat"',
                       "使用说明.txt", "Docker Desktop Installer.exe"):
            self.assertIn(needle, self.script, f"组包步骤原样保留：{needle}")


class TestTaoDockerfile(unittest.TestCase):
    """③ Dockerfile.product.tao：头注释指到构建入口；指令段是定稿（不带班子的五样）."""

    def setUp(self):
        self.text = _read("Dockerfile.product.tao")

    def test_header_points_to_entry(self):
        self.assertIn("scripts/build_product_tao.sh", self.text, "头注释应指到构建入口")
        self.assertNotIn("docker build --network host", self.text, "头注释不再写手敲的构建命令")

    def test_instructions_unchanged(self):
        self.assertEqual(_effective(self.text), TAO_DOCKERFILE_INSTRUCTIONS, "指令段与定稿逐行相同（PKG-2：十行、不带班子的五样）")

    def test_no_team_assets_in_instructions(self):
        """PKG-2：班子的五样不许再打进纯净 Tao 版——指令段里不许出现它们的落点."""
        effective = "\n".join(_effective(self.text))
        for path in TEAM_ASSET_PATHS:
            self.assertNotIn(path, effective, f"指令段不该出现 {path}（原始状态包不带班子的东西）")


if __name__ == "__main__":
    unittest.main(verbosity=2)
