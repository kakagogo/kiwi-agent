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
- 横幅将随 tools/workspace 落地增加 `workspace:` 行：无效时换黄字警告（盘根/
  家目录/home 包含），非 git 仓库加"改动不易回退"提示——给人看，不拦截启动。
- 确认门 approver 已落地：y/n/a 面板（完整命令不截断，content/new_string 超
  1000 字符时折叠并指向 git diff），'a' 的会话记忆住 approver 闭包；审批事件
  走 `_observer` 的 "gate" 分支（显示 `gate - <tool> <decision>`）。

### tools/workspace — 代码能力（写代码 / 文件操作 / 执行测试）
**状态**：已实现（2026-12-02，27 测试通过）

**目标**：kiwi 能写代码、自己做文件操作、在受控环境执行测试代码。

**三档安全**（设计语言 4 的展开）：

| 档 | 内容 | 何时启用 |
|---|---|---|
| 一 | workspace 边界 + 路径越狱检查 + 子进程护栏 | 现在，防模型犯错 |
| 二 | 确认门：ToolRegistry.execute 处注入式 gate，执行前问人 | 二期（设计定稿见下） |
| 三 | 容器/VM 真沙箱（run_command 实现换成 `docker run`） | 跑不可信第三方代码、服务化时 |

**工具清单**：`read_file` / `write_file` / `edit_file` / `list_dir` / `run_command`，
全部锚定 workspace 目录。新文件 kiwi/tools/workspace.py，注册进 build_registry
（设计语言 2、3）。

**workspace 边界（2026-12-02 定稿）**：文件操作的 jail 根，**每次启动决定**，与
home（全局状态，固定）相对——一个 kiwi、多个工作区。用户决策：KIWI_HOME 留在
kiwi 仓库内（全局数据与源码同根，便于同处查看），不迁出。

**来源与有效性**（启动时算定一次存入 Settings，此后永不重算）：
- 优先级：`KIWI_WORKSPACE` > 启动 cwd；默认 ws = 项目根本身，不再挖子目录
- **过大（盘根/UNC 根 `ws.parent == ws`、用户家目录）→ 五个工具整体不注册**：
  模型不知道文件工具存在，横幅黄字给人解释与出路
- **home ⊆ ws → 五个工具整体不注册**：防 kiwi 用文件工具直改
  state.db / SOUL.md / traces，绕过 memory 层校验。当前布局下即"仓库内启动 kiwi"
  ——接受此代价（开发 kiwi 用 Claude Code 等外部工具）；正因此 `_safe_path`
  不需要 home carve-out，安全逻辑更少
- `KIWI_WORKSPACE` 指向不存在的目录 → 拒绝，不静默 mkdir：typo 会静默通过、
  产物写进拼错的目录，配置错误要响
- 有效时 `_safe_path` 纯 jail：`(ws / path).resolve()` 后 `is_relative_to(ws)`，
  越界抛错、以文本返回给模型自纠；绝对路径、`..`、符号链接均过不去；工具输出
  带 resolve 后的真实路径（设计语言 7）

**护栏二（run_command）**：`subprocess.run` — `cwd=workspace`、`stdin=DEVNULL`、
`timeout=KIWI_RUN_TIMEOUT`（默认 30s，env 旋钮）；超时回
"(still running after Ns — likely interactive; stopped)" 告知原因与方向，另捕
OSError（启动失败）给友好文本。输出全文落盘 run.log，给模型的是**尾部**
（traceback 在尾部；人翻日志看头部，各取所需）。环境清洗：无条件剥 `KIWI_*`
（API key 不入子进程）；`KIWI_RUN_ENV_DENY`（逗号分隔 denylist）供宿主声明机密
——调用时读而非 import 时读，denylist 变量自身不剥（嵌套调用继承策略）。
网络不限制，如实告知。

**确认门（档二，2026-12-02 定稿）**：解决"圈内的动作后果"——run_command 一旦
运行，网络/子进程/任意副作用都拦不住，而 observer 是执行时围观、拦不住。门 =
执行前的人工批准，只装在少数工具上。

