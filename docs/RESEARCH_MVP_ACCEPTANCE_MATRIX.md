# Research Kernel E2E 验收矩阵

状态：`PASS`（2026-10-16，受控端到端验收）。16 项矩阵、21 个附加分支、18 种非法输出分支及认证/凭据扫描全部通过。见[本轮判定](validation/20261016/kernel/verdict.json)与[产物说明](validation/20261016/kernel/README.md)。目标模型以[Research Kernel 架构](RESEARCH_KERNEL_ARCHITECTURE.md)为准；真实平台、真实付费模型和安装版范围分别报告。

## 先列失败方式，再实现

实施前已写 E2E harness、脱敏 fixture 与[未实现时的失败基线](validation/20261016/kernel/red-baseline-verdict.json)，随后改 Schema/业务代码。不得在写代码后补写 unit tests；若必须隔离测试，先列全失败方式及判定，E2E 仍是闭环验收。每个子场景独立记录 `PASS / FAIL / NOT_RUN`，没有产物或只跑 Mock/TestClient 不能标为完整 E2E 通过。

主场景必须达到中高难度：独立后端 OS 进程、真实 HTTP、隔离 SQLite、现有 TaskService/ResultService/Evidence 链路和受控模型 HTTP 端点；两个 ResearchRun `R1/R2`，两个平台、多任务、同一任务同类型的两个 ResultFile，两个文件各有 ordinal 0 与相同外部记录 ID 却有矛盾正文；一项采集部分失败，另有范围外与时间未知记录。执行重复请求、跨研究绑定、源文件 A→B 变化、模型故障、后端进程重启，并在 UI 接入后用真实浏览器完成点击/切换/重载。受控引擎或模型只证明应用链路，不替代真实平台、真实提供商或安装版验收。

## 核心闭环

| ID | 触发与必验结果 | 必须失败的情形 | 状态 |
| --- | --- | --- | --- |
| CF-01 创建 | 用户提交问题与幂等键，服务端创建**同一 `research_runs` 权威**下的显式模式 ResearchRun；旧行默认 legacy，旧创建/DTO/worker 行为不变；同键同请求复用。 | 创建就启动 Agent/采集；显式模式被旧 worker 领取；同键异内容不冲突；同键重放多出一行。 | `PASS` |
| CF-02 规划 | 用户显式触发一次 TEXT_RESEARCH 调用；固定问题、能力快照、时间锚点、实际非秘密参数/allowlist 和预期操作；校验后接受唯一 CollectionPlan，保存 planning ModelRun。 | 模型输出命令、路径、凭据、未知平台/filter 或越界值被接受；重复覆盖计划；默认设置变化使历史计划变样。 | `PASS` |
| CF-03 采集 | 用户显式执行已接受计划；通过既有 TaskService 创建/启动，操作指纹覆盖计划与冻结的实际非秘密参数，按研究 ID 去重；ResultFile/Evidence 归并后才可分析。 | 设置变化或重放改写执行输入；绕过调度/扩大 allowlist；重复爬取；已落盘 pending 任务不能显式继续；部分失败被报为全部完成；未知执行结果自动重爬。 | `PASS` |
| CF-04 绑定 | 自动归并本研究结果，或用户明确选择可证明归属的历史版本；按精确 `evidenceVersionId` 绑定，重复请求不增链接。 | 跨研究版本混入批次后部分写入；用 task/type/ordinal、逻辑 evidenceId 或“最新”代替精确版本；改变 Evidence 历史。 | `PASS` |
| CF-05 分析 | 有合法版本才预留 analysis ModelRun，冻结有序版本/安全投影/提示词与完整性观察；一次有界模型调用，引用仅可来自当次输入。 | 绑定集仍可变化；无证据仍调用模型；源 B 替代 A；工具调用、截断、非法 JSON 或未知引用进入报告；隐式多次调用。 | `PASS` |
| CF-06 报告 | 服务端校验公开输出并渲染 Markdown；Report、成功 ModelRun 和 ResearchRun.completed 同事务提交，列出采集失败、范围与完整性限制；重放只读已有报告。 | 引用缺失版本；完成状态先于报告提交；重启丢失内容/哈希；重放再次付费。 | `PASS` |

## 阻断场景

