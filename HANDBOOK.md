# Kiwi 设计手册

本手册是项目的唯一设计登记处。**后续所有模块的修改与新增，都必须在这里记录**：
先在[变更登记](#三变更登记)表里立一行，再在[模块登记](#二模块登记)里写对应小节——
新模块新建小节，已有模块追加进既有小节。写清做了什么、为什么、不做什么。

---

## 一、设计语言

全项目通用的判断依据。任何设计讨论先对照这八条；冲突时，按编号靠前者胜出。

1. **一下午能读完。** 这是 pyproject 描述里的承诺。新增能力不加框架、不加依赖层；
   标准库 + 现有依赖（anthropic / openai / rich）能解决的，不引入新包。
2. **不动 loop。** kiwi/loop/agent.py 是"全部秘密"，能力扩展只发生在 kiwi/tools/
   层，通过 ToolRegistry 注册进系统。loop 永远不为了支持某个工具而改逻辑。
3. **工具是接触世界的唯一途径。** 模型对文件系统、进程、网络的每一次触碰都必须
   经过注册的 Tool——安全边界画在工具层，不在 loop 层。
4. **威胁模型先行。** 先回答"防谁"，再回答"怎么防"。当前答案：本地、个人、人就在
   网关旁边看着 → 主要防模型犯错（写错路径、死循环），不防故意作恶 → 护栏够用，
   真沙箱留给真需要隔离的那天。
5. **留缝不留重。** 每个机制预留一个可替换的函数入口（例：run_command 的实现将来
   可整体换成 `docker run`），但不为未来做提前抽象。缝是一个函数，不是一层接口。
6. **配置即环境变量。** 所有旋钮进 Settings dataclass + `KIWI_` 前缀 +
   .env.example 登记；不引入配置框架。
7. **一切可见。** 新工具自动获得 observer（网关实时显示）与 tracer（JSONL 落盘）；
   工具内部不得私自吞掉行为、绕过这两个观察口。
8. **命令与对话分离。** 网关里 `/xxx` 是网关本地拦截（精确字符串匹配，不经模型），
   其余一切输入一律进 loop。斜杠是约定，不是解析器。

## 二、模块登记

### gateway/cli — 终端网关
**状态**：已实现（横幅改动见提交 0a3e297）
- 本地命令 `/memory`、`/new`、`/quit`、`/exit`：精确匹配，斜杠必须（设计语言 8）。
- 启动横幅：写死 ANSI Shadow 风格块字（`_LOGO_LINES`）+ `_LOGO_FADE` 绿色渐变，
  Panel.fit 包裹，零新依赖（设计语言 1）。home / model / Commands 信息在 logo
  下方，其中 home 一行不得删除。

### tools/workspace — 代码能力（写代码 / 文件操作 / 执行测试）
**状态**：设计定稿，未实现（2026-12-02 定稿）

**目标**：kiwi 能写代码、自己做文件操作、在受控环境执行测试代码。

**三档安全**（设计语言 4 的展开）：

| 档 | 内容 | 何时启用 |
|---|---|---|
| 一 | 路径越狱检查 + 子进程护栏 | 现在，防模型犯错 |
| 二 | 确认门：执行类工具调用前问人 y/n | 可选，二期 |
| 三 | 容器/VM 真沙箱（run_command 实现换成 `docker run`） | 跑不可信第三方代码、服务化时 |

**工具清单**：`read_file` / `write_file` / `edit_file` / `list_dir` / `run_command`，
全部锚定 workspace 目录。新文件 kiwi/tools/workspace.py，注册进 build_registry
（设计语言 2、3）。

**护栏一（路径）**：所有路径经 `(workspace / path).resolve()` 后做
`is_relative_to(workspace)` 检查，越界抛错、以文本返回给模型。绝对路径、`..`、
符号链接均过不去。

**护栏二（执行）**：`subprocess.run` — `timeout=30`（超时捕获并返回友好文本让模型
自行调整）、`cwd=workspace`、stdout/stderr 截断 ~4000 字符（trim.shrink_seen 只裁
历史不裁首次入参，所以工具内部截）、剔除 `KIWI_*` 环境变量（API key 不入子进程，
模型生成的代码会读 os.environ）。网络不限制，如实告知。

**配置**：Settings 加 `workspace` 字段，默认 `home / "workspace"`，
`KIWI_WORKSPACE` 可覆盖，ensure_home 负责 mkdir（设计语言 6）。

**平台现实**：Windows 无廉价 OS 级隔离；Docker 路线 = WSL2 + Docker Desktop，
违背 zero-setup，故第三档只留缝、不实现（设计语言 5）。

**未决问题**（实现前需定）：
- 确认门形态：gateway 拦截 vs 工具内询问
- workspace 位置：`~/.kiwi/workspace`（跟 home 走）vs 项目目录下
- edit_file 形态：整文件重写 vs old/new 替换 vs diff 补丁
- 工具 description 措辞（防模型滥用手上的写权限）

## 三、变更登记

| 日期 | 模块 | 内容 | 状态 |
|---|---|---|---|
| 2026-12-02 | gateway/cli | 启动横幅：ASCII logo + 绿渐变，零新依赖 | 已提交 0a3e297 |
| 2026-12-02 | tools/workspace | 代码能力工具集 + 双护栏，设计定稿 | 设计定稿，未实现 |
