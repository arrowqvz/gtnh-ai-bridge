# GTNH AI Bridge (`gtnh-ai-bridge`)

面向 **Minecraft 1.7.10 · GregTech: New Horizons (GTNH)** 的**纯客户端本地 AI 接管系统**。无需服务端安装任何插件，兼容单人存档与多人服务器，让 AI Agent 通过本地 `127.0.0.1:17710` 接口直接感知世界、阅读 BetterQuesting 任务书、截取游戏画面并执行复合游玩技能。

## 架构概览

| 模块 | 目录 | 说明 |
| :--- | :--- | :--- |
| **端内执行层** | `client-mod/` | 1.7.10 纯客户端 Forge Mod（RetroFuturaGradle / Java 8 字节码），内置仅绑定 `127.0.0.1:17710` 的轻量 Netty HTTP/WebSocket 服务，主线程安全执行状态采集、动作队列、后台 OpenGL 截图与 `F8` 人工急停。 |
| **端外技能层** | `ai-brain/` | Python 3.12 工具集，封装 `skills_cli.py`（A* 避障寻路、自动砍树、批量采集入库、工作台/GT 工具扣耐久合成、进食、截图）与 `quest_cli.py`（BetterQuesting 任务书解析与背包材料缺口对比）。 |
| **协议与规范** | `protocol/` | 双端共享 JSON Schema（`protocol/schema.json`）、1.7.10 客户端约束契约（`protocol/ARCHITECTURE_CONTRACT.md`）与自主游玩协议（`PLAY_PROTOCOL.md`）。 |

## 核心特性 (v1.3.2)

- **纯客户端透明运行**：不注册任何自定义网络通道（`C17PacketCustomPayload`），不向服务端发送非原版数据包。
- **双相位后台挖掘修复**：通过 `ClientTickEvent` `Phase.START / END` 状态保护，彻底解决 1.7.10 后台失焦或未打开聊天栏时无法破坏方块的底层冲突。
- **原生 OpenGL 后台截图**：直接读取游戏 `Framebuffer`，无需窗口置顶即可输出当前 3D 视野或 GT 机器 GUI 截图至 `ai-brain/runtime/latest_view.png`。
- **NEI 配方查询与受控交互**：支持 `skills_cli.py recipe` 实时查询 NEI 合成/用途配方（支持暂停时只读查询）以及 `skills_cli.py chat` 受控发送 `/home` 等斜杠指令。
- **GT ModularUI 1/2 深度适配**：精准区分 `isPlayerInventory` 玩家/机器槽位并自动过滤 `isPhantom` 幽灵配置槽，`window_click(mode=2)` 全面支持快捷栏 `button 0..8` 交换。
- **地下防截断与 3D 智能寻路**：`WorldScanner` 支持 `yRadius` 与紧身近身包络优先保留；`goto` 支持 3D ±1 阶梯步进、窄矿道轴向脱困、水中上浮攀岸及高草/花朵穿行。
- **复合技能、自动换工具与清晰分层**：控制底座（[skills_cli.py](skills_cli.py) / [SKILL.md](SKILL.md)）与任务书策略（[quest_cli.py](quest_cli.py)）解耦；内置工具智能匹配、近战/撤离自保、`/ai` 唤醒触发器与技能宏（`macro`），并支持 `skills_cli.py help` 离线自说明。
- **硬件级安全护栏**：全局 `F8` 急停热键（GUI 内同样生效）；玩家死亡、切换维度、断线自动切入 `PAUSED` 并释放所有模拟按键。

## 快速开始

### 1. 安装客户端 Mod
从 [Releases](../../releases) 下载重混淆产物 `gtnh-ai-bridge-client-1.3.2.jar`（**请勿使用 `-dev.jar`**，升级时请先删除旧版 JAR），放入 GTNH 客户端的 `mods/` 目录后启动游戏。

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
# 查看离线操控说明与规则
python skills_cli.py help

# 查看玩家状态、血量饥饿、周围交互方块、手持/副手与背包汇总
python skills_cli.py status --radius 20

# 查询 NEI 配方（合成前必先查 NEI 获取精确布局）
python skills_cli.py recipe "chest"

# 查看当前前置已解锁且未完成的主线任务与缺失材料
python quest_cli.py current

# 激活 / 暂停 AI 控制权（也可在游戏内随时按 F8 人工接管）
python skills_cli.py resume
python skills_cli.py pause

# 后台原生截图（输出至 ai-brain/runtime/latest_view.png）
python skills_cli.py screenshot

# 复合技能示例
python skills_cli.py goto 100 64 -200
python skills_cli.py gather_wood --target 64
python skills_cli.py craft planks --count 4
python skills_cli.py chat "/home"
python skills_cli.py eat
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
