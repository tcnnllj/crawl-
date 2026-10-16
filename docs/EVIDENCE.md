# Evidence：可复核的研究证据

[架构入口](ARCHITECTURE.md)

Evidence 位于采集结果与分析之间，将一次获取的记录固定为带来源、身份和完整性状态的历史快照。它使分析能够引用确定的数据版本，而不是随着外部源文件变化而改变输入。Research Kernel 如何消费历史版本见 [Research Kernel Architecture](RESEARCH_KERNEL_ARCHITECTURE.md)。

## 四项核心保证

| 概念 | 当前契约 | 限制 |
| --- | --- | --- |
| Immutable snapshot（不可变快照） | 捕获后的正文、指纹、来源与记录定位不被验证、重捕获或重启更新 | 应用契约与数据库一致性检查，不是针对任意数据库写入者的密码学防篡改 |
| Provenance（来源追溯） | 关联任务、数据集实例、数据类型、逻辑序号、引擎及捕获时间；可用时保存物理行和字节区间 | 历史缺失信息保持未知，不补造来源或引擎版本 |
| Integrity verification（完整性验证） | 以当前源的有界内容观察与捕获指纹比较，区分变化、缺失、解析错误与不可验证 | 验证一致性不判断事实真伪、来源信誉或研究结论正确性 |
| Reproducibility（可复现性） | 同一证据版本提供稳定的历史读取、分析输入与引用标识 | 不保证外部网站再次采集相同内容，也不保证模型推理和输出确定性；快照受脱敏与大小预算约束 |

## 职责分离

| 边界 | 职责 |
| --- | --- |
| 结果发现 | 发现任务所属文件与记录范围，建立 ResultFile |
| 格式读取 | 统一 JSONL、JSON、CSV 和 Excel 的物理读取规则 |
| 证据捕获 | 构建 EvidenceVersion、捕获清单与数据集状态，原子提交 |
| 历史读取 | 预览、分页、搜索、导出和分析统一读取不可变快照 |
| 当前源验证 | 读取当前源，产生可更新的完整性观察，不返回历史正文 |
| 历史兼容读取 | 仅处理明确标记为 `legacy` 的旧数据 |
| 安全投影 | 对不可信数据统一实施脱敏、递归与字节预算 |
| Schema 管理 | 唯一数据库迁移与结构管理权威 |

ResultService 编排这些职责，不承担独立格式解析或另一套 Evidence 读取政策。兼容 ToolRegistry 通过产品服务按 taskId/datasetId 读取；显式 Research Kernel 绑定精确 EvidenceVersion ID，并复用同一受控读取路径。模型不获得任意文件、数据库或 Evidence 路径权限。

## 数据集归属与记录身份

API 的 `datasetId` 就是 `ResultFile.id`，也是证据版本、数据集状态和捕获清单的唯一实例命名空间。`taskId` 与 `datasetType` 用于来源追溯和筛选；同任务、同类型的两个结果文件仍是两个独立数据集。记录唯一性为 `(dataset_id, record_ordinal)`，不以任务和类型替代文件实例。

JSONL 的逻辑序号只对成功解析的 JSON object 递增；空行不占序号，合法的非 object 值不作为业务记录。非法非空行产生带物理行号的解析错误，不静默丢弃。物理行号用于诊断，逻辑序号用于所有权、捕获与身份。属于任务记录范围的解析错误导致整个数据集捕获失败，范围之前的错误不扩大本任务失败范围。

每条 JSONL 事件携带内容字节区间 `byte_start` / `byte_end`，使用从 0 开始的文件偏移，区间不包含 BOM 或尾部 CR/LF。捕获后区间不可变，验证精确定位并读取该区间。

身份分为四层：

| 身份 | 语义 |
| --- | --- |
| 完整平台记录 ID | 身份输入保留精确值，不先 trim、normalize 或截断 |
| 展示平台记录 ID | 可脱敏和截断，只用于显示，不替代身份输入 |
| SourceIdentity | 平台、数据类型与完整平台 ID 的规范摘要；同一来源可跨引擎和任务保持相同 |
| OccurrenceIdentity | 来源摘要或内部命名空间、捕获实例与绝对逻辑序号的摘要；作为 `evidenceId` |

