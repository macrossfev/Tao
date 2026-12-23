# Tao 工作台（原 ntd-herdr-studio）· NTD 网页端融合 herdr＋可插拔皮肤包（v0.1 独立沙箱测试版）

> 2026-12-02 立项（ZT 批准先行沙箱测试）。**零碰宿主现役 herdr 与现役 NTD**：全部运行在独立 Docker 容器的隔离 herdr 沙箱中，只读挂载静态链接二进制与 NTD 头像。

## 它是什么

「底层驱动真实 herdr 引擎 ＋ 上层 NTD 网页交互外壳 ＋ 可插拔人物/UI 皮肤包」的端到端测试版：

- 前端同时支持桌面与手机浏览器（响应式），拟人化对话窗口而非纯运维黑框；
- **可插拔皮肤/人物包**：`packs/<id>/pack.json` 一键整站换皮换人物（内置 NT-D 经典机甲风＋元气电系萌宠风两套完整包）；
- **双视图一键切换**：对话视图（头像＋状态表情联动＋气泡卡片）↔ 终端实况（真实 ANSI 彩色输出＋自动滚底）；
- 出厂布局：队长组 `cap1`（队长带两个 footman）、单人席 `solo1`、常驻组 `Resident`（`vnc`／`wiki`／`mechanics` 三个席位）。

## 快速开始（宿主侧）

```bash
bash scripts/up.sh     # 构建 tao:v0.1 并启动容器，自动冒烟
bash scripts/down.sh --yes   # 停止并移除容器（不带 --yes 不删）
```

访问入口（监听 8410）：

| 通道 | 地址 |
|---|---|
| 本机 | http://127.0.0.1:8410 |
| 内网 | http://192.168.0.82:8410 |
| mesh | http://10.56.20.11:8410 |

docker 通道与安全规格参照在册 SOP `notes/2026-11-25-vnc-desk-container-pilot.md`：`PATH="/data/desks/_runtime/bin:$PATH"`、`DOCKER_HOST=unix:///run/docker-pilot.sock`；容器 `--network host --cap-drop ALL --security-opt no-new-privileges:true`，无 `--privileged`，不装 systemd/dhcpcd。

## 构建入口与退出码（依赖线，2026-12-16 起）

依赖只编一次：`Dockerfile.deps` 编成底包镜像 `<image_deps>:<冻结号>`（名字在 `deps/BASE`，清单冻结在 `deps/<冻结号>/`）。开发镜像、测试台、出包线都从底包出发、都先过依赖闸 `scripts/deps_gate.py`——依赖配方没改、镜像里的清单与冻结清单逐行相同才放行。**不要各自手敲 `docker build`。**

| 入口 | 干什么 | 退出码 |
|---|---|---|
| `bash scripts/build_dev_image.sh [仓库:标签] [--no-cache]` | 开发镜像的唯一构建入口（`up.sh`、测试台、出包线都走它）；构建期不联网、不带代理 | 0 建成；1 依赖闸不过；2 用法或环境错 |
| `bash scripts/build_product_tao.sh [开发镜像标签] [产品镜像标签]` | 纯净 Tao 产品镜像（Windows 包里装的就是它）；标签缺省＝正式名，演练时传临时标签 | 0 建成；1 成品没过依赖闸；2 用法或环境错（标签形状不对、强制重建后基底仍比源码旧、暂存失败） |
| `bash scripts/build_product.sh` | 自包含产品镜像（`Dockerfile.product`，带 claude 引擎与安装包） | 0 建成；1 依赖闸不过；2 强制重建后基底仍比源码旧 |
| `bash scripts/export_windows_wsl_tao.sh` | 出 Windows WSL 包；导出前对要装进包的镜像过依赖闸 | 0 成功；1 镜像没过依赖闸；2 VERSION 形状不对、镜像不在 |
| `bash scripts/build_deps_image.sh <新冻结号>` | 只在升依赖的班里跑：建新底包、冻结清单、打印新旧差异 | 0 建成并冻结；2 冻结号没给或形状不对、`deps/<冻结号>/` 已存在 |
| `python3 scripts/deps_gate.py check <镜像>` | 依赖闸本体（另有 `record`、`diff`、`current` 三个副命令） | 0 通过；1 不过；2 用法或环境错 |

