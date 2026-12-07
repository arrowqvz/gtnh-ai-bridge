# 机器交互、未知方块探索与 NEI 合成拆解技巧

## 1. NEI 优先与复杂合成拆解（硬规则）
- **严禁盲猜配方**：合成任何不确定的 GTNH 物品前，**必须**先执行：
  ```powershell
  python skills_cli.py recipe "<物品名或ID>" --mode crafting
  ```
  - 暂停状态（`PAUSED`）下也可随时只读查询 NEI 配方，零风险。
  - 拿到 `gridSpec`、原料数量与替代词典后，再逐层拆解中间产物（如：原木 -> 木板 -> 木棍/箱子；矿石 -> 碎矿 -> 铸锭 -> 板/杆/齿轮）。
  - 使用 `--mode usage` 可反查某原料或工具能合成哪些配方。
- **GT 工具与同木种规则**：GT 锤子/锉刀/扳手/螺丝刀合成时只扣耐久不消耗本体，合成完毕需保留在背包；原木/木板配方注意保持同一木种 `meta`。

## 2. GT ModularUI 1/2 机器与箱子存取
- 所有 GT5u 蒸汽/电力机器、多方块控制器和大型箱子在 `openGui.containerSlots` 中均导出：
  - `isPlayerInventory`: `true` 为玩家背包/快捷栏，`false` 为机器或容器槽位。
  - `isPhantom`: `true` 为过滤/电路/配置幽灵槽（**严禁向幽灵槽存取真实物料**）。
  - `slotGroup`: ModularUI 2 槽位分组名（如 `input_slots` / `output_slots` / `player_inventory`）。
- 快捷栏热键交换：`window_click(mode=2)` 支持 `button` `0..8` 全范围。
- 搬家或多人服切勿写死工作站坐标，优先用 `python skills_cli.py station <crafting_table|furnace|chest|tinkers> --open` 动态定位最近工作站。

## 3. 未知方块/设备试探闭环 (`explore_interact`)
面对不熟悉的模组机器、开关、储罐或交互方块时，使用：
```powershell
python skills_cli.py explore_interact <x> <y> <z>
```
其内置人类探索闭环：
1. 自动走近或飞近至触及距离内，精确瞄准方块中心并检查 `crosshair` / `signText` / `harvestTool`。
2. 记录交互前状态与聊天游标，先尝试**右键**（`interact_block`）观察是否弹出 GUI、改变方块状态或输出聊天反馈（如 GT 机器进度、IC2 电量提示）。
3. 若右键无任何变化，自动切换非食物安全槽位**轻点左键**（1 tick 试探，防破坏）再次比对状态与聊天变化。
4. 遇到打开的未知 GUI 或需要视觉确认时自动触发 `screenshot` 生成独立 `view_*.png`，供 Agent 结合视觉精准判断下一步操作。