- **位置：ToolRegistry.execute**。它是全部工具调用的唯一窄口（loop 对每次调用
  只做 tools.execute），门无法被绕过、对将来的新工具自动生效；此处 (name, args)
  已解析、fn 未执行，时机恰好；execute 本来就把一切结果变成字符串回给模型
  （execute_tool_safely 模式），denial 只是又一种字符串，loop 零改动（设计语言
  2）。排除项：tool.fn 内（靠每个实现自觉、会腐烂，且 input() 穿透网关抽象——
  内层依赖外层环境）；loop（职责不该归它，且其 notify 是单向通道、收不了答复）；
  gateway（不在调用链上，策略进表现层会每网关复制一份）
- **机制**：ToolRegistry 注入 `gate: (name, args) -> bool`；execute 在 fn 之前查
  gate，False → 返回 "user declined to run '{name}' — do not retry the same
  call; adjust the approach or ask the user." 给模型自纠。approver 由网关构造、
  经 app 注入——与 observer 同缝、同依赖倒置（区别：notify 单向发事件，gate 发
  问题收布尔），会话级、构造时注入；'a'（本会话免问）的记忆住网关的 approver
  闭包，不进策略层
- **清单（按工具名精确匹配，默认 `KIWI_APPROVE=run_command`）**：run_command
  必问——唯一逃逸 jail 的工具；write/edit 默认不问（jail + git diff + 实时
  observer 三层保险，逐文件 y/n 会打断多步工作）；**workspace 非 git 仓库时
  write_file/edit_file 自动加入清单**——失去可回退保险则写前问人，与横幅提示
  是同一逻辑的两半；read/list 永不问
- **细节**：审批面板显示完整命令**不截断**（它是最后一道人眼，截断可藏私货；
  observer 侧可以截）；Ctrl+C 在提示处 = 拒绝（安全默认，turn 继续）；'a' 之后
  调用照常过 observer 与 trace；run_command 的 description 写明"调用前需用户
  批准"——模型能提前打招呼、被拒时不茫然重试

**edit_file 形态（2026-12-02 定稿）**：B（old/new 精确替换）为主，A（整文件
write_file）保留给新建与整体重写，C（diff 补丁）否掉——模型产出行号级精确 diff
错误率高、部分应用失败难恢复（业界 agent 均从 diff 退化为 search/replace）。
B 的核心性质：old_string 逐字匹配且唯一 → 编辑要么干净成功要么响亮失败，无模糊
合并即无静默漂移；且 exact match 结构性地排除盲改（不读文件就写不出 old_string）。
实现四条：① 不唯一时报错并给出现次数（0 次 → 先 read；N 次 → 加上下文或
replace_all），错误信息即导航；② `replace_all` 默认 false，保留给全文件重命名
类场景；③ 读、匹配两侧做 CRLF/LF 归一化（Windows 项目是 \r\n，不归一则 \n
永远匹配不上）；④ 空 old_string 报错，新建走 write_file。注脚：read_file 对
超大文件截断（给头部 + 提示用 list/edit 定位），细节实现时定。

**schema 措辞（2026-12-02 定稿）**：description 是模型每次调用都重读的契约
（schemas() 每轮重发）。六条原则：① 正负向都写（何时用我 + 何时该用别的）；
② jail 形状写进 description（相对路径、越界被拒）——模型首次调用前就懂沙箱；
③ 匹配语义写在参数 description 里，不藏在代码注释；④ 危险工具写明门槛与后果
（需批准 / 超时 / 输出去向）；⑤ 短，每个几句话；⑥ 沿用现有腔调：行为陈述 +
结果处置。五个工具的 description 草稿全文：

> read_file: "Read a text file from the workspace. path is relative to the workspace root; paths outside it are rejected. Read a file before editing it — edit_file requires exact text from the real file. Returns the full content."
>
> list_dir: "List files and subdirectories under a workspace path, with sizes. Use to discover structure before reading. Returned paths are relative to the workspace root — pass them back to the other tools unchanged."
>
> write_file: "Create a new file or completely replace an existing one. content must be the complete final file. To change part of an existing file, prefer edit_file — a full rewrite can silently alter untouched lines."
>
> edit_file: "Replace exact text in an existing file. old_string must match the file verbatim (including whitespace) and appear exactly once, unless replace_all is true. On mismatch the error says the occurrence count — read the file and adjust. Prefer over write_file for partial changes."
>
> run_command: "Run a shell command with cwd = workspace root. Requires user approval — a y/n prompt appears before it runs. Returns the tail of stdout+stderr (full output in run.log); times out after KIWI_RUN_TIMEOUT (default 30s). For tests, builds and running programs — use read_file/list_dir for exploration."