同一捕获中的重复来源记录具有相同 SourceIdentity、不同 OccurrenceIdentity，因此不会因重复正文而丢失证据出现次数。没有平台 ID 时内部身份仍包含数据集实例和序号，避免不同文件碰撞。重捕获和重启复用已有序号的存储身份。兼容 AnalysisService 的引用允许只有 `evidenceId`；显式 Research Kernel 的 ModelRun 绑定精确 `evidenceVersionId`，报告只能引用本次实际输入中的版本。

## 托管与历史兼容模式

`result_files.evidence_mode` 是唯一模式权威：

- `managed`：历史读取必须经过 Evidence；新 ResultFile 均进入该模式，即使格式不支持捕获、解析错误或捕获失败也不改为兼容读取。
- `legacy`：创建时已存在的未托管历史数据由兼容读取器读取，并标为 `legacy_unverifiable`，不伪装为已验证证据。
- 模式缺失或损坏：安全拒绝，返回 `EVIDENCE_METADATA_MISSING`。

不能依据当前源、捕获清单是否存在或仓库状态推断模式，也不存在 `managed → legacy` 回退。

对于托管数据，预览、分页、搜索、导出和分析的历史内容权威始终是不可变 EvidenceVersion。当前 raw source 仅供验证；源替换、截断或删除不会替换历史正文。

**无原始源回退（no raw fallback）是硬边界。** 所属序号缺少快照或快照损坏时，只投影空的完整性记录（`content=null`、`raw={}`），不编造来源，数据集降为 `unverifiable`。仓库异常返回 `EVIDENCE_UNAVAILABLE`。标记或清单缺失时，可证明归属的快照仍可保守读取，但状态降级；无法证明归属的记录不投影正文。

## 捕获与状态权威

一次数据集捕获在同一事务内写入版本、数据集状态、捕获清单与托管模式。任一记录出错则回滚全部记录写入，不留下部分已验证捕获；失败状态和清单单独记录，ResultFile 保持托管。唯一键和事务共同限制重复捕获与并发竞争。

重捕获时，已有序号指纹相同只刷新当前观察，不生成新版本；指纹不同保留原快照，将观察和数据集状态设为 `changed`。无法计算可信指纹时至少降为 `unverifiable`。数据集状态采用本次观察中的保守状态，不能用部分记录的成功覆盖变化或失败。

`evidence_versions` 保存捕获事实，插入后不更新快照正文、指纹、来源、捕获身份和字节定位。`evidence_verifications` 保存可变的当前源观察，API 的 `integrityStatus` 来自该观察。`evidence_datasets` 是当前数据集状态权威；`evidence_captures` 记录捕获状态、记录数、源格式与 locator，并不保存历史正文，也不决定兼容模式。

托管摘要和记录共享清单验证：检查 ResultFile/任务/类型归属、捕获状态、schema、捕获 ID、数量、所属逻辑范围、版本唯一性和快照来源。矛盾返回 `unverifiable` 与 `EVIDENCE_METADATA_CORRUPT`。具有完整 `rawSanitized` 的快照还需匹配不可变指纹；合法但截断、无法校验完整正文的快照不能声称已验证。

这些检查检测内容变化和元数据矛盾，不能防止具备任意数据库写权限的攻击者一致改写所有关联表。不可变是已保留版本的应用读写契约，不表示永久保存、WORM 存储或数字签名；既有任务删除与数据清理仍受应用所有权边界约束。

## 验证与诚实降级

文件大小与 `mtime_ns` 只是 freshness hint，**stat 相等从不证明 `verified`**；托管摘要必须检查当前源内容才能显示已验证。JSONL 使用有界字节定位，JSON/CSV 按所属范围重读，其中 JSON 解析会加载完整文件。

