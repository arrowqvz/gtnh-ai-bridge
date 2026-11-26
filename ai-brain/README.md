# GTNH AI Brain — off-board DeepSeek decision layer

Python 3.12 decision layer for the GTNH 1.7.10 AI takeover bridge. It talks to
the client mod over the loopback WebSocket bridge defined in
`protocol/schema.json` and asks DeepSeek (`deepseek-chat`) for **one atomic
action at a time**, then verifies the result and corrects the next prompt.

```
client-mod (JVM, 127.0.0.1:17710)  <-- WebSocket /ws, HTTP /health,/state -->  ai-brain (this package)
                                                                                 |-- brain/bridge_client.py
                                                                                 |-- brain/compressor.py
                                                                                 |-- brain/planner.py (DeepSeek)
                                                                                 `-- brain/monitor.py (verify + loop)
```

## Layout

```
ai-brain/
├── pyproject.toml          # deps + pytest config (packages: brain, module: main)
├── main.py                 # CLI: --check --state --goal --health --set-paused
├── skills_cli.py           # compound skills CLI (status/goto/chop_tree/craft/eat, protocol 1.1.0)
├── quest_cli.py            # local GTNH 2.9.2 BetterQuesting quest book reader
├── brain/
│   ├── config.py           # .env discovery (walks up), typed Settings
│   ├── schemas.py          # Pydantic v2 mirror of protocol/schema.json + 10 action params
│   ├── bridge_client.py    # async WS client: reqId correlation, event push, /health
│   ├── compressor.py       # token-efficient state summary (terrain merge, GT durability)
│   ├── planner.py          # AsyncOpenAI/DeepSeek planner + strict JSON validation
│   ├── monitor.py          # post-action verification + closed loop (pause aware)
│   ├── samples.py          # deterministic GTNH fixtures (tests + self check)
│   └── selfcheck.py        # checks shared by main.py --check and scripts/self_check.py
├── scripts/self_check.py   # standalone offline/live self test
└── tests/                  # pytest suite (protocol frames, events, compressor, config)
```

## Setup

The virtual environment lives inside the workspace and the pip cache is kept in
the workspace too (`.pip-cache/`, git-ignored):

```powershell
# from the workspace root
$env:PIP_CACHE_DIR = "$PWD\.pip-cache"
py -3.12 -m venv ai-brain\.venv
ai-brain\.venv\Scripts\python.exe -m pip install --upgrade pip
ai-brain\.venv\Scripts\python.exe -m pip install openai websockets pydantic python-dotenv rich pytest
# optional editable install of the project itself
ai-brain\.venv\Scripts\python.exe -m pip install -e ai-brain
```

Configuration is read from the workspace root `.env` (create it from
`.env.example`); `.env.example` supplies the defaults for everything except the
API key:

| variable | default |
| --- | --- |
| `DEEPSEEK_API_KEY` | *(required for `--goal`)* |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` |
| `DEEPSEEK_MODEL` | `deepseek-chat` |
| `BRIDGE_WS_URL` | `ws://127.0.0.1:17710/ws` |
| `BRIDGE_HTTP_URL` | `http://127.0.0.1:17710` |
| `ACTION_TIMEOUT_SECONDS` | `15.0` |
| `NEARBY_SCAN_RADIUS` | `5` |
| `MAX_CONSECUTIVE_RETRIES` | `3` |
| `BRAIN_INTERVAL_SECONDS` | `0.35` |
| `BRAIN_MAX_STEPS` | `25` |
| `GTNH_INSTANCE_DIR` | GTNH 2.9.2 instance dir (for `quest_cli.py`; auto-discovered when unset) |

Process environment variables win over `.env`; `.env.example` is only a
fallback and its API-key placeholder is never treated as configured.

## Usage

Run from `ai-brain/` (or use the `ai-brain` console script after
`pip install -e .`):

