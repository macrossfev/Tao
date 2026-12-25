---
name: media-download
description: 席位要给用户取可播放的音频/视频文件时用。影音中心 Agent 入口与通用下载 SOP 的指路：先读 media_SOP.md，命令用 media_cli.py；密钥只在网页「影音→设置」填，不经聊天或命令参数。
---

# media-download — 影音下载指路（review-r2 第3轮补）

从任何席位工作目录都可发现本技能（随镜像装在 `/app/tao-skills`，见 Dockerfile `COPY tao-skills/`）。

- **SOP**（流程、停报点、恢复条件、红线）：部署容器内 `/app/backend/media_SOP.md`；开发树 `/share/Mars/工作台/Tao/backend/media_SOP.md`。拿不准先读它。
- **Agent 入口**：`python3 /app/backend/media_cli.py <命令>`（开发树：`python3 /share/Mars/工作台/Tao/backend/media_cli.py <命令>`）。
  命令：`overview`（先看这个：库＋任务＋aria2 状态）、`add-uri`（磁力优先/http 直链）、`add-file`（登记已有文件）、`refresh`（跟踪进度、收完成入库）、`pause|resume|remove <任务id>`、`remove-entry <媒体id>`（只注销不删文件）、`set-aria2 <地址>`（只收地址）、`sop`（打印 SOP 路径）。
- 网页「🎬 影音」面板与 CLI 共用同一份下载任务和媒体库；交付用户时给条目 id＋文件路径＋播放入口。
- **密钥**（aria2 RPC secret）只走网页「影音→设置」保存（落 0600 配置、接口不回显）；不向用户索要、不经聊天传、命令行不收。
- 红线速记：worker 上只做模拟态，真实下载＝个人电脑真机项；不排查端口/BT 出口；不改系统或 AI 代理；不自行起下载器；B站等站点默认不接。
