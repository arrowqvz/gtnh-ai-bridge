# 常见排错、聊天/呼唤词研判与安全接管

## 1. 聊天读取与多呼唤词研判（避免误触发）
- **静态轮询**：`GET /chat?sinceId=N&limit=30&wakewordsOnly=false` 或 `python skills_cli.py chat_log [--since-id N] [--wakewords-only]`。
- **动态实时推送**：WebSocket 实时推送 `CHAT_MESSAGE`（每条新消息）与 `WAKEWORD_TRIGGERED`（命中客户端呼唤词列表时），同时向 `/triggers` 队列写入 `command="wakeword"` 触发项。
- **呼唤词管理**：游戏内 `/gtnhai wakeword add <词>` / `remove <词>` / `list`（UTF-8 持久化在 `config/gtnhaibridge.json`），CLI 也支持 `python skills_cli.py wakeword list|add|remove [词]`。
- **端外 Agent 研判规则（重要）**：
  - 客户端命中呼唤词**不会自动取消暂停**，仅发送唤醒通知。
  - Agent 收到 `WAKEWORD_TRIGGERED` 后，必须结合 `sender` 与上下文 `chat_log` 判断：
    1. 若是明确的玩家指令（如“@ai 帮我砍半组木头”、“小助手 查下 AE 缺什么料”），再调用 `resume` 并执行。
    2. 若只是聊天闲聊、系统公告、他人提及呼唤词或重复噪声，则仅回复/忽略并保持 `PAUSED`，切勿越权抢占控制权。

## 2. 移动卡死、地下截断与落水恢复
- **地下挖掘/矿道卡死**：Bridge 在 `yRadius=3` 下自动保留紧身 `5x6x5` 邻近包络防截断；窄矿道中优先沿通道轴向 ±1 阶梯步进。若仍报 `STUCK_TIMEOUT`，先 `screenshot` 确认是否被低矮顶棚、半砖、栅栏或藤蔓挡住。
- **落水爬不上岸**：`move_step` 支持 `jump=True` 持续上浮，水下自动维持浮力；优先面向最近陆地台阶执行 `goto` 或直接 `flight on` 起飞脱困。
- **掉落物拾取防卡住**：`pickup` 自动跳过大垂直高差（`|dy| > 3.5`）与水边低价值树苗，并带有逐个与总超时保护。

## 3. 安全护栏与 F8 急停
- 任何时候玩家按下 **`F8`**、死亡、切换维度、退出世界或断线，Mod 会立即停止当前动作、清空队列、释放所有模拟按键（含跳跃/潜行/疾跑，飞行时保持安全悬停）并广播 `SAFETY_AUTO_PAUSED` / `MANUAL_OVERRIDE_CHANGED`。
- Agent 收到 `AI_PAUSED`（退出码 `5`）后必须立即停止后续操作，切勿擅自静默 `resume` 覆盖玩家的人工急停。
