# 整体重构交付记录

工作目录：`E:\llm crawl\MediaCrawler-Desktop`。原始目录 `E:\crawl` 保持不变；桌面 155 个基线文件与引擎 191 个导入源码文件已逐项核对 SHA-256。目标仓库为 `tcnnllj/crawl-`，分支为 `refactor/research-kernel-20261012`。

## 完成的结构调整

项目按“问题 → 研究 → 计划 → 采集任务 → 结果文件 → 精确证据 → 模型调用 → 报告”组织。沿用唯一 ResearchRun 根、原 TaskService、ResultService、Evidence 和 ModelAdapter；不引入并行研究状态机、Provider 框架、RAG、Redis 或远程服务。新模式是显式步骤，旧 Agent 模式按持久 mode 隔离并保留兼容。

| 层面 | 结果 |
| --- | --- |
| 研究内核 | 接受计划后冻结参数与操作身份；规划、分析分别单次调用文本模型，调用前登记账本，失败/中断不自动重放。 |
| 数据与证据 | Schema v16 增加从属计划、绑定、调用与报告。绑定严格检查来源和归属；分析读取历史版本，当前源变化不会替换历史内容。报告与研究完成状态原子提交。 |
| 采集引擎 | Crawl4AI 0.9.4 承担无需账号的公开静态 HTML 正文；七个平台继续使用仓库内受控修改的 MediaCrawler。统一任务、错误、结果和证据链路。 |
| 账号 | 明确分开登录、验证、采集；同平台复用同一托管浏览器目录，保存会话 Cookie。只有浏览器关闭和持久化成功后才确认登录成功。 |
| 桌面 | 独立研究导航，展示计划、任务、精确证据、报告和调用记录；支持重新加载及 Markdown 下载。浏览器演示不会伪造报告。 |
| 运行与维护 | 引擎随项目源码交付；Python 3.12 与依赖锁定；Windows 时区数据随包分发。开发、打包、说明文档采用同一运行边界。 |

同时修复了结果根目录与发现服务不同步、证据归并错误调用、重复保存结果破坏被引用文件身份、规划输入冻结及取消/清理竞争等集成问题。

## 验证与复现

测试遵循先记录失败方式、运行失败基线、再实现的顺序；本轮没有新增单元测试。完整验收使用独立后端进程、真实 HTTP、SQLite、采集子进程和 Chromium 界面。可复现命令：

```powershell
uv sync --frozen
uv sync --frozen --project vendor/mediacrawler
uv run python -m playwright install chromium
npm --prefix desktop ci
uv run --no-sync python scripts/collection_e2e.py --ui
uv run --no-sync python scripts/kernel_e2e.py --ui
.\scripts\build_tauri_portable.ps1
uv run --no-sync python scripts/packaged_e2e.py --executable dist/backend/backend.exe
```

每次验收在 `data/collection-e2e/`、`data/research-mvp-e2e/` 或 `data/packaged-e2e/` 留下独立目录，包含命令、源码/可执行文件指纹、请求轨迹、逐项结果和相关截图/证据清单。失败工件同样保留。精选工件位于 `docs/validation/20261016/`；逐项状态以[研究矩阵](RESEARCH_MVP_ACCEPTANCE_MATRIX.md)、[采集验收](COLLECTION_E2E_CASES.md)、[打包验收](PACKAGED_E2E_CASES.md)为准。

| 验证 | 实际结果与工件 |
| --- | --- |
| 采集与托管登录 E2E | 13/13 PASS；[工件](validation/20261016/collection/verdict.json)。一次登录、跨任务与重启复用、失效处理、双平台隔离及浏览器界面均有断言。 |
| Research Kernel E2E | 18/18 PASS，21 个附加分支及 18 种非法输出分支通过；见[矩阵](RESEARCH_MVP_ACCEPTANCE_MATRIX.md)与[工件](validation/20261016/kernel/verdict.json)，包含源码指纹。 |
| 最终便携版后端 | 7/7 PASS；[工件](validation/20261016/packaged/verdict.json)。真实公网网页、私网拒绝、部分结果、重启不变、鉴权与七平台模块导入。 |
| 构建 | 前端 TypeScript/Vite、Rust release、Python sidecar 与完整 portable 构建成功。依赖锁和引擎源码指纹校验通过。 |

可运行目录为 `dist/desktop/`，入口 `mediacrawler-desktop.exe`；需保留同目录的 `backend.exe`、`_internal/` 和 `engine/`。本轮测试的后端 SHA-256 为 `618efba6fa5442a747d44c99f1c1de97db575db8544fc63502f1c5659af6d46d`。打包目录不上传 Git，源代码和构建脚本可用于复现。

## 实际边界

会话持久化表示成功登录后可跨任务和进程重启复用；平台过期、撤销或追加验证时仍需重新登录。受控站点验收不等于七个平台真实账号均已验证。

Crawl4AI 当前只处理公开静态正文，不登录、不执行网页脚本。登录墙、纯 JavaScript 正文、私网地址、超限文档和非 HTML 内容明确失败；一部分成功时保留部分证据。

模型验收使用受控的真实 HTTP 协议端点，验证应用调用、预算、错误和持久化；不证明任意真实提供商的可用性或模型答案质量。报告只针对有界采集样本；未知发布时间、范围外材料和输入截断均需说明，不能宣称完整覆盖。

打包后端与桌面宿主构建、实际 Windows 安装/卸载和真实平台登录是不同的验证范围，逐项记录结果，不能互相替代。
