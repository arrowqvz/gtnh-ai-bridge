# GTNH AI Bridge (`gtnh-ai-bridge`)

面向 **Minecraft 1.7.10 · GregTech: New Horizons (GTNH)** 的**纯客户端本地 AI 接管系统**。无需服务端安装任何插件，兼容单人存档与多人服务器，让 AI Agent 通过本地 `127.0.0.1:17710` 接口直接感知世界、阅读 BetterQuesting 任务书、截取游戏画面并执行复合游玩技能。

## 架构概览

| 模块 | 目录 | 说明 |
| :--- | :--- | :--- |
| **端内执行层** | `client-mod/` | 1.7.10 纯客户端 Forge Mod（RetroFuturaGradle / Java 8 字节码），内置仅绑定 `127.0.0.1:17710` 的轻量 Netty HTTP/WebSocket 服务，主线程安全执行状态采集、动作队列、后台 OpenGL 截图与 `F8` 人工急停。 |
| **端外技能层** | `ai-brain/` | Python 3.12 工具集，封装 `skills_cli.py`（A* 避障寻路、自动砍树、批量采集入库、工作台/GT 工具扣耐久合成、进食、截图）与 `quest_cli.py`（BetterQuesting 任务书解析与背包材料缺口对比）。 |
| **协议与规范** | `protocol/` | 双端共享 JSON Schema（`protocol/schema.json`）、1.7.10 客户端约束契约（`protocol/ARCHITECTURE_CONTRACT.md`）与自主游玩协议（`PLAY_PROTOCOL.md`）。 |

## 核心特性 (v1.4.0)

- **纯客户端透明运行**：不注册任何自定义网络通道（`C17PacketCustomPayload`），不向服务端发送非原版数据包。
- **内置自说明 Intro 与技巧库**：新增 `GET /intro`（`?format=text` 输出 Markdown）、`/gtnhai intro` 与 `skills_cli.py intro`，并在 `ai-brain/skills/` 与 [SKILL.md](SKILL.md) 中沉淀生存飞行、机器拆解、AE2/OC 操控与排错技巧。
- **聊天读取与多呼唤词唤醒**：监听 `ClientChatReceivedEvent`，维护环形缓冲区并提供 `GET /chat` / `skills_cli.py chat_log` 与 WebSocket `CHAT_MESSAGE`；支持 `config/gtnhaibridge.json` 及 `/gtnhai wakeword <add|remove|list>` 配置多呼唤词并推送 `WAKEWORD_TRIGGERED`（由端外 Agent 自主判断是否接管）。
- **未知设备试探、3D 飞行与旅行权杖**：新增 `explore_interact` 未知方块试探闭环；暴露 `allowFlying`/`isFlying` 并支持 `set_flight` 与 `goto --fly` 3D 自由飞行推进；封装 `EnderIO:itemTravelStaff`（`travel` 潜行瞬移 / 旅行锚传送 + RF 能量前置检查）。
- **AE2 网络与 OpenComputers (OC) 操控**：纯反射读取 AE2 终端库存、搜索状态、`GuiCraftConfirm` 缺料（`missing`）与 CPU 进度，AE2 假槽位自动标记 `isPhantom=true`；支持读取 OC 屏幕 `TextBuffer`、`Case` 状态及通过 `oc_input` 注入指令/回车/`Ctrl+C`。
- **双相位后台挖掘与原生截图**：通过 `ClientTickEvent` `Phase.START / END` 状态保护解决未打开聊天栏无法挖方块的冲突，后台 OpenGL 抓帧输出至 `ai-brain/runtime/latest_view.png`。
- **NEI 配方查询与 GT ModularUI 1/2 适配**：支持 `skills_cli.py recipe` 查 NEI 配方、准确识别 `isPlayerInventory` / `isPhantom` 槽位、`window_click(mode=2)` 支持 `button 0..8`、地下 `yRadius=3` 防截断与窄矿道步进。
- **硬件级安全护栏**：全局 `F8` 急停热键（GUI 内同样生效）；玩家死亡、切换维度、断线自动切入 `PAUSED` 并释放所有模拟按键。

## 快速开始

### 1. 安装客户端 Mod
从 [Releases](../../releases) 下载重混淆产物 `gtnh-ai-bridge-client-1.4.0.jar`（**请勿使用 `-dev.jar`**，升级时请先删除旧版 JAR），放入 GTNH 客户端的 `mods/` 目录后启动游戏。

> 游戏左上角显示 `[GTNH-AI] PAUSED (INITIAL_SAFE_DEFAULT) - Press F8` 即表示加载成功。

### 2. 配置 Python 环境
```powershell
python -m venv ai-brain/.venv
ai-brain/.venv/Scripts/pip install -e ./ai-brain
Copy-Item .env.example .env
```
编辑 `.env`，将 `GTNH_INSTANCE_DIR` 指向你的 GTNH 实例目录（供 `quest_cli.py` 读取本地任务书数据库与中文语言文件）。

### 3. 常用命令
```powershell
# 拉取 Mod 内置结构化操控文档 / 离线查看 CLI 帮助
python skills_cli.py intro
python skills_cli.py help

# 查看玩家状态、血量饥饿、飞行能力、手持/副手/能量与周边交互方块
python skills_cli.py status --radius 20

# 查看聊天记录与管理多呼唤词（游戏内可用 /gtnhai wakeword add|remove|list）
python skills_cli.py chat_log --limit 20
python skills_cli.py wakeword list

# 查询 NEI 配方（合成前必先查 NEI 获取精确布局）
python skills_cli.py recipe "chest"

# 激活 / 暂停 AI 控制权（也可在游戏内随时按 F8 人工接管）
python skills_cli.py resume
python skills_cli.py pause

# 后台原生截图（输出至 ai-brain/runtime/latest_view.png）
python skills_cli.py screenshot

# 探索未知方块、飞行寻路、旅行权杖、AE2 与 OpenComputers
python skills_cli.py explore_interact 100 64 -200
python skills_cli.py flight on
python skills_cli.py goto 120 80 -180 --fly
python skills_cli.py travel --mode blink
python skills_cli.py ae2 status --screenshot
python skills_cli.py oc run "ls -la"
```

## 从源码构建与测试

```powershell
# 1. 构建并测试 1.7.10 客户端 Mod（需 Java 17 驱动 RetroFuturaGradle 编译 Java 8 字节码）
cd client-mod
.\gradlew.bat test build
# 生产重混淆产物：client-mod/build/libs/gtnh-ai-bridge-client-<version>.jar

# 2. 运行 Python 全量测试
cd ..
ai-brain\.venv\Scripts\pytest ai-brain\tests -q
```

## 许可与安全说明
- 本项目默认仅监听本机回环地址 `127.0.0.1:17710`，不对外网暴露端口。
- 在多人服务器使用时请遵守对应服务器规则；随时可按 `F8` 立即收回角色控制权。