JSONL 使用捕获时的精确字节区间，合法追加不扫描尾部。源内容替换为 `changed`，源缺失或区间被截断为 `missing`，区间无法解析为 `parse_error`。单区间验证上限为 1 MiB，损坏或超大定位不得请求任意规模读取或分配。清单检查遍历实际版本，不按损坏的声明数量构建巨大集合。

JSON/CSV 重读所属范围并逐条比较指纹，可得 `verified`、`changed` 或 `missing`；旧 JSONL 缺少可信字节定位时返回 `verification_required`，不伪造验证结果。Excel 当前不能捕获为可验证 Evidence，保持托管并诚实标为不可验证。源元数据不可得、快照不完整或安全定位失败也保守降级。

| 状态 | 解释 |
| --- | --- |
| `verified` | 当前有界内容观察符合捕获指纹且相关元数据一致 |
| `changed` | 当前源与捕获内容不同 |
| `missing` | 当前源或所需内容区间缺失 |
| `parse_error` | 当前源区间解析失败 |
| `unverifiable` | 无法安全证明完整性或归属 |
| `verification_required` | 尚缺可用的有界内容验证 |
| `legacy_unverifiable` | 未托管历史读取，没有完整 Evidence 保证 |

未知模式或状态必须显示需验证，不展示为已验证。当前没有 Evidence 后台监听器、独立验证工作队列或自动源修复。

## 来源定位与安全投影

持久 locator 保存安全文件名和不透明父目录摘要，不保存原始绝对目录。摘要仅用于匹配已经受信的候选目录，不授予目录读取权限；重启解析仍检查路径包含关系、重解析点与所属目录。含凭据的文件名写入不可解析的 blocked locator，返回 `EVIDENCE_LOCATOR_UNSAFE`，不改名或删除外部文件，也不将残缺脱敏路径交给读取器。

统一 SafeSerializer / StructuredRedactor 边界对结构化键、URL 查询、头文本及自由文本脱敏，同时限制深度、节点、容器遍历和 UTF-8 JSON 字节预算。自由文本脱敏是尽力防御，不构成保留任意秘密的许可。普通相似字段不能因包含 `token` 等子串而被误删。结构化、URL 与文本策略共同覆盖 Evidence、分析输入和引擎输出。

当前公开投影预算包括记录 32 KiB、快照 16 KiB、正文 8 KiB、标题 1 KiB、作者 512 B、展示 ID 256 B 和 URL 2 KiB。预算在遍历期间消费，超限不能先完整物化再截断；不完整记录保持不可验证。分析采用同一安全投影，不另建独立递归或压缩策略。

## 历史数据与迁移

数据库迁移由 Schema 管理组件独占，仓库仅负责 CRUD。迁移先于仓库构造，事务失败不推进 schema；不重写历史快照，也不为旧任务补造来源、指纹或版本。

历史 Evidence 只有在旧 ID 精确对应 ResultFile，或同任务/类型仅有唯一候选时才能绑定。归属无法证明时保留于隔离命名空间；多个候选的实时数据集保持 `managed + unverifiable`，返回 `EVIDENCE_MIGRATION_AMBIGUOUS`，不任意选择归属，不将隔离历史作为当前数据，更不回退 raw source。

旧 locator 安全转换使用 secure delete 并要求 WAL 清理完成。旧读事务阻塞清理时，修复可能已经提交，但启动仍安全拒绝，释放读取者后重试；不能在清理完成前声称旧明文已从文件字节中移除。

## 当前能力与后续研究基础

当前提供数据集实例归属、版本引用、安全快照、内容完整性观察与研究输入。Evidence 身份区分来源与出现次数，**并不等于已经实现内容去重、相关性排名、来源可信度评分或多源融合**。这些处理应保留输入证据关系，生成可追踪的派生数据，而不是改写既有快照。

旧 ResearchAttempt 保留原 Agent 审计语义，不转换为 ModelRun 或 ResearchReport。显式 Research Kernel 在同一 ResearchRun 下保存模型账本与报告，只绑定精确 EvidenceVersion 作为历史分析输入，不新增研究 Dataset 或 Experiment 管理。
