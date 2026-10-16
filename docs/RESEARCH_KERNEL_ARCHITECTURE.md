# Research Kernel Architecture — Phase 0.5

冻结日期：2026-10-12（Asia/Shanghai）。适用项目：MediaCrawler-Desktop，个人研究基础设施。**本文保留冻结时的架构决策与实施前基线。** 文中的“当前”“尚未实施”均指冻结时；2026-10-14 的实现状态见[架构](ARCHITECTURE.md)，数据库/API 变更见[控制平面](API_CONTROL_PLANE.md)，实际验证结果见[验收矩阵](RESEARCH_MVP_ACCEPTANCE_MATRIX.md)。后续用户已明确授权继续整个项目重构，冻结时的 Phase 1 待确认状态不再是执行阻塞。

## 1. 目标架构与唯一权威

```text
Question → ResearchRun → CollectionPlan → Task → ResultFile
                                             → EvidenceVersion → ModelRun → ResearchReport
```

**ResearchRun 是唯一管理研究状态的根对象。** `research_runs.id` 是研究身份，`ResearchService` 与其 repository 是研究状态的唯一写入边界。Question 是 ResearchRun 的字段。普通 `Task` 只管理一次 crawler 执行；`ResultFile` 只管理一次结果文件实例；两者不能决定研究是否完成。计划、证据绑定、模型调用和报告的状态均从属于同一个 ResearchRun，不再引入独立的 `Research` 或 `ResearchTask` 状态机。

这一决策取代旧 Phase 0 草案中“新建 `ResearchTask` / `research_tasks`，与 N08 `ResearchRun` 并存”的**拟议部分**。旧草案不能作为 Phase 1 Schema 的执行清单；Evidence 精确版本、显式动作、失败恢复与 E2E 门禁以本文和[验收矩阵](RESEARCH_MVP_ACCEPTANCE_MATRIX.md)为准。旧入口、已有 `research_runs` 行和 `research_attempts` 行需保留兼容，不能把已存的 Agent 研究伪装成新显式流程。