| ID | 失败方式与可验证判定 | 最少产物 | 状态 |
| --- | --- | --- | --- |
| A-01 归属串线 | R1 用 R2 的 task/dataset/version/modelRun/report ID 查询或绑定；全部安全拒绝且不泄露正文。并发首次绑定同一未归属版本最多一方成功；混合批次整批回滚。 | 归属图、HTTP trace、链接前后行数。 | `PASS` |
| B-01 版本歧义 | F1/F2 的 ordinal 与外部 ID 相同但正文矛盾；报告每个引用只解析到当次 ModelRun 的精确版本、ResultFile 与捕获 hash，重启后一致。 | 两份 fixture、版本/引用 manifest、逐条引用核查。 | `PASS` |
| C-01 历史与当前源 | 捕获 A 后改为同长度/同 mtime 的 B，再分别测试删除/截断；模型只见合法历史 A，当前 observation 诚实显示 changed/missing/保守状态，不回退 raw 或重捕获替代版本。 | A/B 字节 hash、历史快照 hash、当前 observation、模型输入。 | `PASS` |
| D-01 模型超时/未知结果 | 规划与分析各在请求送达后超时或杀后端；ModelRun 为 failed/interrupted，无完成 Plan/Report；重启不自动重发，显式重试创建新 ModelRun。 | provider 接收/计费未知记录、调用计数、新旧 PID 与 DB 状态。 | `PASS` |
| D-02 非法输出 | 分别返回非 JSON、结构错误、越界字段、合法 JSON 混入未知/R2 引用、tool_calls、非 COMPLETE finish、超长文本；每支都无 completed 报告且错误不泄密。 | 各分支公开响应 hash、引用检查、无目标写入证明。 | `PASS` |
| E-01 重启与采集窗口 | 新 OS 进程读取同一 DB：完成资产 ID/hash 一致；pending 未入队可显式继续；active/未知结果不自动重爬；capture 未确认不可分析。 | 前后 PID/DB 标识、HTTP 状态、任务/结果/调用次数。 | `PASS` |
| F-01 旧模式兼容 | 同库运行旧 Agent 研究与显式研究；旧行 mode 默认、旧 `research_<uuid>` ID/DTO、cancel/resume、预算、allowlist、幂等和恢复保持契约；显式模式不进入旧 worker。 | 两种模式 API trace、旧行/任务/Evidence hash。 | `PASS` |
| G-01 Schema 与清理 | fresh/真实旧结构 fixture 升级、重复启动、升级中断、离线备份/回退/再升级；按最终审核的下属表与实际版本验证原子性、FK、旧数据不变。活动模型/采集期间清理阻断，从活动检查到删除完成须阻止新研究动作登记；静止后引用无悬挂。 | 测试库备份/hash、schema/FK 检查、故障注入与清理 trace。 | `PASS` |
| G-02 并发与范围 | 同一研究并发 plan/collect/bind/analyze；只提交一次成功目标，analyzing 后绑定冻结。现有 crawler 无通用时间过滤参数：只按已采样记录的明确发布时间本地筛选，未知时间不猜测，报告不得声称平台时间段完整覆盖；缺证据、范围外、部分任务失败和截断也需说明。 | 请求时间线、操作计数、输入选择/排除清单、报告限制。 | `PASS` |
| G-03 安全与 UI | 认证、路径、凭据和隐藏推理 canary 不泄露；模型无 crawler/工具/DB 权限。真实浏览器快速切换 R1/R2、重载和后端重启后仍显示正确报告与精确引用。 | 脱敏 trace、canary 扫描、DOM 步骤/截图及新旧进程标识。 | `PASS` |

## 可重复产物与完成门禁

每次 E2E 在独立 `data/research-mvp-e2e/<run-id>/` 保存运行命令、Git/源码指纹、脱敏 fixture/故障时机、实际随机 ID 映射、API trace、ResearchRun→Plan→Task→ResultFile→EvidenceVersion→ModelRun→Report 关系、实际安全模型输入与引用核查、报告及文件 SHA-256、旧/新进程与同一 DB 对照、各断言状态和清理结果。失败运行也保留；不保存 token、cookie、授权头、隐藏推理或原始 provider 错误。重复运行要求关系与哈希可核验，不要求重新采集网站或模型文本逐字相同。

用户已授权按单 ResearchRun 根实施重构。上表结果由本轮独立 OS 进程、真实 HTTP、隔离 SQLite、受控模型 HTTP 服务与 Chromium UI 验证；验收时的原始契约已保存在 [contract-at-run.md](validation/20261016/kernel/contract-at-run.md)，其 SHA-256 与 verdict.matrixSha256 一致。

重启恢复区分三类：尚未入队的 pending 等待显式继续；此前已明确入队但尚未执行的 queued 可沿用既有队列恢复；active/未知执行结果不得自动重爬。持久化取消会停止排队子任务。时间范围只筛选已采样记录，未知发布时间与范围外记录明确排除，报告保留部分失败和完整性限制。

本轮无真实第三方平台账号、付费模型调用或安装包交互验收。这些覆盖继续保持 `NOT_RUN`，不得从受控 fixture 推导其可靠性。
