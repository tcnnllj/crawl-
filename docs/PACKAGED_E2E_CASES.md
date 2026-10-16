# 打包后端 E2E：先列失败方式

2026-10-16（Asia/Shanghai）实际验收：**P-01 至 P-07 全部 PASS**，退出码 0。受测文件为最终 portable 目录的 `dist/desktop/backend.exe`；两次独立后端 PID 为 15624、9876。真实公网静态页与私网拒绝组成的同一任务保留一条 partial 结果，私网监听器收到 0 个请求，重启后 ResultFile/EvidenceVersion/hash 不变；七平台 crawler import 通过，未创建账号 profile。

可复查的[本轮 verdict](validation/20261016/packaged/verdict.json)、[精确版本 manifest](validation/20261016/packaged/evidence-manifest.json)、[HTTP trace](validation/20261016/packaged/http-trace.json)及[文件哈希](validation/20261016/packaged/sha256.json)已归档。归档副本仅将本地 checkout 与临时目录替换成占位符；原始完整产物仍在 `data/packaged-e2e/20261016T015402Z-1f6e4145/`，[provenance](validation/20261016/packaged/provenance.json)记录原文件哈希。验收时的失败清单另存为 `failure-cases-at-run.md`，与 verdict 中的清单哈希一致。

范围：打包后端、真实 HTTP/SQLite/Crawl4AI、公网静态正文、私网拒绝、重启与七平台导入；不代表真实账号登录、真实模型服务、Tauri 安装器或安装后桌面 UI 已验收。

本清单先于 `scripts/packaged_e2e.py` 写入。测试实际构建的 `backend.exe`，不导入产品模块、不替换引擎、不注入 fixture 路由，不使用真实平台账号。公网请求、任务调度、Crawl4AI 子进程、ResultFile 和 Evidence 均经过安装版后端。

| ID | 失败方式与必须满足的判定 |
| --- | --- |
| P-01 | 可执行文件缺失、DLL/隐式依赖缺失、后端提前退出、schema 初始化失败或启动超时。独立 OS 进程必须在隔离数据目录成功启动，健康响应的 scheduler/research worker 均为 running。 |
| P-02 | 打包元数据/资源缺失却错误宣称可用。Crawl4AI 与 MediaCrawler 引擎都必须为 installed、enabled、healthy，版本身份不能是 unknown，网页平台能力存在。 |
| P-03 | 未授权请求读取任务或提交爬取。无 token、错误 token 的受保护请求均为 401，且任务数没有增加。公开 health 不作为鉴权证明。 |
| P-04 | 多网址任务将单页成功误判为整体成功，或者失败页丢弃成功结果。一次任务包含真实公开静态页和 localhost URL；必须 failed/ENGINE_PARTIAL_RESULT，结果 partial，恰好一条有非空正文与精确 EvidenceVersion 的公网来源记录。任务日志必须记录 WEB_URL_REJECTED，受控 localhost 监听器收到的请求数必须为零。公网失败仍记 FAIL，不替换为模拟成功。 |
| P-05 | 重启换 DB、丢失结果、证据重捕获/ID 或 hash 改变。停止第一个真实 exe 后以相同隔离目录重新启动；task/result/dataset/version/capture hash 均相同，任务仍为终态且没有自动新建任务。 |
| P-06 | 爬虫打包隐式模块缺失，账户功能上线才崩溃。按照生产 `CrawlerGateway._spec` 的打包路径，将发布目录的 `engine/libs` 复制到隔离 cwd；真实 `backend.exe crawler --help` 必须退出 0，帮助中出现全部七个平台。该路径导入真实 crawler factory，不登录或采集，不从开发源码补资源。 |
| P-07 | 日志/公开 trace/SQLite/任务文件泄露本次 API token；运行时逃逸到用户原账号目录；测试残留子进程。所有 app data/work/results/home/cache 均限定在临时目录；产物不得含 token；退出后无本次进程树存活。只保留脱敏 trace、日志、关系 manifest、可执行文件与产物 SHA-256。 |

运行：`uv run python scripts/packaged_e2e.py --executable dist/backend/backend.exe`。可用 `--public-url` 指定可公开访问、无凭据、正文超过 80 字符的静态 HTML 页；默认 `https://example.com/`。不改变生产网络策略，也不绕过 DNS/私网检查。

构建诊断可加 `--imports-only`：只运行 P-06/P-07，其余保持 NOT_RUN；整体仍退出非零，不能当作完整验收通过。

每次输出 `data/packaged-e2e/<UTC时间>-<随机ID>/`，含命令、exe/hash、harness/hash、两个后端 PID、私网监听器计数、HTTP trace、结果/版本关系、日志、逐项 `PASS / FAIL / NOT_RUN`。任何必验项不是 PASS 时退出非零。此验收覆盖打包后端，不代表 Tauri 安装器、真实平台登录或真实模型服务已验收。
