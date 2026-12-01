# Kiwi — 一个最小、透明、本地优先的 agent 原型

仿照 [waku-agent](https://github.com/ShenSeanChen/waku-agent) 的模块设计与文件排布改造的学习项目:harness + loop + memory,代码一个下午就能读完。

## 快速开始

```bash
uv sync
cp .env.example .env      # 填入任意一家 provider 的 API key
uv run kiwi               # 或 uv run main.py
```

命令:`/memory` 看记忆快照 · `/new` 新开对话 · `/quit` 退出。

## 架构 — 装配图在 [kiwi/app.py](kiwi/app.py)

```
config → db → tools → memory → session → loop
```

| 模块 | 文件 | 作用 |
| --- | --- | --- |
| 配置 | [kiwi/config.py](kiwi/config.py) | 全部旋钮 = 环境变量(`KIWI_*`),home 默认 `~/.kiwi` |
| 存储 | [kiwi/db.py](kiwi/db.py) | 一个 `state.db`:facts/episodes/chat_log/calendar_events,FTS5 全文索引 |
| 循环 | [kiwi/loop/agent.py](kiwi/loop/agent.py) | **THE LOOP**:observe → reason → act → repeat,两条 guardrails |
| 模型 | [kiwi/loop/models.py](kiwi/loop/models.py) | 一张 provider 表(两种 wire format),OpenAI 兼容适配器约 90 行 |
| 裁剪 | [kiwi/loop/trim.py](kiwi/loop/trim.py) | 已读过的长 tool 结果,在后续每轮调用前截短 |
| 会话 | [kiwi/runtime/session.py](kiwi/runtime/session.py) | 工作记忆装配:SOUL.md + 门控记忆 + skills + 滑动窗口历史 |
| 记忆 | [kiwi/memory/](kiwi/memory/) | 三层记忆 + 两个管理 agent |
| 工具 | [kiwi/tools/](kiwi/tools/) | registry 模式:name + schema + fn,工具报错不炸循环 |
| 追踪 | [kiwi/ops/tracing.py](kiwi/ops/tracing.py) | 每轮一个 JSONL trace + 永久 token 账本 usage.jsonl |
| 网关 | [kiwi/gateway/cli.py](kiwi/gateway/cli.py) | 只搬运文本;`rich` REPL,可实时看到 tool/gate 事件 |

## 记忆 = 三层 + 两个 agent

- **semantic** — facts 表(FTS5 关键词检索,中文 CJK 分词已处理):哪些是持久为真的
- **episodic** — episodes 表:什么 happened,什么时候
- **procedural** — `SKILL.md` 渐进披露:先扫 frontmatter,命中才加载正文

两个管理 agent:
- **retrieval gate**(hero moment):小模型先判断"这条消息需要查记忆吗",不是每轮都查
- **consolidation**:每 N 条对话才运行一次,小模型提炼 facts + episode,带三层确定性过滤(`is_ops_state` / `is_memory_state` / `restates`)

## 与 waku 相比的取舍(原型)

- 去掉 hosted platform / MCP bridge / graph workflows / dashboard / evals / 报告流水线
- 日历只落本地 SQLite(无 Apple/Google 同步);memory 无外部同步
- 追踪只保留 JSONL + token 账本(无 OTel);provider 表内联在 models.py(无 providers.toml)

保留的核心设计:单一 while 循环 + 两条 guardrails(自然停止 / 迭代上限后一次 tools-off 收尾)、双 wire format 适配、FTS5 三层记忆、检索门控、滑动窗口 + trim、透明追踪。
