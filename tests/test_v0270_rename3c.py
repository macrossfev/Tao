#!/usr/bin/env python3
"""test_v0270_rename3c.py — RENAME-3c 静态钉值（产品指纹进后端与镜像、探针认自己人）。

钉三件事：
① /api/health 带产品指纹：main.py 启动时读 product.json 的 slug（读不到启动报错，
   与 VERSION 同口径，不给缺省值），health() 返回带 "product" 字段；
② 两份产品 Dockerfile 都带 COPY product.json /app/product.json（挨着 COPY VERSION），
   暂存脚本 product_assets.py 里有 product.json 拷贝语句；
③ wsl_start.sh 探针认自己人：probe_service 三态（0＝product 对上 slug；1＝没人应答；
   3＝对不上并写日志提示），主流程 0 照旧退出、1 往下起服务、3 直接 exit 3。
只用标准库；不在容器外起服务。
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


class TestHealthProductField(unittest.TestCase):
    """① /api/health 带产品指纹（值＝product.json 的 slug，启动读、不缺省）。"""

    def test_main_reads_slug_at_startup(self):
        src = _read("backend/main.py")
        self.assertIn(
            'PRODUCT_SLUG = json.loads((APP_DIR / "product.json").read_text(encoding="utf-8"))["slug"]',
            src, "main.py 应在启动时读 product.json 的 slug（无缺省值）")
        self.assertIn('APP_VERSION = (APP_DIR / "VERSION").read_text(encoding="utf-8").strip()',
                      src, "VERSION 读法不得被动到（同口径参照）")

    def test_health_returns_product(self):
        src = _read("backend/main.py")
        self.assertIn('"product": PRODUCT_SLUG,', src,
                      "health() 返回里应有 \"product\": PRODUCT_SLUG")


class TestProductJsonInImage(unittest.TestCase):
    """② 产品镜像与暂存脚本都带 product.json。"""

    def test_dockerfiles_copy_product_json(self):
        for df in ("Dockerfile.product", "Dockerfile.product.tao"):
            text = _read(df)
            self.assertIn("COPY product.json /app/product.json", text, f"{df} 缺 COPY product.json")
            self.assertIn("COPY VERSION /app/VERSION", text, f"{df} 的 COPY VERSION 应仍在")

    def test_staging_copies_product_json(self):
        text = _read("scripts/product_assets.py")
        self.assertIn('shutil.copy2(APP_DIR / "product.json", context / "product.json")',
                      text, "暂存脚本应有 product.json 拷贝语句")


class TestWslStartProbe(unittest.TestCase):
    """③ wsl_start.sh 探针认自己人（三态）。"""

    def test_probe_service_three_states(self):
        text = _read("scripts/wsl_start.sh")
        self.assertIn("probe_service()", text, "探针应抽成 probe_service() 函数")
        self.assertIn('return 0', text, "自己人＝返回 0")
        self.assertIn('return 1', text, "没人应答＝返回 1")
        self.assertIn('return 3', text, "对不上＝返回 3")
        self.assertIn("exit 3", text, "主流程对返回码 3 直接 exit 3")
        self.assertIn('8410 上应答的不是本产品（可能是旧版还在跑）', text,
                      "对不上时应往日志写提示行")

    def test_probe_reads_product_json_slug(self):
        text = _read("scripts/wsl_start.sh")
        self.assertIn('PRODUCT_JSON_PATH=${PRODUCT_JSON_PATH:-/app/product.json}', text,
                      "slug 应从 /app/product.json 读（宿主测试可覆盖）")
        self.assertIn("curl -s --noproxy '*' --max-time 3 http://127.0.0.1:8410/api/health",
                      text, "探针要真打 8410 的 /api/health")


if __name__ == "__main__":
    unittest.main(verbosity=2)
