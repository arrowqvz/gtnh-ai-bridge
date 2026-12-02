# GTNH 跨对话自主游玩与任务书扩展协议 (`PLAY_PROTOCOL.md`)

> **架构分层约定 (v1.3.0)**：
> - **底层控制底座**（`client-mod/` + `skills_cli.py` + `SKILL.md`）只负责可靠的感知、寻路、工具匹配、方块/实体/容器/GUI 交互、截图与安全护卫；
> - **上层任务书策略**（本协议 + `quest_cli.py`）作为独立上层扩展组合调用底座技能来推进 GTNH 2.9.2 任务线。

欢迎接手《Minecraft 1.7.10 GTNH 2.9.2》自主游玩会话！在当前架构中，**你（Antigravity Agent）就是唯一的决策大脑**。

### 核心准则（严禁违反）
1. **零外部付费 API 轮询 & 严禁调用 `dsh`**：**不要**调用 `ai-brain/main.py --goal`，也**绝不要**调用 `dsh`。你直接通过本地终端运行工作区根目录下的 `python skills_cli.py ...`（操控）与 `python quest_cli.py ...`（可选任务书策略）感知世界并执行技能。先看 `python skills_cli.py help` 或 [SKILL.md](SKILL.md)。
2. **优先使用复合技能、自动匹配工具与护地形**：
   - 移动用 `goto`（长距离会自动按需疾跑）、单棵树用 `chop_tree`（严禁挖出地坑，高处树干会自动安全搭拆可回收脚手架）、批量攒木头用 `gather_wood --target 64`、沙砾/黏土/菜园用 `scan` + `gather_block`、掉落物用 `pickup`、箱子存取用 `deposit`/`withdraw`、合成用 `craft`（已内置同木种优先匹配）、回饥饿用 `eat`、危险撤离用 `retreat`、任务勾选/领奖用 `quest_cli.py check`/`claim`。
   - **严禁拿着食物或错位工具硬挖**：`mine` 默认自动切换匹配工具（或切回空手）；手动切换用 `python skills_cli.py equip <axe|pickaxe|shovel|sword|hand>`。
3. **遇到未知 GUI 或卡死立即调用原生新鲜截图进行视觉诊断**：
   - 当打开了未知的 **GT 蒸汽/电力机器（ModularUI）界面**、不确定槽位/按钮布局、寻路受阻或需要肉眼确认周围环境时，执行：
     ```powershell
     python skills_cli.py screenshot
     ```
   - 该命令基于客户端 OpenGL Framebuffer 强制等待新渲染帧并 `glFinish()` 抓帧（**无需游戏窗口置顶，后台运行或 `PAUSED` 状态下均可正常截图**），每次落盘到独立路径 `ai-brain/runtime/shots/view_<timestamp>_<seq>.png`（同时刷新 `ai-brain/runtime/latest_view.png`）并输出 `frameSeq` 与 `sha256`。请直接用 `read_file` 读取返回的**最新唯一 `view_*.png` 文件路径**，避免客户端/模型误用旧图缓存！
4. **绝对服从安全护栏**：
   - 若技能返回退出码 **`5`** 且 `pauseReason == USER_HOTKEY_F8`：代表玩家按下了 `F8` 人工接管，**立即停止一切写操作**并询问玩家指示（只读 `status` / `screenshot` 仍可安全查看）。
   - 若技能返回退出码 **`2`**（`PLAYER_HURT` 受击掉血）：立即跑 `python skills_cli.py retreat` 撤离并进食，再 `status` 查看敌情与血量，严禁顶着怪物硬挖。
   - 当 `status` 提示 `DUSK WARNING` 或 `PITCH-BLACK NIGHT DANGER`：立即停止野外探索，回安全屋闭门照明，转为室内合成与整理。

---

### 标准自主游玩闭环（Standard Play Loop）

#### Step 1：读取滚动记忆（每次新会话必做第一步）
首先读取工作区根目录的 `AGENT_MEMORY.md`（若首次使用请从 `AGENT_MEMORY.example.md` 复制初始化），掌握：
- 上一轮推进到的任务书节点与下一步行动计划；
- 基地工作台、分类储物大箱、安全屋、床与矿点的精确 `[x, y, z]` 坐标；
- 历史踩坑记录。

#### Step 2：同步世界状态与任务书缺口
在工作区根目录执行：
```powershell
python skills_cli.py status --radius 20
python quest_cli.py current
```
- 检查 `inWorld=True`；若刚进游戏处于 `PAUSED(INITIAL_SAFE_DEFAULT)` 且用户已指示你开始游玩，执行一次 `python skills_cli.py resume` 激活控制权（Mod 会自动关闭后台失焦弹出的 Esc 菜单并保持后台运行不自动暂停）。
- 从 `quest_cli.py current` 中锁定**第 1 个前置已解锁、材料缺口最清晰的主线任务**（必要时用 `python quest_cli.py detail <quest_id>` 查看任务正文提示）。

#### Step 3：拆解子目标并调用 `skills_cli.py` 执行
围绕当前主线任务的缺失材料，每次规划 1 个清晰的高阶闭环并执行：
- **大批量采集木材（支持螺旋扩圈寻树 + 满批自动回箱子入库）**：
  - `python skills_cli.py gather_wood --target 64`（可显式指定目标箱子 `--chest <x> <y> <z>` 或仅放背包 `--no-deposit`）
  - 单棵就近砍伐：`python skills_cli.py chop_tree --radius 24`