- 「基底比源码旧」那道检查：全走缓存的镜像，建成时刻沿用旧缓存链的时刻，可能比刚落稿的源码文件时间早，于是刚建好的基底也被判旧。两个出包入口遇到这种情况会**自己重建一次再查**（`build_product.sh` 先普通重建、仍被拦再 `--no-cache`；`build_product_tao.sh` 上一步刚普通建过，直接 `--no-cache`），只在重建后仍被拦时才停——这时查一查源码里是不是有文件的修改时间在未来。
- 升依赖的流程：改 `Dockerfile.deps`／`requirements.txt` → `bash scripts/build_deps_image.sh <新冻结号>` → 改 `deps/BASE` → 全量十八把 → 提交 → 开发实例重建（动 8410 要先设放行闸）。
- `scripts/up.sh` 会先删开发容器、重写凭据文件——只是镜像被拦时不要跑它，上面的入口会自己重建。

## 隔离边界（硬红线）

| 项 | 值 |
|---|---|
| 容器内 herdr socket | `/tmp/herdr-sandbox-home/herdr.sock`（宿主 socket 不可见） |
| 容器内 HOME | `/tmp/herdr-sandbox-home`（无 `/root/.config/herdr`） |
| 挂载 | 应用目录读写；`herdr.real` 与 NTD 头像只读 |
| 宿主影响 | 无（不改宿主防火墙/路由/现役服务） |

## 目录结构

```
backend/    FastAPI：REST + WS /ws/live；herdr_client（沙箱 CLI 封装）、packs（包加载校验）、parser（终端→气泡）
sandbox/    archive.py 知识库档案库工具（登记入档、查档案）
packs/      皮肤包规范与四套完整包（ntd-default、electric-mascot、sanguo、shanhaijing），规范见 packs/README.md
frontend/   无构建链前端：index.html + styles.css（CSS 变量驱动）+ ansi.js + app.js
scripts/    entrypoint.sh（容器内启动链）、seed_sandbox.py（出厂摆三个工作区、七个席位）、up.sh/down.sh（宿主）
data/       运行时审计日志 audit.jsonl（git ignore）
```

## REST 接口

| 接口 | 说明 |
|---|---|
| `GET /api/health` | `{ok, herdr_version, sandbox_isolated, socket_path, pane_count, packs_count}` |
| `GET /api/snapshot` | 工作区/tab/pane 实时列表（pane_id/label/agent_status/title/cwd/revision） |
| `GET /api/panes/{id}/read?lines=150&format=ansi` | `{pane_id, raw_ansi, plain_text, messages, revision}` |
| `POST /api/panes/{id}/prompt` | `{text, clear_first?}`，写审计 |
| `POST /api/panes/{id}/keys` | `{key}` 白名单：enter/ctrl-c/esc/y/n/1/2/3，写审计 |
| `POST /api/sandbox/reset` | 补建/重置 5 个演示 pane |
| `GET /api/packs`、`GET /api/packs/{id}` | 皮肤包列表 / 完整 pack.json |
| `WS /ws/live` | 发 `{type:"watch", pane_id}`；推送 snapshot 变更与 pane 回显（~700ms 节流，仅变化时推） |

## 皮肤包扩展

两套包完整覆盖前端全部视觉与角色元素；新增包照 `packs/README.md` 规范放 `packs/<id>/pack.json`＋素材，刷新页面即可在「皮肤包」下拉切换，无需改任何前端代码。

## 试一试

- 顶部「皮肤包」下拉 → 整站换皮：配色、圆角、称呼、头像、状态文案全部切换（七个包都带出厂七个席位的称呼与头像）。
