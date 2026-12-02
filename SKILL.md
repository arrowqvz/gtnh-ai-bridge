---
name: gtnh-ai-bridge
description: Client-side Minecraft 1.7.10 GTNH control bridge (127.0.0.1:17710) & deterministic skills_cli.py guide for AI agents.
---

# GTNH AI Bridge — Agent 操控指南 (`SKILL.md`)

> 本文件描述**纯底层控制底座**（端内 Mod + `skills_cli.py`）：专注精准感知、移动寻路、工具匹配、方块/实体/容器/GUI 交互、截图与安全护卫。
> BetterQuesting 任务书解析与自主通关策略属于**上层可选扩展**，已独立剥离至 `quest_cli.py` 与 [PLAY_PROTOCOL.md](PLAY_PROTOCOL.md)。

## 1. 控制方式（免外部付费 API）
在工作区根目录直接调用本地 CLI（纯本地连接 `127.0.0.1:17710`）：
- `python skills_cli.py help [topic]` — 离线查看完整命令手册、参数与退出码。
- `python skills_cli.py status --radius 20` — 读取血量/饥饿、手持/副手/护甲、周边交互方块/地表资源/掉落物与 `/ai` 触发队列。
- `python skills_cli.py resume` / `pause` — 激活或暂停控制权（游戏内随时按 `F8` 人工急停接管）。

## 2. 核心技能速查
- **视觉与感知**：
  - `python skills_cli.py screenshot` — 后台原生 OpenGL 抓帧（每次生成独立 `ai-brain/runtime/shots/view_*.png` 并刷新 `latest_view.png`，附带 `frameSeq` 与 `sha256` 去重校验）。**请优先 `read_file` 返回的唯一 `view_*.png` 路径**。
  - `python skills_cli.py scan gravel,clay,water,garden --radius 24` — 按目标过滤扫描，不被地下矿脉淹没。
  - `python skills_cli.py recipe <物品> [--mode crafting|usage]` — **NEI 配方查询（只读，PAUSED 时也可用）**；返回精准 `gridSpec`、原料与替代词典/催化剂。**硬性准则：合成未知配方前必须先查 NEI，严禁在工作台盲猜试错！**
- **移动与脱困**：
  - `python skills_cli.py goto <x> <y> <z> [--range 3.5] [--sprint|--no-sprint]` — 3D A* 避障寻路：高草/花朵直接穿行、地下 `yRadius=3` 紧身包络防截断、窄矿道优先轴向与阶梯步进。
  - `python skills_cli.py chat "/home"` — 受控发送聊天消息或服务器命令（限 `<=100` 字符、屏蔽管理/高危命令并自带限流）。
  - `python skills_cli.py retreat [--home X Y Z]` — 遭遇怪物或掉血时疾跑撤离并进食。
- **工具匹配、采集与护地形**：
  - `python skills_cli.py equip <axe|pickaxe|shovel|sword|hand|物品>` — 自动挑选背包最强可用工具（支持 Forge `toolClasses` 与 GT 工具耐久）。
  - `python skills_cli.py mine <x> <y> <z> [--pickup]` — 挖掘前自动切换匹配工具，**严禁拿食物硬挖**。
  - `python skills_cli.py chop_tree [--max-logs 16] [--radius 24]` — 严禁乱挖脚下泥土/草地；遇到高处悬空树干使用可回收脚手架安全够取并拆除恢复，随后捡拾掉落物。
  - `python skills_cli.py gather_wood --target 64` / `python skills_cli.py gather_block <filter> --target 16` — 螺旋扩圈采集 + 自动补食 + 存箱。
  - `python skills_cli.py pickup [--radius 12]` — 主动捡起周边散落掉落物。
- **合成、箱子、战斗与通用 GUI**：
  - `python skills_cli.py craft <recipe_or_json> [--count N]` — 优先用 `recipe` 查 NEI 确认配方后合成；自动同木种匹配、留存回收 GT 扣耐久工具。
  - `python skills_cli.py station <crafting_table|furnace|chest|tinkers> [--open]` — 多人服/搬家自适应：按 `blockFilter` 动态定位最近工作站并可选走近打开（自动识别 Tinkers 匠魂台 GUI，不与箱子混淆）。
  - `python skills_cli.py deposit [query]` / `withdraw <query> --count N` — 兼容 Vanilla 与 GT ModularUI 1/2（准确识别 `isPlayerInventory`，自动跳过 `isPhantom` 幽灵过滤槽）；`window_click(mode=2)` 热键交换支持 `button 0..8`。
  - `python skills_cli.py attack [--entity-id ID]` — 切武器攻击敌对生物。
  - `python skills_cli.py gui_click <x> <y> [--normalized]` — 通用 GUI 点击/按键，兼容非容器界面。
- **游戏内 `/ai` 触发、宏沉淀与记忆**：
  - 游戏内输入 `/ai <指令>`（纯客户端命令，不发服务器）排队触发，支持 `/ai status|pause|resume|help`。
  - CLI 侧用 `python skills_cli.py triggers [--ack]` 或 `watch` 接收，用 `macro save|run|list` 沉淀可复用流程，用 `summarize` 更新 `AGENT_MEMORY.md`。

## 3. 退出码 (Exit Codes)
`0` 成功 | `1` 一般错误 | `2` 受击/死亡急停 (`PLAYER_HURT`) | `3` 岩浆/悬崖 (`HAZARD`) | `4` 卡死 (`STUCK`) | `5` 已暂停 (`PAUSED`) | `6` 合成失败