```powershell
.\.venv\Scripts\python.exe main.py --check            # offline config/schema/compressor self test
.\.venv\Scripts\python.exe main.py --check --live     # + probe the client mod GET /health
.\.venv\Scripts\python.exe main.py --check --deepseek # + call the DeepSeek API
.\.venv\Scripts\python.exe main.py --state            # compressed state snapshot
.\.venv\Scripts\python.exe main.py --state --json     # raw StateSnapshot JSON
.\.venv\Scripts\python.exe main.py --health           # bridge /health document
.\.venv\Scripts\python.exe main.py --set-paused off   # resume through set_paused
.\.venv\Scripts\python.exe main.py --goal "craft a wooden pickaxe"
.\.venv\Scripts\python.exe main.py --goal "..." --dry-run   # heuristic planner, no DeepSeek calls
```

Add `--json` for machine readable output and `-v` for debug logging.
Exit codes: `0` success, `1` runtime failure/incomplete loop, `2` configuration
error (e.g. missing API key).

## Local quest book reader (`quest_cli.py`)

`quest_cli.py` reads the BetterQuesting 3.8.x database shipped with GTNH 2.9.2
(and its `zh_CN.lang` translation) and diffs it against the current progress and
inventory. It runs fully locally (no LLM); the workspace-root launcher
`..\quest_cli.py` re-executes it through `ai-brain/.venv` so plain
`python quest_cli.py ...` works with any interpreter:

```powershell
# from the workspace root
python quest_cli.py current                        # unlocked, uncompleted mainline quests
python quest_cli.py current --include-side --chapter "Tier 0" --limit 5 --json
python quest_cli.py detail 0                       # Base64 / numeric / title lookups
python quest_cli.py search "Your First Night"
python quest_cli.py chapters
```

Progress source priority: the live bridge (`GET /quests` + `/state`, required on
multiplayer servers) is merged with the latest single-player save
(`saves/<world>/betterquesting/QuestProgress.json` or `QuestProgress/**/*.json`);
with no progress at all every root quest (e.g. *Your First Night*) counts as
unlocked. `--offline` skips the bridge, `--save <world>` pins a save.

The instance directory comes from `--instance`, then `GTNH_INSTANCE_DIR` in
`.env`, then the default GTNH path, then a scan of the common
`.minecraft/versions/GTNH*` locations.

## Protocol behaviour

`BridgeClient` starts its receive coroutine **before** sending anything, because
the Java `WsProtocolHandler` pushes a `BRIDGE_HELLO` event immediately after the
handshake. Event frames (`BRIDGE_HELLO`, `MANUAL_OVERRIDE_CHANGED`,
`SAFETY_AUTO_PAUSED`) update the local `paused` / `pauseReason` mirror and are
dispatched to listeners; `response` frames are correlated by `reqId`; unknown
frames are logged and ignored instead of killing the loop.

The closed loop (`brain/monitor.py`):

1. refuses to reason while `paused` / `AI_PAUSED` (and cancels an in-flight
   DeepSeek request as soon as an F8 `MANUAL_OVERRIDE_CHANGED` or
   `SAFETY_AUTO_PAUSED` frame arrives),
2. sends exactly one atomic action (`look_at`, `move_step`, `select_hotbar`,
   `mine_block`, `interact_block`, `use_item`, `window_click`,
   `window_click_batch`, `close_gui`, `stop_all`),
3. verifies the before/after snapshots (position, look, hotbar, inventory,
   container slots, cursor item, target block removal) and feeds failures back
   to DeepSeek as a correction,
4. stops on `stop`/`goal_achieved`, the step budget or repeated failures.

## Tests

```powershell
$env:TMP = "$PWD\.pip-cache\tmp"   # only needed by the Windows sandbox used during development
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe scripts\self_check.py
```

The suite includes a real in-process WebSocket fake of `LocalNettyServer`
(`tests/mock_bridge.py`) so hello frames, `reqId` correlation, asynchronous
`MANUAL_OVERRIDE_CHANGED` / `SAFETY_AUTO_PAUSED` handling, GT tool durability
compression and DeepSeek configuration can be exercised without Minecraft.

> Local sandbox note: `ai-brain/.venv/Lib/site-packages/sitecustomize.py`
> (git-ignored, generated by the sandbox) relaxes `os.mkdir(..., 0o700)` to
> `0o755` so `tempfile`/pip/pytest work under the ACL-based Windows sandbox on
> this machine. It is not needed on a normal machine.