**配置**：Settings 加 `workspace` 字段；`KIWI_WORKSPACE` / `KIWI_RUN_TIMEOUT` /
`KIWI_RUN_ENV_DENY` 登记 .env.example（设计语言 6）。横幅加 `workspace:` 行，
无效时换黄字警告；非 git 仓库加一行"改动不易回退"提示，不拦截。

**已知残留风险**：ws=仓库根时模型可 read_file 读 .env，密钥明文进 traces
（密钥本就在 kiwi 进程环境里，非新泄露）。暂不建机制；将来要收，方向是
tracer 落盘前脱敏，不是 .env 黑名单。（2026-12-14 已收：方向改为**外部出口**
脱敏——本地账本保留全量供审计，KV 行形状规则 + redact() 收在 ops/otel 导出
边界，见 ops/redact + ops/otel 小节。）

**平台现实**：Windows 无廉价 OS 级隔离；Docker 路线 = WSL2 + Docker Desktop，
违背 zero-setup，故第三档只留缝、不实现（设计语言 5）。

**未决问题**：无——工具形态与措辞均已定稿，可进实现。

**参考**：waku-agent（X:\waku-agent\waku\tools\workspace.py）的委托式实现——
抄其细节（DEVNULL、疑似交互判定、denylist 模式、tail 截断）；不抄其委托模式与
"模型路径不设 jail"（kiwi 是进程内工具，必须比它严）。

### ops/tracing — trace 与用量账本
**状态**：已实现（本节随 2026-12-08 事件协议调整首次登记）
- 每回合一个 trace（`<home>/traces/<date>.jsonl`，可重置）+ 永久用量账本
  `usage.jsonl`（永不重置）；Tracer 兼作 loop Observer（设计语言 7）。
- **双出口契约（2026-12-14）**：本地 JSONL / usage 原文落盘（全量审计账本，
  永不掩码）；出机器的字节走 ops/otel.py，先过 ops/redact 再编码。Tracer
  仅在 KIWI_OTEL_ENDPOINT 非空时构造 OtelExporter。详见 ops/redact + ops/otel。
- **observer 事件协议（2026-12-08 定稿，适用一切事件类型）**：事件是两层——
  外层 `type` 标识事件类型（llm / tool / gate / consolidation / text /
  turn_start / turn_end），内层 `caller` 标识发出方。llm 事件的 caller 取值：
  `loop`（循环自身调用）、`final`（限次后 tools-off 收尾）、`gate` /
  `consolidation`（`metered()` 包裹的旁路调用）。内层字段禁用 `kind`：该词已在
  外层 type、provider wire format（loop/models.py）、记忆条目
  （tools/memory_admin.py）多处占用，且曾与外层嵌套歧义（`type:"gate"` 的决策
  事件 vs `type:"llm"`、`caller:"gate"` 的调用事件）。usage.jsonl 的列名同为
  `caller`（2026-12-08 二次定稿）：全项目一致性优先于账本新旧行 schema 一致；
  此前的旧行仍是 `kind`，文件不回写，读方按 `row.get("caller") or
  row.get("kind")` 兼容。

### ops/redact + ops/otel — 外部出口脱敏与 OTLP 导出
**状态**：已实现（2026-12-14，feature/privacy-redaction）

**目标**：事件出机器（OTel 后端 / langfuse）前脱敏，本地审计账本保持全量。

**两出口两政策**（本功能的核心决定，经四轮设计讨论定稿）：
- **本地 JSONL（traces/ + usage.jsonl）原文落盘，永不掩码**——chat_log 被
  tool_note 剪短、prompt 被 shrink_seen 剪过之后，它是唯一无损记录（tracer
  契约 "nothing is lost to the person"）；掩码它 = 毁掉事后审计。本地文件的
  读者就是机器旁边的人（设计语言 4），掩码零增益。
