# AE2 网络感知与 OpenComputers 操控技巧

## 1. Applied Energistics 2 (AE2) 纯客户端感知与操作
当打开 ME 终端、合成终端、样板终端、ME 接口、合成确认界面（`GuiCraftConfirm`）或合成 CPU 状态界面（`GuiCraftingStatus` / `GuiCraftingCPU`）时，Bridge 通过纯客户端反射在 `openGui.guiMeta.ae2` 中自动导出结构化数据：
- **终端与样板终端 (`ae2_terminal` / `ae2_crafting_terminal` / `ae2_pattern_terminal`)**：
  - `searchText`：当前搜索框文字。
  - `totalVisibleItems` / `totalStoredTypes` 与前 64 项 `items`（含 `item`, `meta`, `displayName`, `count`, `craftable`, `requestable`, `isFluid`）。
  - `visibleSlots`：可见虚拟槽位的精确 GUI `(x, y)` 像素坐标，可直接配合 `gui_click` 点击或下单。
  - `patternMode`（`crafting` / `processing`）、`patternInputs`、`patternOutputs`。
- **合成确认与缺料诊断 (`ae2_craft_confirm`)**：
  - `craftConfirm`：`bytesUsed`、`cpuBytesAvail`、`cpuCoProcessors`、`noCPU`、`errorMessage`。
  - `storage`（现有）、`pending`（待合成）、**`missing`（缺失原料清单）**！无需肉眼逐行辨认即可拿到精确缺料列表。
- **合成任务进度 (`ae2_crafting_status`)**：
  - `remainingOperations`、`cpus`（CPU 占用与容量）、`craftingEntries`（每项物品的 `storedAmount` / `activeAmount` / `pendingAmount` / `scheduledReason`）。
- **幽灵槽保护**：AE2 的 `SlotFake*` / `SlotPatternTerm` 会自动标记 `isPhantom = true`。
- **CLI 命令**：
  ```powershell
  python skills_cli.py ae2 status --screenshot
  python skills_cli.py ae2 search --query "iron" --screenshot
  ```
  建议对复杂多页或合成树画面搭配 `--screenshot` 结合视觉确认按钮位置。

## 2. OpenComputers (OC) 终端读取与脚本调试
当右键打开 OpenComputers 屏幕（`li.cil.oc.client.gui.Screen`，非 `GuiContainer`）或主机机箱（`li.cil.oc.client.gui.Case`）时：
- **屏幕直接读文本（免 OCR，零服务端依赖）**：
  - Bridge 在 `openGui.guiMeta.oc` 中导出 `width`、`height`、`hasKeyboard`、`powerState`、`lines`（逐行去尾空白后的完整终端文本）与 `text`。
  - 打开机箱 GUI 时导出 `computer.isRunning`、`computer.hasErrored` 以及电源按钮 `powerButton` 中心 `(x, y)` 坐标（可用 `gui_click` 开机/关机）。
- **指令注入与调试闭环**：
  - `python skills_cli.py oc read [--screenshot]` — 读取当前 OC 屏幕文字。
  - `python skills_cli.py oc run "ls -la" --wait-ticks 10` — 通过 OC 原生 `TextBuffer.clipboard` 粘贴命令并发送回车（`KEY_RETURN`），等待渲染刷新后直接返回最新终端输出。
  - `python skills_cli.py oc type "hello"` — 仅输入文字不按回车（适用于 `edit` 编辑器或交互式提示）。
  - `python skills_cli.py oc ctrlc` — 发送 `Ctrl+C` 中断卡死或死循环的 Lua 脚本。
- **调试建议**：运行长耗时脚本后，若首轮 `waitTicks` 输出尚未完成，可隔 1~2 秒再次调用 `oc read` 或 `oc read --screenshot` 观察图形/彩色终端输出。