- **箱子存取物料**：
  - 存入箱子：`python skills_cli.py deposit log --chest <x> <y> <z> --keep 0`
  - 从箱子取出：`python skills_cli.py withdraw minecraft:cobblestone --count 16 --chest <x> <y> <z>`
- **原生后台截图与视觉识别**：
  - `python skills_cli.py screenshot` -> 调用 `read_file` 读取输出的 `ai-brain/runtime/shots/view_*.png`
- **专项方块扫描（不受地下矿脉淹没影响）**：
  - `python skills_cli.py scan gravel,clay,water,garden --radius 24`
  - `python skills_cli.py gather_block gravel --target 16`
- **任务书 Checkbox 勾选与领奖（独立上层扩展）**：
  - `python quest_cli.py check <quest_id>` / `python quest_cli.py claim <quest_id>`
- **游戏内 `/ai` 触发、宏沉淀与自动总结**：
  - 游戏内输入 `/ai <任务指令>` 后在终端运行 `python skills_cli.py triggers --ack` 或 `watch`
  - 验证通过的多步流程用 `python skills_cli.py macro save <name> --steps "[...]"` 沉淀
  - 交接或里程碑完成时运行 `python skills_cli.py summarize --milestone "..." --next "..."` 自动刷新 `AGENT_MEMORY.md`
- **定点移动（内置局部 A* 绕水/绕墙避障）**：`python skills_cli.py goto <x> <y> <z> --range 3.5`
- **定点挖掘 / 交互 / 放置**（v1.2.0 已根治不打开聊天栏无法挖方块的底层冲突）：
  - `python skills_cli.py mine <x> <y> <z>`
  - `python skills_cli.py interact <x> <y> <z>`（潜行右键加 `--sneak`）
  - `python skills_cli.py place <x> <y> <z> <物品名> --side 1`
   - **2×2 随身合成 / 3×3 工作台及 GTNH 工具扣耐久合成（必须先查 NEI）**：
     - **严禁盲猜试错**：在工作台或机器合成任何不确定的 GTNH 配方前，必须先执行：
       `python skills_cli.py recipe "<物品名或ID>"`（支持 `--mode usage` 与 `--handler <过滤器>`），直接获取 `gridSpec` 与前置材料；
     - 预设配方：`python skills_cli.py craft planks --count 4`、`craft crafting_table`、`craft sticks`、`craft flint`
     - 自定义槽位配方（自动回收合成格内扣耐久的 GT 铁锤/锉刀）：
       `python skills_cli.py craft "{\"grid\": {\"1\": \"Hammer\", \"2\": \"minecraft:iron_ingot\", \"5\": \"minecraft:iron_ingot\"}, \"station\": \"table\"}"`
- **受控聊天与回城指令**：`python skills_cli.py chat "/home"`（或短聊天消息；受长度、字符与高危命令护栏限制）。
- **恢复饥饿值**：当 `food <= 14` 时及时运行 `python skills_cli.py eat --target-food 18`。

#### Step 4：结果核验与坐标沉淀
每完成一轮批量采集或合成后，执行 `python quest_cli.py current`（或 `python skills_cli.py status`）核验材料缺口是否清零；新放置的工作台、箱子、机器、床坐标必须记下以便写入记忆。

#### Step 5：跨对话滚动记忆更新与交接（每 15～20 步或完成里程碑必做）
当你在本轮对话中**累计执行了 15～20 次 CLI 技能调用**，或**完成了一个阶段性任务书目标**，或**遇到黑夜/危险需挂起**时：
1. 确保角色位于安全位置（安全屋内，或执行 `python skills_cli.py pause` 切回安全暂停态）且饥饿值充足。
2. 编辑更新 `AGENT_MEMORY.md`：
   - 递增 `Session #` 与更新时间；
   - 更新『当前攻克的任务书节点』与最新完成的任务；
   - 更新『基地与关键世界坐标登记表』；
   - 追加任何新发现的 GTNH 配方/机器 GUI/地形避坑经验；
   - 写明清晰的『下一步行动计划』（精确到前 3 步命令/目标）。
3. 向用户简明汇报本轮推进成果，并提示用户：
   > “已将最新进度、基地坐标与下一步计划写入 `AGENT_MEMORY.md`。当前可执行 `/compact` 压缩上下文，或随时新开对话发送：**‘请读取 `PLAY_PROTOCOL.md` 继续自主游玩 GTNH’** 实现无缝接力。”

---

### 持续开发维护与 GitHub Release 规范

当项目推进到新的阶段性里程碑，或完成了显著的功能增强、Bug 修复与体验优化时，**必须同步维护公开 GitHub 仓库与 Release**：
1. **同步版本号**：按语义化版本递增（如 `1.2.0` -> `1.3.0` / `1.2.1`），同步更新 `client-mod/gradle.properties`、`client-mod/build.gradle`、`GtnhAiBridgeMod.java` 与 `protocol/schema.json`。
2. **全量测试与重混淆打包**：运行 `client-mod` JUnit + `reobfJar` 构建以及 `ai-brain` `pytest` 全量测试，确保 100% 通过，并自动覆盖本地 GTNH `mods/` 中的 Mod JAR。
3. **隐私脱敏核查**：确认 `.env`、`AGENT_MEMORY.md`、`ai-brain/runtime/` 及任何本机绝对路径/私服地址未被纳入暂存区。
4. **提交并发布 Release**：执行 `git commit`、`git tag v<ver>`、`git push origin main --tags`，创建对应 GitHub Release 撰写简明更新日志，并**仅上传重混淆产物 `client-mod/build/libs/gtnh-ai-bridge-client-<ver>.jar`**（严禁上传 `-dev.jar`）。
