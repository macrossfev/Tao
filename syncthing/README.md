# syncthing-studio · 服务器端 Syncthing（v0.7：`/share` 双向同步）

「AI工作区」双向同步的服务器端：本目录把一个 Syncthing 容器以「模拟公网 Linux 服务器、零入站端口」的形态跑在 worker 上。桌面端只主动出站连接中继收发文件，**本机不开任何公网入站端口**。

## 用途

- 共享文件夹 `ai-workspace`（标签「AI工作区」）：容器内路径 **`/share`**，对应宿主 `/root/share/NTD/tao/share`，**类型 sendreceive（双向）**，容器内读写挂载。
- `/share` 结构由 `tao` 容器的 `entrypoint.sh` 幂等生成：`cap1/`、`solo1/`、`resident/`、`download/`、`config/` 各目录＋`README.txt`＋各目录 `说明.txt`。
- **版本控制**：`simple`（保留 5 天，`maxAge=432000`），版本库在容器内 `/var/syncthing/versions/ai-workspace`——双向误删可在此找回。
- `.stignore` 在 `/share/.stignore`：Python 缓存、Office 锁文件（`~$*`）、`.tmp`、`.claude` 与席位系统说明 `Tao.md`（旧名 `CLAUDE.md`/`claude.md` 为迁移期兼容条目）不进用户桌面。
- **用户侧提示**：folder id 不变但路径/类型已升级，已配对设备（如 Windows `Mars-Livingroom`）会弹「文件夹已更改」，点确认即可；授权名单 `up.sh` 幂等保留。


## 启动 / 停止

```bash
bash /root/share/NTD/tao/syncthing/up.sh    # 幂等可重跑；输出设备 ID
bash /root/share/NTD/tao/syncthing/down.sh  # 停止；配置保留
```

- `up.sh` 重复执行安全：设备 ID、文件夹与已配对设备不丢失，仅刷新 GUI 口令哈希并重建同名容器。
- 镜像钉死 `docker.io/syncthing/syncthing:1.29.7`（官方镜像在 `syncthing/syncthing` 命名空间，docker 官方 `library/syncthing` 不存在）。

## 管理界面

- 地址：`http://127.0.0.1:8384`（仅本机回环，SSH 隧道访问：`ssh -L 8384:127.0.0.1:8384 worker`）
- 用户名 `admin`，口令在 `/run/syncthing-studio.env`（0600 tmpfs），**绝不写进源码、git 或日志**；API Key 只存在 `config/config.xml`（该目录已被 .gitignore 忽略）。

## 零入站端口原理

| 配置 | 值 | 效果 |
|---|---|---|
| `gui.address` | `127.0.0.1:8384` | 管理界面只绑回环，外部不可见 |
| `options.listenAddresses` | 仅 `dynamic+https://relays.syncthing.net/endpoint` | 同步流量只**主动出站**连公共中继，不监听任何本地端口 |
| `options.natEnabled` | `false` | 不做 NAT/UPnP 端口映射 |
| `options.localAnnounceEnabled` | `false` | 不发局域网发现（无 21027 UDP） |
| `options.globalAnnounceEnabled` / `relaysEnabled` | `true` | 出站全球发现＋中继，配对双方经中继互找 |
| `options.urAccepted` | `0` | 拒绝用量上报 |
| 容器 | `--network host --cap-drop ALL --no-new-privileges` | 非特权 host 网络（docker-pilot 唯一现成联网方式） |

结果：`ss -ltn` 只见 `127.0.0.1:8384`，宿主无 `22000`/`21027`/`21028` 监听；所有连接由本端发起。

## 配对步骤（给下一步桌面端用）

1. 在桌面端读取 `bash up.sh` 输出的**设备 ID**（或在管理界面「操作 → 显示 ID」）。
2. 桌面端 Syncthing「添加远程设备」，粘贴本机设备 ID；**地址填 `dynamic`**（经中继互找，不填 IP）。
3. 本机管理界面会弹「新设备」请求 → 勾选共享文件夹 `ai-workspace` 接受。
4. 桌面端把接收路径设为目标文件夹（类型 normal 或 receiveonly），等待中继连接建立后开始同步（sendonly → 只下行）。
5. 关闭同步＝桌面端移除设备/暂停文件夹；服务器端 sendonly 不受影响。

## 目录结构

```
syncthing/
├── up.sh              # 启动（幂等）
├── down.sh            # 停止
├── stignore.template  # .stignore 模板（up.sh 安装到 share/.stignore，已存在不覆盖）
├── README.md          # 本文件
├── .gitignore         # 忽略 config/ 与 *.env
└── config/            # 运行时配置（git 忽略）：config.xml、设备密钥、索引数据库
```

`.stfolder` 与 `.stignore` 由 `up.sh` 落在宿主 `tao/share/`（与 tao 容器的 `/share` 读写挂载同源）。旧 `workspace/` 目录及其标记保留不删，仅不再挂载。
