# noVNC（vendored）

- 版本：`@novnc/novnc@1.5.0`
- 来源：`https://registry.npmjs.org/@novnc/novnc/-/novnc-1.5.0.tgz`
- tgz sha256：`474d44987b3094c37597bcaa554481b9cf438a29f9adb427a8bfd0f5852819d4`
- 许可：MPL-2.0（全文见同目录 `LICENSE.txt`）
- 收录内容：`lib/` 整目录（52 个文件，含 rfb.js 与自带 pako），仅此而已；
  由 `backend/main.py` 挂载到 `/vendor/novnc`，前端 `screen.js` 动态
  `import('/vendor/novnc/lib/rfb.js')`。
- 升级方式：改版本号后重新下载 tgz、核对 sha256、替换 `lib/` 与 `LICENSE.txt`，
  并同步更新本 README。
