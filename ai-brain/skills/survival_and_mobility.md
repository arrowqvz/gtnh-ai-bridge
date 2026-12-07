# 生存、进食、3D 飞行与旅行权杖技巧

## 1. 生存与护卫原则
- **血量与受击**：每次移动/挖掘前检查 `player.health`、`player.hurtTime` 与 `nearbyHostiles`；夜间或受击优先执行 `python skills_cli.py retreat --eat`，严禁原地硬扛苦力怕或精英怪。
- **Spice of Life（生活调味料）进食**：GTNH 对单一食物有边际递减，优先使用 `python skills_cli.py eat` 轮换背包或午餐袋（`lunchbagContents`）内不同食物，避开腐肉/毒马铃薯。
- **工具严格匹配**：挖掘前用 `equip` 或 `mine` 默认自动切工具（斧砍木、镐挖石/矿、铲挖土/沙砾），**严禁手持食物或高价值机器/器件挖掘**；GT 工具耐久 < 15% 时及时更换或停手。

## 2. 飞行起降与 3D 飞行寻路（无尽套 / 天使环 / 重力甲）
- **状态识别**：读取 `player.allowFlying`（是否具备飞行能力）与 `player.isFlying`（当前是否浮空飞行）。
- **起飞与降落**：
  - `python skills_cli.py flight on` — 通过原版 `PlayerCapabilities.isFlying` + `sendPlayerAbilities()` 纯客户端标准包起飞，并自动短按跳跃脱离地面防止贴地取消飞行。
  - `python skills_cli.py flight off` — 安全关闭飞行（高空降落前请先低空接近地面，或确认装备具备摔落免疫）。
- **3D 飞行寻路**：
  - `python skills_cli.py goto <x> <y> <z> --fly` — 启用自由 3D 飞行推进：自动调整偏航并结合 `jump` 上升 / `sneak` 下降，无视地面落差与台阶阻挡，遇前方墙体自动拉升越障，同时仍保留岩浆安全避让。
  - 处于飞行状态且未显式指定 `--no-fly` 时，`goto` 会自动沿用飞行模式。

## 3. 旅行权杖（EnderIO Staff of Traveling, `EnderIO:itemTravelStaff`）
- **功能说明**：
  - **短距瞬移（Blink）**：潜行 + 右键（`use_item(sneak=True)`）沿准星方向穿墙/跨障碍短距闪现。
  - **旅行锚传送（Travel Anchor）**：站立 + 右键（`use_item(sneak=False)`）直接瞬移到视野瞄准的 `EnderIO:blockTravelAnchor`。
- **能量消耗前置检查（硬规则）**：
  - 每次触发前必须检查背包 `ItemInfo.energyStored` / `maxEnergyStored`（RF）。
  - 使用 `python skills_cli.py travel --mode auto|blink|anchor [--pos X Y Z] [--min-energy 1000]`：自动查找并切持旅行权杖、校验剩余 RF >= 阈值（不足则立即中止并提示充电，避免无意义空点）、精确瞄准并校验瞬移前后位移距离。
