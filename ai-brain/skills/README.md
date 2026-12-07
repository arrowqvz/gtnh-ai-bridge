# GTNH AI Bridge — 内置技巧知识库 (`ai-brain/skills/`)

本目录沉淀了面向 GTNH 2.9.2（Minecraft 1.7.10）纯客户端操控的通用技巧、禁忌与排错手册。任何新接入的 Agent 首次接管时：
1. 先调用一次 `GET http://127.0.0.1:17710/intro`（或 `python skills_cli.py intro` / 游戏内 `/gtnhai intro`）获取接口与原子动作全貌。
2. 按需查阅对应专题技巧：
   - [生存、进食、3D 飞行与旅行权杖](survival_and_mobility.md)
   - [机器交互、未知方块探索与 NEI 合成拆解](machines_and_crafting.md)
   - [AE2 网络感知与 OpenComputers 脚本操控](ae2_and_oc.md)
   - [常见排错、聊天/呼唤词研判与安全接管](troubleshooting.md)
