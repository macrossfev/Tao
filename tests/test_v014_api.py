#!/usr/bin/env python3
"""v0.14 补做 F1 接口级断言：bad_passphrase 三个接口一律 403、响应体不含 unauthorized。

跑法（容器内）：python3 tests/test_v014_api.py   （标准库 unittest，需 fastapi→宿主跑不了属预期）
姿势：不发起 HTTP（不依赖门禁开关与真实端口），直接调 FastAPI 路由函数；
sec 层注入 SecretsError、audit 打桩——零真实文件、零真实 /share 与审计触碰。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND.parent))  # 包姿势：backend.main（同 uvicorn backend.main:app）

from backend import main as studio_main  # noqa: E402


class TestBadPassphraseMapping(unittest.TestCase):
    """三个 vault/secrets 接口的 bad_passphrase 必须 403（401 只留给登录门禁）。"""

    def _raise(self, status: str):
        raise studio_main.sec.SecretsError(status, "口令不对" if status == "bad_passphrase"
                                           else status)

    def setUp(self):
        self._orig = (studio_main.sec.unlock, studio_main.sec.setup,
                      studio_main.sec.reset, studio_main.audit)
        studio_main.sec.unlock = lambda pw, fs: self._raise("bad_passphrase")
        studio_main.sec.setup = lambda aid, secret, pw, fs: self._raise("bad_passphrase")
        studio_main.sec.reset = lambda pw, fs: self._raise("bad_passphrase")
        studio_main.audit = lambda *a, **k: None  # 审计打桩：单测零真实审计写

    def tearDown(self):
        (studio_main.sec.unlock, studio_main.sec.setup,
         studio_main.sec.reset, studio_main.audit) = self._orig

    def _expect_403(self, fn, *args):
        with self.assertRaises(studio_main.HTTPException) as cm:
            fn(*args)
        self.assertEqual(cm.exception.status_code, 403, f"{fn.__name__} 应回 403")
        self.assertNotIn("unauthorized", str(cm.exception.detail).lower(),
                         f"{fn.__name__} 响应体不得含 unauthorized")

    def test_unlock_bad_passphrase_403(self):
        self._expect_403(studio_main.api_secrets_unlock,
                         studio_main.SecretsUnlockBody(passphrase="wrong-pw"))

    def test_setup_bad_passphrase_403(self):
        self._expect_403(studio_main.api_vault_setup,
                         studio_main.VaultSetupBody(app_id="cli_x", app_secret="s",
                                                    passphrase="long-enough-pw"))

    def test_setup_weak_passphrase_403(self):
        # 弱口令（<6 位）在 sec.setup 内同样抛 bad_passphrase → 403
        self._expect_403(studio_main.api_vault_setup,
                         studio_main.VaultSetupBody(app_id="cli_x", app_secret="s",
                                                    passphrase="abc"))

    def test_reset_bad_passphrase_403(self):
        self._expect_403(studio_main.api_vault_reset,
                         studio_main.VaultResetBody(passphrase="whatever"))

    def test_other_codes_unchanged(self):
        # 没有误伤：rate_limited 仍 429、unconfigured/already_* 仍 409、crypto 仍 500
        want = {"rate_limited": 429, "unconfigured": 409, "already_unlocked": 409,
                "already_configured": 409, "crypto": 500, "bad_passphrase": 403}
        for status, code in want.items():
            self.assertEqual(studio_main._VAULT_ERR_CODE[status], code)


if __name__ == "__main__":
    unittest.main(verbosity=2)
