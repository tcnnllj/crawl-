# MediaCrawler Desktop 架构

本项目是本机运行的个人研究基础设施。桌面客户端经受认证的本地 API 使用研究、采集、结果和模型能力；SQLite 保存应用状态。显式研究流程已接入桌面、服务层和持久存储；验收结果以[矩阵](RESEARCH_MVP_ACCEPTANCE_MATRIX.md)为准。

## Research Kernel

```mermaid
flowchart LR
    Q[Question] --> R[ResearchRun]
    R --> P[CollectionPlan]
    P --> T[Task]
    T --> F[ResultFile]
    F --> E[EvidenceVersion]
    R --> M[ModelRun]
    E --> M
    M --> O[ResearchReport]
    R --> O
```

**ResearchRun 是唯一研究状态权威。** Question 是其字段；ResearchService 和研究 repository 负责研究级状态、归属和恢复。CollectionPlan、Task、ResultFile、EvidenceVersion、ModelRun、ResearchReport 均从属于该研究流程，不建立并列的 Research 或 ResearchTask 状态机。Task 只负责一次采集执行；ResultFile 只标识一次结果文件实例。分析必须绑定精确的 EvidenceVersion，不能把当前源文件或一次完整性观察当作历史材料。

该关系落实了 [Phase 0.5 冻结决策](RESEARCH_KERNEL_ARCHITECTURE.md)。Schema v16 在原有研究根下增加计划、精确证据绑定、模型调用账本和持久报告。`research_runs.mode` 区分旧 `legacy` Agent 研究与新 `explicit` 显式研究；旧数据默认保留原模式。新研究不会进入 Agent worker，每次规划、采集、绑定和分析均由用户显式发起。

## 当前服务边界

| 边界 | 当前职责 |
| --- | --- |
| Desktop / 本地 API | 展示任务、研究、结果与模型设置；API 认证、校验请求并调用业务服务。桌面不直接控制 crawler 进程或 Evidence 存储。 |
| ResearchService / Research repository | 唯一研究状态写入边界。保存模式、计划、归属、模型输入账本和报告；显式动作和旧 Agent worker 按模式隔离。`research_kernel.py` 与 `research_repository_kernel.py` 只是同一服务和 repository 的内部实现拆分。 |
| TaskService / TaskRepository / Scheduler | 校验采集请求、持久化 Task、串行调度和恢复；Task 状态不直接决定研究完成。 |
| ResultService / Evidence 服务 | 发现 Task 的 ResultFile，捕获有界历史快照；托管结果经受控读取投影，当前源只用于完整性观察。 |
| ModelSettings / ModelAdapter | 复用同一连接和协议适配层。显式规划、分析各调用一次 `TEXT_RESEARCH` 路由，不提供模型工具；调用前登记 ModelRun 并冻结实际请求。旧 AnalysisService 保留兼容，不参与新流程的自动循环。 |
| EngineAdapter / AccountService | MediaCrawler 执行七个平台采集并复用托管登录资料；Crawl4AI 执行公开静态网页正文提取。进程、账号和文件权限均留在后端。 |

## 显式流程

1. 创建 ResearchRun，冻结允许引擎集合；不自动调用模型。
2. 规划调用生成有界建议，服务端校验后冻结完整采集参数、绝对时间范围及操作指纹。改变默认设置不会改写已接受计划。
3. 通过原 TaskService 执行计划。重复动作返回同一批任务；只有明确处于 pending 的任务可以继续启动，终态或结果未知的任务不自动重采。
4. 从已完成任务归并精确 EvidenceVersion，或显式绑定未归属历史证据。整批验证归属，不能引用其他研究的材料。
5. 分析冻结安全历史投影、当前一致性观察和采集覆盖说明。校验模型公开输出及引用后，原子提交报告、成功 ModelRun 和研究完成状态。

正在调用模型或采集时拒绝数据清理；重启把中断的模型调用标为 interrupted，不自动重放。已保存计划和报告可重新加载。重试同一幂等键只查询原调用；失败后使用新键才发起一次新调用。

## 保证边界

- Kernel 分析只接受精确 EvidenceVersion 的安全历史投影。快照有界，不保证保存来源全部字节；`verified` 只表示一次当前源一致性观察，不证明内容真实或采集完整。缺失或归属异常不得回读原始文件替代。
- 分析最多选取 200 条、120 KB 的记录投影；时间筛选只作用于已捕获样本中具有明确发布时间的记录。未知时间、范围外、输入限额以及失败任务均进入覆盖说明，不宣称整个平台或时间段已完整采集。
- 显式规划和分析各次动作只有一次有界模型调用，调用账本记录实际输入、路由和返回用量。旧 Agent/AnalysisService 的预算语义仍独立，不宣称所有兼容功能具有统一费用硬上限。
- 幂等保护本地研究、调用账本和采集操作身份，不保证远端模型或 crawler 副作用恰好执行一次。平台可以主动撤销登录，持久会话不能保证永不过期。

## 进一步阅读

| 主题 | 文档 |
| --- | --- |
| 安装与本地运行 | [开始使用](GETTING_STARTED.md) |
| Kernel 决策与 Phase 1 验收 | [Research Kernel](RESEARCH_KERNEL_ARCHITECTURE.md)、[验收矩阵](RESEARCH_MVP_ACCEPTANCE_MATRIX.md) |
| 采集、结果与历史输入 | [Task](TASK_RUNTIME.md)、[Result](RESULT_CENTER.md)、[Evidence](EVIDENCE.md) |
| 接口与客户端 | [本地 API](API_CONTROL_PLANE.md)、[Desktop](DESKTOP_CLIENT.md) |
| 执行能力 | [Engine](ENGINE_LIFECYCLE.md)、[平台](PLATFORMS.md) |
| 维护与分发依据 | [上游兼容](UPSTREAM_PATCHES.md)、[第三方说明](THIRD_PARTY_NOTICES.md) |