- **出机器的字节全部先过 redact()**（含对话 user_message/reply——贴进聊天的
  密钥不能明文出机器），OTel 后端上零明文。
- 演进记录：waku 式按字段掩 → "对话是否豁免"三轮讨论 → 终态：豁免按**出口**
  划分（本地全豁免 / 外部无豁免），豁免清单概念整体消失，策略成为出口的纯
  函数。豁免的判据链条：诞生可见性决定豁免候选（人已完整过目的字段才有资格），
  出口读者决定豁免保留（本地保留、外部不保留）。

**redact（kiwi/ops/redact.py，检测器，零旋钮）**：
- 两信号随数据走、与位置无关（表 vs 全量走查的结论：映射表只在检测器对普通
  文本误报时才需要；只密钥检测内容条件化，表溶解）：① 形状——sk-/pk-/rk-、
  gh[pousr]_、github_pat_、AKIA、xox、JWT、Bearer 头、**KV 行**（api_key|
  secret|token|password|passwd|authorization + `[:=]` + ≥8 字符；堵 .env 经
  read_file 进 trace 的通道——waku 没有这条是因为它没有读文件工具，kiwi 有）；
  ② 键名——去分隔符后子串 search（authorization|apikey|token|secret|password|
  passwd|cookie|credential|privatekey|accesskey|xapikey|bearer），命中整值
  `***`，空值（None/""）不掩。
- redact 永远克隆、不改共享 dict（同一事件对象也进 state.db——原地改会把
  `***` 污染进记忆库，consolidation 会从掩码文本里蒸馏出废料事实）。
- 误杀哲学：`token: budget_exceeded` 这类普通词组也掩——丢一句调试文本是小
  代价，密钥进第三方后端是永久损失（over-mask 是安全侧）。
- 已知盲区：无前缀未知形状密钥（唯一解法 = 往形状库加规则——清单在正则表，
  不在调度表）；email/手机号等 PII 不在范围内（范围决策：只密钥；将来要收
  也是往形状库加规则，只影响外部出口）。

**otel（kiwi/ops/otel.py，opentelemetry SDK 导出，可选依赖）**：
- **推翻同日上一版"零依赖手写 OTLP/JSON"**（对照 X:\Langfuse学习\backend_agnostic
  后定）：SDK 承担 OTLP 编码/批量/重试/协议合规，规范演进不随人；且参考项目
  在真 langfuse-lite 上实证过渲染与成本推算，手写版只对过假 HTTP 端点。代价
  （新依赖链）用可选依赖护栏锁住：pyproject `[otel]` extra + 懒加载 + 缺包
  降级为纯 JSONL（waku 同款），基础安装仍零依赖（设计语言 1 精神保留）。
  只装 HTTP exporter——langfuse 与 Phoenix(OTLP/HTTP :4318) 通吃，**不引
  grpcio**；OtelExporter 对外接口（start_turn/span/end_turn/close）与手写版
  完全一致，tracing.py 零改动——出口 seam 兑现。
- 旋钮（generic，面向任意 OTLP 后端，设计语言 6）：KIWI_OTEL_ENDPOINT（空=关，
  须完整 /v1/traces URL）/ KIWI_OTEL_BEARER / KIWI_OTEL_HEADERS（k=v,k=v）。
- 数据模型：一个 turn = 一条 OTel trace（trace_id 由 SDK 现生成，kiwi.turn_id
  属性保留与本地账本的关联）；turn_start/end → 根 span（agent），llm →
  generation、tool → tool、其余 → span（**双类型标签**：openinference.span.kind
  + langfuse.observation.type——后者经参考项目实证渲染 GENERATION/TOOL/AGENT，
  Phoenix 忽略不认识的那半），GenAI semconv（gen_ai.request.model、
  gen_ai.usage.* 等），其余字段 kiwi.* 平铺、非标量 json.dumps。事件是事后
  汇报：子 span 开启即关、数据在 attributes，父挂根 span 的显式 context。
