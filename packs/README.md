# 皮肤/人物包开发规范（pack.json）

每个包是 `packs/<pack_id>/` 一个目录：`pack.json` ＋ `assets/`（本地素材）。前端加载包后，整站配色、圆角、字体、角色称呼、头像、状态文案、快捷提示全部随包切换，零硬编码。

## pack.json 结构

```jsonc
{
  "id": "your-pack",              // 必填，须与目录名一致
  "name": "包显示名",              // 必填
  "description": "一句话介绍",     // 必填
  "theme": {                      // 必填，键即 CSS 变量名，前端逐项 documentElement 注入
    "--bg": "#0f1117", "--panel": "#1a1b26", "--panel-2": "#1f2335",
    "--border": "#2f344d", "--text": "#c0caf5", "--muted": "#565f89",
    "--accent": "#7aa2f7", "--accent-2": "#bb9af7", "--danger": "#f7768e",
    "--ok": "#9ece6a", "--user-bubble": "#24283b", "--agent-bubble": "#1f2335",
    "--radius": "10px", "--font": "system-ui, sans-serif"
  },
  "greeting": "页面顶部问候语",
  "status_text": {                // 状态灯文案（idle/working/blocked/done/unknown）
    "idle": "待命", "working": "处理中", "blocked": "等待确认", "done": "完成", "unknown": "未知"
  },
  "quick": {                      // 快捷提示词（可选，前端按序渲染成按钮）
    "/demo": "演示多步任务", "/status": "查看技能"
  },
  "roles": {                      // 必填；键 = 席位标签（出厂七个席位：cap1、footman、solo1、vnc、wiki、mechanics）
    "cap1": {
      "display_name": "cap1",
      "title": "队长席",
      "avatars": {                // 状态→头像 URL；4 态可用同一 URL
        "idle": "/packs/ntd-default/assets/captain-normal.png",
        "working": "/packs/ntd-default/assets/captain-thinking.png",
        "blocked": "/packs/ntd-default/assets/captain-worried.png",
        "done": "/packs/ntd-default/assets/captain-smile.png"
      }
    }
  }
}
```

## 可选键 `extra_css`（随包增强样式）

`pack.json` 顶层可以再写一个可选键：`"extra_css": "/packs/<pack_id>/extra.css"`——随包增强样式的地址。前端换到这个包时，在页面 `<head>` 里保持一个 `<link id="pack-extra-css" rel="stylesheet">` 指向它；包里没写这个键、或者换到没写的包，这个 `<link>` 就撤掉。

- 只许写本包目录里的文件（`/packs/<pack_id>/…`），不许写别的站点的地址。
- 增强样式只改观感：不改结构、不藏控件、字号不小于 12px；取值尽量用上面 `theme` 里的变量。
- 底色明暗不同的包，产品里以 `--ui-` 开头的界面令牌取值也不同；增强样式要用，先照本包的配色自己定义一遍（写法见 `sanguo/extra.css` 开头）。

产品自带两套带增强样式的示例包：`sanguo/`（三国·宣纸水墨）、`shanhaijing/`（山海经·青绿玄夜）。

## 素材 URL 可用前缀

| 前缀 | 指向 | 说明 |
|---|---|---|
| `/packs/<pack_id>/assets/...` | 包自带素材 | 原创 SVG 等；四个包共用的队长四态头像 `captain-*.png` 放在 `ntd-default/assets/` 下 |

## 校验

`GET /api/packs` 返回每个包的 `valid` 与 `errors`；缺必填键/theme 键/角色键都会在 errors 里逐条列出。前端只对 `valid: true` 的包启用切换。
