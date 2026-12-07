---
name: gtnh-ai-bridge
description: Pure client-side Minecraft 1.7.10 GTNH control bridge (127.0.0.1:17710) & deterministic skills_cli.py guide for AI agents (v1.4.0).
---

# GTNH AI Bridge — Agent 操控指南 (`SKILL.md`, v1.4.0)

> 本文件描述**100% 纯客户端零服务端依赖底层控制底座**（端内 Mod + `skills_cli.py`）：专注精准感知、聊天/呼唤词联动、移动与 3D 飞行、旅行权杖、未知设备试探、AE2/OpenComputers 操控、工具匹配、截图与安全护卫。
>
> **新接入 Agent 必读**：
> - 先调用一次 `GET http://127.0.0.1:17710/intro`（或 `python skills_cli.py intro` / 游戏内 `/gtnhai intro`）获取 Mod 内置结构化操控文档。
> - 包内专题技巧库位于 [ai-brain/skills/README.md](ai-brain/skills/README.md)（生存飞行/旅行权杖、机器/NEI 拆解、AE2/OC 操控、排错与呼唤词研判）。
> - BetterQuesting 任务书策略已解耦至 `quest_cli.py` 与 [PLAY_PROTOCOL.md](PLAY_PROTOCOL.md)。

## 1. 自说明、聊天监听与多呼唤词
- `python skills_cli.py intro [--json]` / `GET /intro (?format=text)` — 获取 Mod 内置结构化 Intro 文档（端点、全部动作与参数、禁忌、技巧）。
- `python skills_cli.py help [topic]` — 离线查看完整 CLI 命令手册与退出码。
- `python skills_cli.py chat_log [--since-id N] [--limit 30] [--wakewords-only]` / `GET /chat` — 轮询客户端聊天环形缓冲区（含时间、发送者、内容、命中呼唤词）；WebSocket 实时推送 `CHAT_MESSAGE` 与 `WAKEWORD_TRIGGERED`。
- `python skills_cli.py wakeword <list|add|remove> [word]` / 游戏内 `/gtnhai wakeword <add|remove|list>` — 管理客户端持久化多呼唤词（`config/gtnhaibridge.json`）。命中呼唤词时仅唤醒通知，由端外 Agent 判断是否为有效需求再决定是否 `resume` 接管。
- 游戏内 `/gtnhai intro | status | pause | resume | help | clear | <指令>`（兼容别名 `/ai ...`），均为纯客户端命令不发服务器。

## 2. 视觉感知、未知探索与 NEI 配方
- `python skills_cli.py status --radius 20` — 读取坐标、血量/饥饿、飞行能力（`allowFlying`/`isFlying`）、手持/副手/能量（RF/EU）、周边交互方块/掉落物与触发队列。
- `python skills_cli.py screenshot` — 原生 OpenGL 抓帧（输出独立 `ai-brain/runtime/shots/view_*.png` 并刷新 `latest_view.png`）。
- `python skills_cli.py explore_interact <x> <y> <z> [--no-left-click] [--no-screenshot]` — **通用未知方块探索闭环**：走近 → 瞄准 → 右键观察 GUI/方块/聊天变化 → 若无响应轻点左键试探（自动避开食物）→ 必要时 `screenshot` 确认。
- `python skills_cli.py scan gravel,clay,water,garden --radius 24` — 过滤扫描，不被地下矿脉淹没。
- `python skills_cli.py recipe <物品> [--mode crafting|usage]` — **NEI 配方查询（PAUSED 时也可用）**。**硬规则：合成未知配方前必须先查 NEI，严禁在工作台盲猜试错！**

## 3. 移动、3D 飞行寻路与旅行权杖
- `python skills_cli.py flight <on|off|toggle|status>` — 读取 `allowFlying`/`isFlying` 并通过原版能力包起飞/降落（适配无尽套/天使环/重力甲）。
- `python skills_cli.py goto <x> <y> <z> [--range 3.5] [--fly|--no-fly] [--sprint]` — 地面模式为 3D A* 避障（高草穿行、地下 `yRadius=3` 防截断、窄矿道轴向步进、落水上浮）；`--fly`（或已浮空时自动）切换自由 3D 飞行寻路，无视地面落差与跳跃限制。
- `python skills_cli.py travel [--mode auto|blink|anchor] [--pos X Y Z] [--min-energy 1000]` — **旅行权杖 (`EnderIO:itemTravelStaff`) 机动技能**：自动切持并**前置校验 RF 能量**；`blink` 潜行右键沿准星瞬移，`anchor` 站立右键传送至瞄准的旅行锚。
- `python skills_cli.py chat "/home"` — 受控发送聊天或斜杠指令（`<=100` 字符，拦截高危管理命令并限流）。
- `python skills_cli.py retreat [--home X Y Z] [--eat]` — 受击/危险时撤离并进食。

## 4. AE2 网络与 OpenComputers (OC) 操控
- `python skills_cli.py ae2 [status|search] [--query TEXT] [--screenshot]` — 读取当前打开的 AE2 终端/合成终端/样板终端/接口库存与搜索状态、`GuiCraftConfirm` 的 **`missing` 缺料列表**及 `GuiCraftingStatus` 合成 CPU 进度（AE2 `SlotFake*` 自动标为 `isPhantom=true`），可配合 `--screenshot` 视觉确认。
- `python skills_cli.py oc [read|run|type|ctrlc] [text] [--wait-ticks 8] [--screenshot]` — 读取打开的 OC 屏幕 `TextBuffer` 文本行（或机箱 `Case` 电源状态），通过 `oc_input` 注入指令/回车/`Ctrl+C` 并回读终端输出，支持运行和调试 OC Lua 脚本。

## 5. 工具、采集、容器、合成与战斗
- `equip <axe|pickaxe|shovel|sword|hand|物品>` / `mine <x> <y> <z> [--pickup]` — 自动匹配最佳工具，**严禁拿食物硬挖**。
- `chop_tree` / `gather_wood --target 64` / `gather_block <filter> --target 16` / `pickup` — 护地形采集与安全拾取。
- `craft <recipe_or_json> [--count N]` / `station <crafting_table|furnace|chest|tinkers> [--open]` / `deposit` / `withdraw` — 兼容 GT ModularUI 1/2 `isPlayerInventory` 并自动跳过 `isPhantom` 幽灵槽；`window_click(mode=2)` 支持 `button 0..8`。
- `attack` / `gui_click` / `eat` / `triggers` / `watch` / `macro` / `summarize`。

## 6. 退出码 (Exit Codes)
`0` 成功 | `1` 一般错误 | `2` 受击/死亡急停 (`PLAYER_HURT`) | `3` 岩浆/悬崖 (`HAZARD`) | `4` 卡死 (`STUCK`) | `5` 已暂停 (`PAUSED`) | `6` 合成失败