- 生命周期：BatchSpanProcessor 批量导出、end_turn 不做同步 flush（网络差不卡
  终端）；atexit force_flush + shutdown 尽力 drain。失败语义：SDK 内部处理，
  缺包降级 no-op——本地 JSONL 是 ground truth，这只是视图。

**不做什么**：不掩本地三样（JSONL / usage.jsonl / state.db 记忆链路——脱敏
记忆 = 自废记忆）；不做 PII 检测；不做 langfuse 专用适配（generic OTLP 旋钮
已覆盖）；不做导出重试策略（SDK 批处理器内建，kiwi 不管）。

**参考**：waku-agent 的 observability.redact（两信号、`***`、克隆语义照抄；
其 user_message 原文进 OTel span attributes——kiwi 不能抄，外部出口必须全
掩）；X:\Langfuse学习\backend_agnostic（防腐层 mapping 独立成文件的原则、
langfuse.observation.type 实证、双类型标签；其单闸门掩码——JSONL 也掩——
不抄，kiwi 走双出口审计契约）。

## 三、变更登记

| 日期 | 模块 | 内容 | 状态 |
|---|---|---|---|
| 2026-12-02 | gateway/cli | 启动横幅：ASCII logo + 绿渐变，零新依赖 | 已提交 0a3e297 |
| 2026-12-02 | tools/workspace | 代码能力工具集 + 双护栏，设计定稿 | 设计定稿，未实现 |
| 2026-12-02 | tools/workspace | 护栏一定稿：ws=cwd 来源两级、过大/含 home 整组不注册；护栏二吸收 waku 细节（DEVNULL、denylist、tail 截断）；KIWI_HOME 不迁出仓库 | 设计定稿，未实现 |
| 2026-12-02 | tools/registry + tools/workspace | 确认门定稿：execute 处注入式 gate（窄口唯一、loop 零改动），approver 由网关注入（依赖倒置），清单按工具名精确匹配、默认 {run_command}、非 git 时自动加写工具 | 设计定稿，未实现 |
| 2026-12-02 | tools/workspace | edit_file 形态定稿（old/new 精确替换为主、diff 否决）+ schema 措辞六条原则与五工具草稿；未决问题清零 | 设计定稿，可进实现 |
| 2026-12-02 | config + tools/workspace + tools/registry + app + gateway/cli | 全套实现：workspace 字段与来源解析、五工具、jail、workspace_usable 两大拒绝族、run 护栏（cwd/DEVNULL/timeout/env 清洗/run.log+tail）、gate 与 approver、横幅 workspace 行；27 测试通过 | 已实现，待提交 |
| 2026-12-08 | ops/tracing + loop/agent | observer 事件协议定稿并登记：llm 事件内层 kind → caller（消解与外层 type 的嵌套歧义），loop 自身调用补 `caller:"loop"` 使协议统一，usage.jsonl 列名保留 `kind`（append-only 不改列） | 已实现，待提交 |
| 2026-12-08 | ops/tracing + tests | 推翻上一行"账本列名不动"的决定：usage.jsonl 列 kind → caller，与事件协议全项目统一；代价是旧行仍为 `kind`（文件不回写），读方 `get("caller") or get("kind")` 兜底 | 已实现，待提交 |
| 2026-12-14 | ops/redact + ops/otel + ops/tracing + config | 外部出口脱敏定稿并实现：两出口两政策（本地 JSONL 全量豁免=审计账本契约，redact() 只住 OTLP 导出边界），检测器形状+键名+KV 行、零旋钮、克隆式；设计讨论推翻 waku 的"按字段掩 + 对话豁免" | 已实现，待提交 |
| 2026-12-14 | ops/otel + pyproject | 推翻同日上一行的零依赖手写 OTLP/JSON：对照 backend_agnostic 学习项目改走 opentelemetry SDK（[otel] 可选 extra + 懒加载 + 缺包降级纯 JSONL；HTTP exporter 通吃 langfuse/Phoenix 不引 grpcio；双类型标签加 langfuse.observation.type；OtelExporter 接口不变、tracing.py 零改动） | 已实现，待提交 |