当前代码已存在 ResearchRun、ResearchAttempt、CrawlerTask、TaskResult、ResultFile、EvidenceVersion、内存 AnalysisResult / ReportResult；**CollectionPlan、ModelRun、持久 ResearchReport 尚不存在**。`ResearchTaskSummaryResponse` 仅为 API 统计 DTO；`ResultDataset` 与 `datasetId` 是 ResultFile 的展示名称，并非研究 Dataset 平台。[代码依据：ResearchRun](../backend/research.py#L103)、[ResearchAttempt](../backend/research.py#L133)、[CrawlerTask](../backend/task.py#L51)、[ResultFile / ResultDataset](../backend/result.py#L65)、[AnalysisResult / ReportResult](../backend/analysis_service.py#L66)、[API DTO](../backend/api.py#L275)。

### 目标实体契约

| 对象 | 职责与生命周期 | 数据来源 | 所属服务 | 持久化 |
| --- | --- | --- | --- | --- |
| **ResearchRun** | 保存问题、研究级状态、当前阶段、执行模式、归属、时间和错误；创建 → 显式步骤 → 完成/失败/取消。只有它可决定整体研究状态。旧 Agent 模式仍走旧 worker。 | 用户问题与服务端生成的 ID；计划/采集/分析状态由服务端核对后更新。 | `ResearchService` + `SQLiteResearchRepository`。 | **是**；复用 `research_runs`，Phase 1 只加兼容字段和约束。 |
| **CollectionPlan** | 一份被接受的有界采集意图；建议 → 服务端验证并接受 → 冻结。失败建议不成为已接受计划；MVP 每个 ResearchRun 最多一份已接受计划。 | 用户目标、既有平台能力和可选的单次文本模型规划；服务端解析参数、固定绝对时间范围/时区、allowlist 和操作指纹。 | `ResearchService` 编排；具体采集仍由 `TaskService` 执行。 | **是**；ResearchRun 下属记录，不是第二个研究根。 |
| **Task** | 一次 crawler 操作；pending → queued → starting/running → completed/failed/cancelled，由现有 scheduler 管理。ResearchRun 仅通过 `research_id` 归属和操作指纹引用它。 | 已接受计划映射成既有 `CrawlerRequest`，或现有手工任务。 | `TaskService` / `TaskRepository` / scheduler。 | **是**；现有 `crawler_tasks`。 |
| **ResultFile** | 一次任务产生的具体文件实例和记录范围；完成采集后被发现，所属 TaskResult 可显示 missing/partial 等结果状态。`datasetId` 指它的 `id`。 | ResultService 的任务前后快照与结果发现。 | `ResultService` / `SQLiteResultRepository`。 | **是**；现有 `result_files`。 |
| **EvidenceVersion** | 某个 ResultFile 中一条记录的捕获时历史安全快照、精确版本 ID、来源与指纹；捕获后不更新版本内容。当前源验证是分离的可变观察。 | 现有 Evidence capture，由 Task/ResultFile 及受控读取确定。 | 现有 Evidence* 服务与 repository；Research 只能绑定/读取。 | **是**；现有 `evidence_versions`，不重写。 |
| **ModelRun** | 一次有界 ModelAdapter 调用的账本；预留/running → completed/failed/interrupted。记录 purpose（planning/analysis）、公开模型路由、实际安全输入 manifest/哈希、输入版本有序列表、结果引用、用量及安全错误。未知远端结果不能自动重试。 | 已验证问题或受控读取的 EvidenceVersion 安全投影；模型公开响应。规划时尚无 EvidenceVersion，可只有问题和能力快照。 | `ResearchService` 编排，复用 `ModelSettings` / `ModelAdapter`；Analysis 校验仅提供可复用规则。 | **是**；Phase 1 的下属记录。 |
| **ResearchReport** | 一份可读、可追溯的研究成品；仅在 analysis ModelRun 成功、引用和公开输出校验通过后生成，持久保存后只读；MVP 每个 ResearchRun 最多一份完成报告。 | 成功 ModelRun 的经验证公开输出、冻结输入清单、计划与采集覆盖/限制；服务端渲染 Markdown。 | `ResearchService` 提交；独立的报告渲染逻辑可作为纯函数。 | **是**；Phase 1 的下属记录。 |

`ResearchAttempt` 是**已存在的旧 Agent 执行审计**，随旧 ResearchRun 保留；它不参与新 Kernel 的七对象关系，不转换成 ModelRun。`TaskResult`、`ResultDataset`、`AnalysisResult`、`ReportResult` 是现有结果/展示/临时分析契约，仍可服务旧功能，不成为研究状态根，也不被误称为新增 Kernel 对象。

## 2. 当前对象关系与生命周期

```mermaid
flowchart LR
    Q[Question] --> RR[ResearchRun<br/>research_runs]
    RR -->|1:N 旧 Agent 执行| RA[ResearchAttempt<br/>research_attempts]
    RR -->|research_id 归属| T[CrawlerTask<br/>crawler_tasks]
    T --> TR[TaskResult<br/>task_results]
    TR --> RF[ResultFile<br/>result_files]
    RF --> EV[EvidenceVersion<br/>evidence_versions]
    RF --> AS[AnalysisService<br/>按 task/dataset 读取]
    EV -.->|managed 结果受控投影| AS
    AS --> AR[AnalysisResult<br/>进程内缓存]
    AR --> REP[ReportResult<br/>进程内返回]
    RR --> AG[AgentRuntime<br/>旧自动循环]
    AG --> T
```

当前 `ResearchService.create()` 创建 queued ResearchRun 并交给后台 worker；worker 创建 ResearchAttempt，选 `TOOL_AGENT` 模型并驱动 AgentRuntime，Agent 的 ToolRegistry 可以创建采集任务、查询结果和调用分析/报告工具。启动时 ResearchService 恢复 queued/cancelling 与中断状态。ResearchRun 的 `result_text` 是 Agent 输出文字，**不是持久 ResearchReport**。[ResearchService 创建/恢复](../backend/research.py#L718)、[worker 执行](../backend/research.py#L930)、[ToolRegistry](../backend/tool_registry.py#L135)、[现有 Research API](../backend/api.py#L915)。

当前状态主要沿 `queued → running → completed/partial/failed` 流转；取消经过 `cancelling → cancelled`，中断可转 `paused`，符合预算/连接条件的 `paused` 或 `partial` 才能显式 resume 回 queued。`phase` 记录 planning/collecting/reporting/budget_reached；这些是旧 Agent 研究语义，不能不加区分地作为新显式研究的阶段表。[当前状态与阶段](../backend/research.py#L60)、[续跑门禁](../backend/research.py#L841)。

Task 的执行状态只由 `CrawlerTask` 和 `TaskScheduler` 管理；TaskRepository 已有 `(research_id, operation_fingerprint)` 去重和可选旧 ResearchRun running 门禁。Task 完成后 ResultService 发现 ResultFile、保存 TaskResult，并尝试捕获 Evidence；捕获失败不抹掉结果元数据。ResultFile 的 `evidence_mode` 是 managed/legacy 读取分类权威；managed 读取经 manifest 和 EvidenceRead 安全投影，不能回退原始文件。[任务去重](../backend/task_repository.py#L209)、[任务创建](../backend/task_service.py#L542)、[结果与捕获](../backend/result_service.py#L117)、[受控读取](../backend/result_service.py#L232)。

现有 AnalysisService 以 taskId/datasetId 分页读取当前可见结果，来源引用允许没有 EvidenceVersion ID；AnalysisResult 最多缓存 64 条，ReportResult 随调用返回，重启后不能靠它们复原研究报告。它已有安全输出校验和模型适配器，但其分块/综合/报告可能产生多次模型调用，所以**不能直接当作一条可重放 ModelRun**。[分析输入与缓存](../backend/analysis_service.py#L142)、[动态分页读取](../backend/analysis_service.py#L248)、[来源可空](../backend/analysis_service.py#L22)。

## 3. 目标关系与生命周期

```mermaid
flowchart LR
    Q[Question] --> RR[ResearchRun<br/>唯一研究状态]
    RR -->|1:0..1 已接受| CP[CollectionPlan]
    CP -->|1:N 具体操作| T[Task]
    T -->|1:0..N| RF[ResultFile]
    RF -->|1:0..N| EV[EvidenceVersion]
    RR -->|绑定精确版本 ID| EV
    RR -->|1:N 规划/分析调用| MR[ModelRun]
    EV -->|有序安全投影| MR
    MR -->|成功分析后服务端渲染| RP[ResearchReport]
    RR -->|1:0..1 完成报告| RP
```

1. **创建**：保存 ResearchRun 与执行模式；显式研究先等待用户动作，旧 Agent 研究沿现有 queued worker。Phase 1 必须让 worker、启动恢复、cancel/resume 与路由按**持久模式**分流，不能只凭 ID 前缀或瞬时内存标志判断。
2. **规划**：仅在用户触发时创建 planning ModelRun，固定问题、时间锚点、平台能力快照和模型输入。验证模型返回后接受唯一 CollectionPlan；失败/中断留下安全账本，无已接受计划。模型不得直接运行 crawler。
3. **采集**：ResearchService 在父状态和计划门禁下，冻结完整非秘密参数与引擎 allowlist，使用 TaskService 现有创建/启动和操作指纹去重。Task 状态继续属于 Task；结果是否可用以 ResultService 实际捕获/归并为准，不能只凭 Task.completed 判定。`pending` 已落盘但未入队时需显式恢复；未知外部执行结果不自动重爬。
4. **绑定**：从本研究的任务/ResultFile，或用户明确选定且能证明来源的未归属历史结果，绑定**精确 `evidence_version_id`**。已有其他研究归属的版本不得绑定；未归属版本的并发首次认领至多一方成功，混合批次整批回滚。绑定关系只是受约束关联，不创建新的 Evidence 内容或研究状态实体。无法证明归属、legacy 无版本、隔离/损坏/空安全投影不得进入分析；删除顺序在 Phase 1 Schema 审查中落实。
5. **分析**：原子预留 analysis ModelRun 后，锁定该研究的绑定集合；核对 task、ResultFile 和 capture manifest，经 ResultService → EvidenceRead 读取**同一精确版本**，记录实际选中/排除清单、当前完整性观察、投影及提示词版本、模型与参数，形成有界请求。只进行一次明确的文本模型调用；返回工具调用、截断、非法引用、超时或不明结果均不得提交完成报告。
6. **报告**：服务端校验模型公开输出引用全部落在当次 ModelRun 的版本清单内，结合覆盖、失败任务和限制生成 Markdown。ResearchReport、成功 ModelRun 引用和 ResearchRun.completed 必须在同一事务提交；未成功不得发布完成报告。重复请求读已保存结果。重启后未完成的模型调用记为 interrupted，不自动重放可能已计费请求。

ResearchRun 的 `state` 管理整体门禁，`phase` 只说明当前步骤；二者由同一服务一致更新。旧 `ResearchAttempt.status` 仅记录旧自动执行，`Task.status` 仅记录采集，`TaskResult.status` 仅记录结果可用性，`CurrentSourceObservation.integrity_status` 仅描述当前源。任何一个子状态都不能直接提升 ResearchRun 为 completed。

## 4. 服务职责与冻结边界

| 边界 | 决策 | 理由与 Phase 1 接入位置 |
| --- | --- | --- |
| **ResearchService：A 保留** | 保留现有 service/repository 作为唯一研究编排及状态写入者；显式动作纳入同一 ResearchRun 根。旧自动 worker 继续只处理 legacy 模式。 | 避免第二套 `ResearchTask` 表、Research 状态机和清理规则。需要小范围扩展 [research.py](../backend/research.py#L682)、[schema_manager.py](../backend/schema_manager.py#L721) 及 API 路由的模式判别；不能把现有 `create()` 的自动排队语义直接用于显式研究。 |
| **AgentRuntime：B 隔离** | 保留旧 Research 与直接 Agent API 的既有能力；新显式研究不调用 Agent loop 或 ToolRegistry 工具。 | 当前旧 worker 真实调用 AgentRuntime，[research.py](../backend/research.py#L963)；[直接 Agent API](../backend/api.py#L971) 也使用它。新研究仅经 ModelAdapter 做受控单次调用，不能把 Agent 的自由工具调用当成规划/分析。 |
| **AnalysisService** | KEEP 旧 Result Center 分析；新研究只复用其安全投影/来源校验规则和 ModelAdapter 契约，不能复用进程内缓存作为持久输入或报告。 | 现有输入由 task/dataset 动态选取且来源版本可空；Phase 1 先冻结有序版本与实际安全输入，再定义 ModelRun。 |
| **Evidence** | KEEP 现有 capture、manifest、version、verification 与受控读取。**EvidenceVersion 是唯一的历史材料输入**；当前源 observation 不是替代版本。 | EvidenceVersion 的捕获内容不 UPDATE，observation 独立可变，[evidence.py](../backend/evidence.py#L210)。模型规划可使用问题/能力说明；模型分析不得使用未绑定文件或临时原始记录。 |
| **Task / Result / Engine** | KEEP 现有采集、状态恢复、结果发现和引擎选择。ResearchService 只组合已有入口。 | 不增加 crawler 能力、Registry 类型、Engine lifecycle 方法、消息队列或部署层。 |

EvidenceVersion 的 `content_hash` 是捕获记录的内容指纹，**不是完整 ModelRequest 的指纹**；当前安全投影、归一化规则、筛选和提示词可能变化。因此 ModelRun 至少保存有序版本 ID、捕获内容指纹、实际安全投影/请求的有界可审计表示或稳定哈希、投影与提示词版本、当次完整性观察。以后查看最新 observation 不得改写历史 ModelRun。源 changed/missing 也不能自动替换当次的历史快照；若历史安全投影本身失效则拒绝分析。[版本字段](../backend/evidence.py#L235)、[安全读取](../backend/evidence_read.py#L56)。

研究引用需考虑现有 EvidenceVersion → Task 的外键级联、ResultFile 的显式清理和用户主动清空：引用存在期间不能在后台静默删除其输入；清空全部研究数据时应有一致的删除/失效规则。只把 manifest 中的 ID 当作可永久回查保证是错误的。[Evidence 表外键](../backend/schema_manager.py#L130)、[清理路径](../backend/settings.py#L769)。

## 5. 复杂度审计：KEEP / MERGE / DEFER / REMOVE

| 分类 | 当前观察或拟议项 | 冻结结论 |
| --- | --- | --- |
| **KEEP，当前需要** | ResearchRun/research_runs、ResearchAttempt（旧兼容）、CrawlerTask/TaskService/TaskRepository、TaskResult/ResultFile/ResultService、EvidenceVersion 与 capture/受控读取、ModelSettings/ModelAdapter。 | 它们已有不同职责；保留旧数据和契约。唯一新增研究根为零。 |
| **MERGE，Phase 1 需要** | 文档拟议的 `ResearchTask` 状态、`research_tasks` 父表、新 Research MVP service。 | 合并到现有 ResearchRun 与 ResearchService；只增下属计划、绑定关系、ModelRun、Report 的持久记录。`ResearchTaskSummaryResponse` 保持统计 DTO。 |
| **MERGE，Phase 1 需要** | `research_runs.usage.collection_tasks` 与 `crawler_tasks` 数量；Research `phase` 与状态；`ResearchAttempt` 与 ModelRun 的表面相似性。 | 任务数以 TaskRepository 为事实来源，缓存计数需事务同步/启动对账；phase 只作步骤说明；旧 attempt 不复用为模型调用账本。现有 [数量对账](../backend/research.py#L369) 已说明计数可能暂时不一致。 |
| **KEEP，语义分离** | ResearchRun.state、Task.status、TaskResult.status、Evidence 当前 integrity 状态。 | 这些是不同对象的状态，不删字段；禁止以任一子状态直接代替研究整体状态。 |
| **DEFER，未来按实际需要** | CollectionProvider 作为“计划映射到采集”的概念；第二种真实采集来源出现时再考虑接口。 | Phase 1 直接组合现有 TaskService；不创建 Provider 基类、Registry 或 MediaCrawlerProvider 类。 |
| **REMOVE，自 Phase 1 方案删除** | 与 ResearchRun 并列的 ResearchTask/research_tasks、第二套 Research 状态机、`research_mvp.py` 独立根服务方案；让旧 Agent 驱动新显式研究。 | 这是**删除拟议架构**，本阶段不删除旧代码或历史数据。 |
| **REMOVE，自本轮范围删除** | Plugin、Dataset 平台、Experiment 平台、RAG、消息队列、Redis、服务器部署、扩展 Engine lifecycle。 | 当前没有完成这些新平台的必要性；现有 `ResultDataset` 命名和 `analyze_dataset` 工具不构成建设研究 Dataset 平台的理由。 |

## 6. 未来扩展位置

若以后确实出现第二种采集来源，扩展点只在“已接受 CollectionPlan → Task/ResultFile 引用”的映射边界；再评估是否需要 CollectionProvider 接口。它不得获得 ResearchRun 状态写权、EvidenceVersion 修改权或 Engine lifecycle 控制权。当前单一 MediaCrawler 链路直接调用 TaskService 已足够。

若以后提出 Dataset、Experiment 或 RAG，应在这七个 Kernel 对象**之外**另做范围与成本评审；本轮不预建表、接口、注册表或路由。ModelRun 的调用账本已满足本次可追溯需求，无需用 Experiment 平台承载它。引擎扩展继续受现有 EngineRegistry/EngineLifecycleService 的独立边界约束。

## 7. 后续最小修改方案（均未执行）

| 方案 | 影响文件/数据 | 主要风险 | 预计收益 |
| --- | --- | --- | --- |
| **A 最小调整，推荐** | Phase 1 评审后：`backend/research.py` 的 ResearchRun/repository/service 增持久执行模式与显式动作；`backend/schema_manager.py` 给旧 `research_runs` 加兼容字段，并新增 `research_plans`、关联表、`model_runs`、`research_reports` 等下属存储；`backend/api.py` 做兼容分流；必要时 `model_settings.py` 走 TEXT_RESEARCH，`settings.py` 处理清理门禁。之后才接 Desktop 和 E2E。Task/Result/Evidence/Engine 文件仅作为既有调用边界。 | 同一个 research.py 已较大；新旧模式必须在创建、启动恢复、worker、取消/续跑和 API 中全部隔离；旧行默认 mode 必须保持旧行为。 | 只保留一套研究身份、状态、归属与清理路径；复用真实采集和证据资产，变更面最小。 |
| **B 中等调整** | A 的文件之外，将 legacy Agent worker、研究 repository 或新显式动作拆出为内部模块，但仍共享**同一** ResearchRun/research_runs 和唯一 service 状态入口。 | 模块迁移和调用方回归增加；若拆成第二状态服务会重现双权威。 | 源文件职责更清楚，后续维护压力较小。 |
| **C 大调整** | 重新组织 Research API、旧 Agent 模式、历史 attempts、schema 与 Desktop；可能需要旧数据迁移和外部兼容映射。 | 历史请求/数据、cancel/resume、预算及审计语义大面积回归；违背本阶段降低风险目标。 | 长期结构更统一，但当前没有足够收益支持。 |

**建议下一步 B：小范围整理后进入 Phase 1；实际实现选方案 A。** 先明确旧行 mode 默认值、四类下属存储与恢复约束，再审阅 Phase 1 变更。本文已撤销旧双根方案的规范地位；本阶段不授权 Schema、迁移、API、业务代码或 E2E。

## 8. Phase 0.5 验证与停止点

Phase 0.5 的业务边界不变。文档检查应确认七个目标对象、唯一 ResearchRun 权威、当前/目标区别与 A/B/C 修改范围；架构一致性检查应核对源码中已有/未有实体、服务调用及 EvidenceVersion 受控读取。**不运行完整 E2E，不修改业务代码，不执行数据库迁移，不新增 API。**

Phase 1 须等待人工确认；实施时只采用本文的单根模型和配套验收矩阵。后续业务实现遵守用户 AGENTS.md：优先先写覆盖中等到困难场景的 E2E/失败判定，产出可重复核验的工件；不在写代码后补写 unit tests。
