# MediaCrawler Desktop — Production Packaging Audit

> HISTORICAL SNAPSHOT
>
> This document records the Phase 12.1 audit state on 2026-08-23. Its NO-GO/blocker statements describe that historical point in time. Phase 12.4 has since passed. Current release/runtime status is authoritative in `HANDOFF.md` and `SDD.md`.

> Phase：12.1 — Production Packaging Audit
> 状态：PASS（审计完成；不代表当前仓库已经可发布）
> 日期：2026-08-23
> 范围：只读审计与实施顺序；未执行 freezer、Tauri bundle 或 installer build，未安装工具，未修改产品代码或 upstream。

## 1. 结论

当前仓库是完整的开发运行链路，不是生产安装包链路：Tauri 启动器依赖产品仓库 `.venv`，Backend 又依赖相邻 `MediaCrawler-main`、`uv` 和 cwd 相对资源/数据目录。仅冻结 FastAPI Backend 不能消除最终用户的 Python/uv 依赖。

Phase 12 的最小可行生产模型建议为：

```text
Tauri Windows app
  ├─ React production assets
  ├─ PyInstaller onedir sidecar
  │    ├─ mediacrawler-runtime.exe
  │    │    ├─ backend mode：FastAPI control plane
  │    │    └─ crawler mode：MediaCrawler child process
  │    └─ freezer support files
  └─ allowlisted immutable engine resources

Tauri app_local_data_dir
  ├─ app.db
  ├─ tasks / results / exports
  ├─ browser_data
  ├─ logs
  └─ cache / temp
```

保留现有 Rust readiness、随机会话令牌、日志捕获、正常 shutdown 和 PID tree fallback；只替换开发路径解析、Python/uv launcher 和数据/资源定位。Backend 与 crawler 继续是两个 OS 进程，但可由同一个冻结 executable 通过不同启动模式承担，避免维护第二套 Python 运行时。

首选 `PyInstaller onedir`，首选 Tauri `NSIS` 当前用户安装。暂不选 onefile、Nuitka、Embedded Python、MSI、自动更新或自定义 installer。先让最短链路在干净 Windows x64 上工作，再根据可测量的体积、启动时间或兼容性问题升级方案。

生产实现目前为 **NO-GO**：第 12 节的 P0 阻塞项尚未解决。

## 2. 审计事实与证据

### 2.1 已读取的产品事实来源

- `SDD.md`、`HANDOFF.md`、`README.md`；
- `docs/DESKTOP_ARCHITECTURE.md`、`docs/DESKTOP_BACKEND_INTEGRATION.md`、`docs/ACCOUNT_CENTER.md`、`docs/RESULT_CENTER.md`、`docs/UPSTREAM_PATCHES.md`；
- `backend/api.py`、`runtime.py`、`settings.py`、`account.py`、`task_service.py`、`result_service.py`、`platforms.py` 及其 composition/lifecycle 调用链；
- `desktop/src/` 的生产入口、HTTP/Mock client、页面、测试与样式；
- `desktop/src-tauri/src/lib.rs`、`main.rs`、`Cargo.toml`、`tauri.conf.json`、capabilities、build 配置；
- 产品 `pyproject.toml`、`uv.lock`、Desktop `package.json`、Vite/TypeScript 配置。

交接点名的 `docs/SETTINGS_DIAGNOSTICS.md` 当前不存在。Phase 11 的设置/诊断事实已从代码、测试、SDD 和 HANDOFF 核对；本阶段不补建无关文档。

### 2.2 已读取的 upstream 事实来源

- `MediaCrawler-main/main.py`、`cmd_arg/arg.py`、`config/*`、`var.py`；
- XHS/Bilibili crawler core、CDP/browser launcher、app runner、文件输出、Excel/word-cloud 与 database import 链；
- upstream `pyproject.toml`、`requirements.txt`、`uv.lock`、资源目录、`.env.example` 和 `LICENSE`；
- 全仓 cwd/文件读写/资源引用扫描，不读取或输出用户 Cookie、session、采集内容或 profile 内容。

审计时的目录体积仅作打包边界证据：upstream `.venv` 约 500.1 MiB、`browser_data` 约 357.4 MiB、engine `data` 约 0.1 MiB；排除构建和用户数据后的源码/资源约 24.3 MiB。现有目录不得整体复制进安装包。

### 2.3 批准补丁完整性

当前 upstream 无 Git 元数据。`XHS_BROWSER_001` 六个文件的 SHA256 均与 `docs/UPSTREAM_PATCHES.md` 登记的 after hash 一致：

| 文件 | 当前 SHA256 | 结果 |
| --- | --- | --- |
| `cmd_arg/arg.py` | `5FF0F357CF6A05DD26DA8683290EFE7489C16972B27F8B3F0B9872C436E434BB` | MATCH |
| `tools/cdp_browser.py` | `7281DF1EEDC60E1E59A69B7C1A27EFB47A12BAF921B9CEF6C72531240FA138E1` | MATCH |
| `media_platform/xhs/core.py` | `899385C34CE5C302F3494C3CFB0240CC9B44937746190202B797C00D293A8B0E` | MATCH |
| `tests/test_api_limits.py` | `67F06187C839F25B6E92D720540E144BA23AC84D08A9DF26DE761242D3D4A78B` | MATCH |
| `tests/test_cdp_browser.py` | `440EC0F127B09115E6289EB71DAB5F5668BBC92334928155416720A58EA97E00` | MATCH |
| `tests/test_xhs_core_access_error.py` | `8B5F7D9CC07D9A9FFEBCF45EBC9285E4A82A45E45843F3AC30D8B8D3ACBF0671` | MATCH |

未来 build 必须先执行同一 hash gate；不匹配即停止，不自动覆盖或猜测性合并。

## 3. 当前 Packaging Model

### 3.1 真实开发启动链

```text
desktop/src-tauri/src/lib.rs
  → 编译期 CARGO_MANIFEST_DIR 推导 E:\crawl\MediaCrawler-Desktop
  → .venv\Scripts\python.exe -m backend.api
  → RuntimeResolver 查找相邻 MediaCrawler-main
  → shutil.which("uv")
  → uv run python main.py ...
  → cwd = MediaCrawler-main
```

这条链路同时依赖：产品源码目录、产品 `.venv`、相邻 upstream 源码目录、`uv`、upstream Python 环境，以及开发 cwd。最终用户机器不能满足这些条件。

### 3.2 当前 Tauri 状态

- `bundle.active=true`、`targets="all"`；有产品名、identifier、version 和 icons；
- 未配置 `externalBin` 或 `resources`；
- Backend 根目录来自 `env!("CARGO_MANIFEST_DIR")`，会把 build machine 路径编译进 executable；
- 端口固定为 `127.0.0.1:8765`，未知进程占用时拒绝接管；
- Rust 已具备 Backend 启动、readiness、monitor、脱敏 stdout/stderr、正常 shutdown 和 Windows PID tree 清理；
- capabilities 只有 `core:default`。若继续使用 Rust `std::process::Command`，无需为打包额外引入 shell plugin 或前端 shell 权限。

### 3.3 当前 Backend/engine 状态

- Backend 默认将 `data/app.db` 和任务目录放在产品仓库；
- `RuntimeResolver` 默认将 engine 固定为相邻 `MediaCrawler-main`，并强制查找 `uv`；
- upstream 命令固定为 `uv run python main.py`；
- upstream 结果默认写入 cwd 相对 `data/<platform>/<format>`；现有 CLI 已支持 `--save_data_path`，但产品未传入；
- managed browser profile 固定写入 cwd 相对 `browser_data/...`；
- XHS/Bilibili stealth script 固定读取 `libs/stealth.min.js`；词云启用时还读取 `docs/hit_stopwords.txt` 和 `docs/STZHONGS.TTF`；
- `main.py` 静态导入七个平台和 database/output 栈，因此 freezer 的首个正确性原型会看到远大于 XHS/Bilibili 的依赖图。

## 4. Backend Sidecar Packaging Evaluation

| 方案 | 优点 | 当前代价/风险 | 结论 |
| --- | --- | --- | --- |
| PyInstaller `onedir` | 用户无需 Python；默认模式；缺失模块/资源最好诊断；native wheel 支持成熟 | 多文件；需保持 executable 与 support files 相对布局；需显式处理 hidden imports/data files | **Phase 12.2 首选** |
| PyInstaller `onefile` | Tauri `externalBin` 集成最直观，分发单文件 | 每次启动先解压；Backend 再启动 crawler 时会再次解包；启动、临时目录、杀毒误报和崩溃清理风险更高 | onedir 通过后且有明确收益才评估 |
| Nuitka standalone/onefile | 可生成不依赖用户 Python 的 standalone；可能改善部分性能/源码暴露 | Windows build 需要 C compiler；构建时间与插件/数据文件诊断成本更高；当前 Playwright/native/dynamic import 图未经验证 | PyInstaller 有可复现阻塞或有测量目标时再用 |
| Python Embedded Distribution | Python 官方支持作为应用私有运行时；行为接近源码运行 | 不含 pip；需自行组装 stdlib/site-packages、`.pth`、native DLL、升级和安全补丁；仍需实现 launcher | **不选**，所有权最大 |

PyInstaller 能把解释器和依赖一并分发，最终用户无需安装 Python；官方建议先用 one-folder/onedir 排障，再考虑 onefile，并且 Windows 包必须在 Windows 上构建：[PyInstaller manual](https://pyinstaller.org/en/stable/)、[usage/options](https://pyinstaller.org/en/stable/usage.html)。Nuitka standalone 同样能脱离用户 Python，但需要 C compiler，官方也建议先验证 standalone 再考虑 onefile：[Nuitka user manual](https://nuitka.net/user-documentation/user-manual.html)、[setup tutorial](https://nuitka.net/user-documentation/tutorial-setup-and-build.html)。Python Embedded Distribution 是最小、隔离的 Python 组件，但不含 pip，应用需自行管理包布局：[Python on Windows](https://docs.python.org/3/using/windows.html#the-embeddable-package)。

### 4.1 推荐 sidecar contract

Phase 12.2 只做一个产品-owned freezer entrypoint：

- 默认/`backend` 模式启动现有 `backend.api`；
- `crawler` 模式在独立子进程运行经 hash gate 的 MediaCrawler CLI；
- Backend 的 runtime resolver 在 frozen mode 下执行同一个 executable 的 `crawler` 模式，不再执行 `uv` 或 `python`；
- development mode 保留当前 `.venv + uv + sibling engine` 链路，避免打包逻辑破坏开发体验；
- 两种模式继续使用现有 argv contract、stdout/stderr、停止和 PID tree 语义。

这样只增加一个可执行入口，不建立 plugin/factory/第二套 control plane，也不使用 upstream 自带 FastAPI API。

### 4.2 Tauri 放置方式

Tauri 官方 `externalBin` 要求带 target triple 的构建输入，适合 sidecar executable；`resources` 适合 support/data files：[Embedding External Binaries](https://v2.tauri.app/develop/sidecar/)、[Embedding Additional Files](https://v2.tauri.app/develop/resources/)。建议：

- `externalBin` 收录冻结 executable；
- `resources` 以明确映射收录 PyInstaller onedir support files 和 engine allowlist；
- Rust 通过 Tauri `resource_dir()`/path resolver 定位，不拼 build machine 路径；
- Phase 12.2/12.3 必须在安装后核对 executable 与 onedir support directory 的实际相对布局；如果 `externalBin` 破坏该布局，就将完整 onedir 作为一个 resource tree 启动，不为形式强行切换 onefile。

## 5. MediaCrawler Engine Packaging

### 5.1 应打包

- 经 `docs/UPSTREAM_PATCHES.md` hash gate 验证的 upstream Python module graph；
- XHS/Bilibili 当前生产路径实际需要的模块及其 third-party/native dependencies；
- `libs/stealth.min.js`；
- upstream `LICENSE` 和产品 third-party notices/hash manifest；
- 只有当产品正式启用词云时才加入 `docs/hit_stopwords.txt`、`docs/STZHONGS.TTF` 及对应 matplotlib/wordcloud data；V1 当前未启用，首个原型不为未来功能多带 12 MiB 字体。

### 5.2 不应打包

- `.venv`、`uv`、用户系统 Python；
- upstream `browser_data`、`data`、cache、`__pycache__`、`.pytest_cache`；
- `.env`、真实 Cookie/session、采集结果、日志、exports；
- tests/test、GitHub/workflow、pre-commit、README 翻译、开发 Web UI 和 Node modules；
- Playwright 下载的 Chromium/Firefox/WebKit。当前产品以系统 Chrome/Edge + CDP 运行，Playwright 官方支持连接 Chromium-based browser；浏览器版本/企业策略仍需真实验证：[Playwright CDP API](https://playwright.dev/python/docs/api/class-browsertype)、[browser channels](https://playwright.dev/python/docs/browsers)。

### 5.3 必须先解决的 engine path contract

安装资源应视为只读，用户数据必须可写。当前 managed profile 和 stealth script 都依赖 cwd，但分别属于可写数据与只读资源，不能靠一个 cwd 同时正确表达。

Phase 12.2 需要明确批准一个最小 upstream 兼容补丁或等价的产品-owned入口，使以下根目录可独立传入，同时保持 upstream 默认行为不变：

- immutable engine resource root；
- writable browser profile root；
- writable result root（优先复用现有 `--save_data_path`）。

不得把 profile 留在安装目录，也不得把可执行 stealth script 复制成长期可变的用户文件来绕过这个边界。

首个 freezer 原型先保留 upstream `main.py` 的完整静态 import 图，取得正确性证据；只有 bundle 体积、启动时间或 native hook 实测不达标时，才考虑产品-owned 的 XHS/Bilibili-only entrypoint。不要在没有测量结果前重写 upstream dispatch。

## 6. Resource 与 User Data 边界

### 6.1 稳定目录

使用 Tauri Rust `app.path().app_local_data_dir()` 作为唯一默认用户根目录。Tauri 将它解析为 Windows LocalAppData 下的 bundle identifier；当前 identifier 为 `com.mediacrawler.desktop`：[Tauri PathResolver](https://docs.rs/tauri/latest/tauri/path/struct.PathResolver.html)。不要在 Python 和 Rust 中分别手拼 `%LOCALAPPDATA%`。

建议逻辑布局：

```text
AppLocalData/com.mediacrawler.desktop/
  app.db
  tasks/<task-id>/task.json
  tasks/<task-id>/logs/
  tasks/<task-id>/exports/
  results/<platform>/<format>/
  browser_data/<managed-profile>/
  logs/
  cache/
  temp/
```

安装资源：

```text
ResourceDir/
  mediacrawler-runtime.exe
  <PyInstaller support files>
  engine/libs/stealth.min.js
  engine/LICENSE
  engine/THIRD_PARTY_NOTICES...
  engine/UPSTREAM_HASHES...
```

### 6.2 Settings 语义

- `app.db`、managed browser profiles 和应用日志固定留在 AppLocalData，以保证升级和账号 session 稳定；
- Settings 的 Data Directory 只控制后续新任务的 task/results/exports content root，延续 Phase 11 的既有语义；
- 每个任务必须持久化它实际使用的 result/content root，不能只在内存保存历史 root；
- ResultService/AccountService 的安全边界必须从显式 result/profile root 获取，不能再假设它们位于 `engine_root/data` 或 `engine_root/browser_data`；
- 自定义目录失败时拒绝启动新任务，不静默回落或搬迁旧数据。

### 6.3 首次安装与开发数据

- 新安装没有 `app.db` 时直接创建当前 schema v4；
- installer 不扫描 `E:\crawl`，也不复制开发仓库 `data`/`browser_data`；
- development → installed 的旧任务/profile 迁移不属于自动安装步骤。若确有用户需求，后续做显式、可预览、浏览器未占用时执行的 import；
- 不因打包自动改变或删除现有开发数据。

## 7. Tauri Packaging Audit

### 7.1 可直接复用

- 随机 API token 只存在于 Tauri/Backend 进程环境和内存；
- 固定 loopback host、readiness identity check、未知端口 owner 拒绝；
- Backend stdout/stderr 捕获、限长、脱敏；
- 正常 `POST /api/shutdown`、monitor 和 Windows taskkill tree fallback；
- 现有 CSP/API 调用边界和 core-only capability。

### 7.2 必须修改（后续阶段）

- 删除 `env!("CARGO_MANIFEST_DIR")` 作为 production runtime 根目录；
- 从 Tauri path resolver 取得 `resource_dir` 与 `app_local_data_dir`；
- 把 Backend executable、engine resource root、data/result/profile/log roots 作为显式参数或环境传给 sidecar；
- 将 `targets="all"` 收敛为经选择的 Windows installer target；
- 同步 `tauri.conf.json`、Cargo/package/sidecar metadata 的版本；
- packaged diagnostics 不得再通过源码树存在判断 development，也不得把 placeholder 当真实 sidecar 检查；
- 安装版验证正常关闭、强制关闭、崩溃后端口释放，以及 crawler/browser ownership 不回退。

`resource_dir()` 在 Windows 当前解析到主 executable 所在目录，但 Tauri 明确提示具体路径不是永久契约；必须调用 resolver，不能硬编码：[Tauri PathResolver](https://docs.rs/tauri/latest/tauri/path/struct.PathResolver.html#method.resource_dir)。

## 8. Windows Requirements

### 8.1 最终用户机器

| 项目 | 要求 |
| --- | --- |
| OS/arch | Windows 10/11 x64；Phase 13 在接近干净的两代系统实测 |
| Web UI runtime | Microsoft Edge WebView2 Evergreen Runtime；installer 检查并补齐 |
| Crawler browser | Google Chrome 或 Microsoft Edge，至少一个；不绑定用户日常 profile |
| Network | 采集目标可访问；默认在线 installer 在缺 WebView2 时还需访问 Microsoft bootstrapper |
| Python / uv | **不需要** |
| Node/npm | **不需要** |
| Rust/Cargo | **不需要** |
| MSVC/Build Tools | **不需要** |
| VC++ Runtime | 当前未知；由 Phase 12.2 native dependency scan + clean-machine smoke 决定是否需要 installer bootstrap，发布前不能留给用户手工猜测 |

WebView2 是 Tauri UI 的生产前置。Tauri Windows installer 默认使用 `downloadBootstrapper`，体积最小；离线 installer 可改用约 127 MiB 的 offline installer。V1 当前没有离线安装需求，保留默认在线 bootstrapper：[Tauri Windows Installer](https://v2.tauri.app/distribute/windows-installer/)、[Microsoft WebView2 distribution](https://learn.microsoft.com/microsoft-edge/webview2/concepts/distribution)。

### 8.2 Build machine only

- Windows x64；
- locked Python 3.11 build environment、PyInstaller（仅 Phase 12.2 获批后新增 build dependency）；
- Node/npm、Rust/Cargo、Tauri CLI；
- NSIS/Tauri bundler toolchain；
- Windows SDK/signing tool 与受保护的 code-signing identity（正式发布时）；
- 不允许从 Linux/macOS 产出未经 Windows 实机验证的 Python bundle。

## 9. Installer Design

| 选项 | 适用点 | 当前缺点 | 选择 |
| --- | --- | --- | --- |
| Tauri NSIS `.exe` | 当前用户安装默认无需管理员；单一、多语言 setup；可配置 WebView2 模式 | 企业 MSI 管理能力较弱 | **V1 首选** |
| Tauri WiX MSI `.msi` | 企业/GPO/标准 MSI 部署 | 需要 WiX/Windows 构建；多一种安装/升级矩阵；当前无企业部署需求 | 暂不做 |
| Tauri `targets="all"` | 一次配置产出多个格式 | 不是第三种 installer；会同时承担 NSIS/MSI 的验证和支持成本 | 改为单一 NSIS target |

Tauri 的 Windows 产物本质上是 WiX MSI 或 NSIS setup：[Windows Installer](https://v2.tauri.app/distribute/windows-installer/)。建议：

- NSIS，per-user/current-user，默认安装到用户 LocalAppData，无管理员权限；
- 默认 `downloadBootstrapper`；只有明确离线交付要求时才增加 offline installer 变体；
- uninstall 默认只移除应用/immutable resources，保留 AppLocalData；删除用户数据必须是单独、明确确认的动作；
- 首个 installer 必须验证 install、launch、repair/reinstall、upgrade、uninstall、reinstall 后数据仍在；
- installer 与 executable 正式对外分发前签名。Tauri 文档指出未签名下载会触发 SmartScreen 信任警告：[Windows Code Signing](https://v2.tauri.app/distribute/sign/windows/)。

## 10. Upgrade Strategy

Phase 12 不实现自动更新。手动 installer upgrade 必须满足：

- 保持 `identifier=com.mediacrawler.desktop` 和 AppLocalData contract 稳定；
- immutable app/sidecar/resources 由 installer 整体替换，不在原地局部改 freezer support files；
- 安装升级前停止 Desktop、Backend、crawler 和 owned browser；不终止 unrelated browser；
- `app.db` 继续用现有 `PRAGMA user_version` 迁移，不引入 Alembic；首次改变 schema 前创建可恢复 backup，并在事务失败时保留旧 DB；
- profile、tasks、results、exports 不进 installer payload，也不因 uninstall/upgrade 删除；
- profile migration 只在浏览器未运行时进行，并保持源目录到目标目录可核对；
- 任务结果索引必须保存实际 data root，升级重启后仍可访问历史结果；
- 版本回退若无法读取较新 schema，应明确拒绝并保留数据，不做 destructive downgrade。

## 11. Security Audit

### 11.1 安装资源 allowlist

Build context 必须从显式文件 allowlist 生成；禁止对 upstream 根目录做递归全量 bundle。以下内容若出现在 staged package 即失败：

- `.env`、Cookie、Bearer token、proxy credential；
- `browser_data`、SQLite、task logs、采集 data、exports；
- real URL/token fixture 或用户诊断报告；
- private signing key/certificate password；
- development `.venv`、build cache、source map（除非明确审计后发布）。

### 11.2 运行时数据

- browser profile 包含 Cookie/session/local storage，按 credential-sensitive data 保护；不进入普通诊断、日志或 support bundle；
- SQLite 当前不应保存 Cookie/token，但保存任务输入、路径和账号状态，仍按用户私有数据处理；
- Backend token 保持每次启动随机、只在 loopback 进程间传递，不写入磁盘；
- 日志继续走现有 redaction；安装版需增加冻结异常/traceback 的敏感字段回归检查；
- open-folder/export 继续以 persisted allowlisted roots 做 canonical path containment，不能因用户自定义 data root 放宽到任意路径；
- resources/hash manifest 可读，用户数据可写，二者不能互相覆盖。

### 11.3 Supply chain 与许可

- upstream 没有 Git，六文件 hash gate 是最低完整性控制；build 还应记录 product commit、lockfile hash、Python/Node/Rust toolchain 和 artifact SHA256；
- Python/Node/Rust 必须从 lockfile/lock artifacts 构建，不在 release job 隐式升级；
- upstream `LICENSE` 明确限制为非商业学习/研究用途，并要求复制时携带许可。任何商业分发、付费交付、大规模用途或再授权在获得书面授权/法律确认前都是 release blocker；
- installer 必须包含 upstream license 与 third-party notices；
- code-signing credential 只存在于受控签名环境，不进入仓库或普通 build log。

## 12. Dependency Audit

### 12.1 Python

产品直接 runtime dependencies：`fastapi`、`pydantic`、`psutil`、`uvicorn`、`websockets`。`httpx`、`pytest` 等为测试/开发用途，不应因产品测试配置自动进入最终用户环境。

upstream 直接/静态可达图包含：

- network/runtime：`aiofiles`、`httpx`、`requests`、`tenacity`、`typer`、`playwright`；
- storage：`aiomysql`、`asyncmy`、`asyncpg`、`aiosqlite`、`motor`、`redis`、`sqlalchemy`、`alembic`；
- data/native：`numpy`、`pandas`、`opencv-python`、`pillow`、`cryptography`、`greenlet`；
- optional output：`openpyxl`、`jieba`、`matplotlib`、`wordcloud`；
- other platform/signing helpers：`pyexecjs` 等。

当前 upstream `main.py` 静态导入七个平台、database 栈，且 `AsyncFileWriter` 顶层导入词云模块，所以“配置没启用”不等于 freezer 会自动排除。Phase 12.2 应以 PyInstaller analysis/report 为证据逐项确认，不手写猜测性 exclude list。`pre-commit`、`pytest`、`pytest-asyncio` 等明确 dev-only。

已锁定的高风险 native/packaging 版本包括 Playwright 1.61.0、cryptography 45.0.7、numpy 2.3.1、pandas 2.2.3、opencv-python 4.11.0.86、Pillow 12.3.0、greenlet 3.5.3。版本记录不是兼容性证明，仍需 frozen smoke。

### 12.2 Rust

直接 runtime/build dependencies：

- runtime：`tauri` 2、`serde` derive、`getrandom`；
- build-only：`tauri-build`。

最终用户只接收已编译 native app，不需要 Rust/Cargo。当前不需要新增 shell/process plugin；现有 stdlib process lifecycle 已覆盖需求。

### 12.3 Node

production frontend：React 19、React DOM、React Router、Ant Design/icons；全部编译进 frontend assets，最终用户不需要 Node。

build/test only：Vite、TypeScript、Tauri CLI、Vitest、Testing Library 及类型包。`node_modules`、test source 和 Vite dev server 不进入 installer。

## 13. Build Pipeline Audit

未来可复现 pipeline 的建议顺序：

```text
1. clean source + branch/version check
2. product lockfile check + upstream six-file hash/license gate
3. run existing Python/Desktop/Rust tests
4. create isolated locked Windows x64 Python build environment
5. PyInstaller onedir sidecar build
6. sidecar-only health/shutdown/crawler-help/fake-process smoke
7. stage explicit engine/resources allowlist and reject denylisted files
8. frontend npm ci + production build
9. Tauri release build with sidecar/resources
10. sign sidecar/app/installer and record artifact hashes/SBOM or dependency manifest
11. NSIS install/upgrade/uninstall smoke on clean Windows 10/11 x64
12. Phase 13 real XHS/Bilibili release gate
```

Build 输出必须在 ignored build/staging 目录；不得回写 upstream 或提交 frozen binaries。Phase 12.1 没有执行上述任何 build。

## 14. Blockers

### P0 — Phase 12.2 前必须决策/解决

1. **分发许可**：upstream 非商业学习许可是否允许计划中的安装包分发，需要书面授权/法律确认；没有确认不得正式发布。
2. **编译期开发路径**：Rust production launcher 仍使用 `CARGO_MANIFEST_DIR` 和仓库 `.venv`。
3. **双重 runtime 依赖**：冻结 Backend 后 crawler 仍要求外部 `uv + python + sibling engine`；必须变成 frozen crawler mode。
4. **读写根混合**：engine resource、result、browser profile 都由 cwd/engine root 推导，无法安全安装到 immutable resource directory。
5. **结果/profile 安全边界**：ResultService/AccountService 仍硬连 `engine_root/data`、`engine_root/browser_data`；custom data/history 重启语义不完整。

### P1 — Installer 前必须解决

1. PyInstaller 对 Playwright、native wheels、动态/静态 import 和 data files 的真实报告/测试尚无；
2. `externalBin + resources` 的 installed relative layout 尚未验证；
3. packaged diagnostics 仍以源码树判断 development，并把 sidecar 标记为 placeholder；
4. stable AppLocalData bootstrap、dev→installed 选择性迁移、DB backup/upgrade smoke 尚无；
5. VC++ Runtime、杀毒软件/SmartScreen 和 code-signing 流程尚未验证；
6. installer 尚未明确只保留/删除哪些 AppLocalData；
7. build resource allowlist、artifact manifest 和 secret scan 尚未实现。

### P2 — Release Gate 前处理或明确接受

1. Backend 端口固定 8765；冲突会安全失败但不能自动换端口；
2. upstream 全平台静态 import 可能使 bundle 过大；先测量再优化；
3. normal close 已通过，安装版 crash/OS shutdown/强杀后的 orphan process 仍需验证；
4. `docs/SETTINGS_DIAGNOSTICS.md` 缺失，不阻断代码打包，但交接文档引用应在后续文档维护时修正。

## 15. 推荐实施顺序

### Phase 12.2 — Backend Sidecar Prototype

- 先取得许可方向和最小 upstream resource/profile-root 补丁授权；
- 新增单一 product-owned freezer entrypoint，保留 development runtime；
- PyInstaller onedir，只做 Backend/crawler 两模式和 explicit roots；
- 生成 analysis/report，确认 native/data/hidden imports；
- 只跑 sidecar health、auth、shutdown、crawler help/fake process 和最小 XHS/Bilibili CLI smoke；
- 不创建 installer，不改 Tauri bundle targets。

### Phase 12.3 — Tauri Resource + User Data Integration

- 配置 externalBin/resources 或经原型证明的等价 onedir resource tree；
- Rust 使用 `resource_dir`、`app_local_data_dir`，移除 production build path；
- 将 result/profile/resource roots 显式传入并持久化历史 root；
- packaged diagnostics、lifecycle、normal/crash close 和端口清理回归；
- 仍不做 auto-update。

### Phase 12.4 — Windows NSIS Installer + Upgrade

- 将 bundle target 收敛为 NSIS current-user；
- 配置 WebView2 default bootstrapper、license/notices、版本和 icon；
- 验证 install/reinstall/upgrade/uninstall 与 AppLocalData 保留；
- 完成 VC runtime、code signing、artifact hash/manifest 与 secret scan。

### Phase 12.5 — Packaging Verification Handoff

- 在干净 Windows 10/11 x64 验证无 Python/uv/Node/Rust 环境启动；
- 验证双平台登录、任务、结果、导出、停止、恢复和 profile 保留；
- 关闭全部 Phase 12 blocker 后，才进入 Phase 13 Release Gate。

## 16. Phase 12.1 Verification

```text
AUDIT DOCUMENT: CREATED
PRODUCT CODE MODIFIED: NO
UPSTREAM MODIFIED: NO
TOOLS INSTALLED: NO
FREEZER BUILD: NOT_RUN
TAURI BUNDLE: NOT_RUN
INSTALLER BUILD: NOT_RUN
UPSTREAM PATCH HASHES: 6/6 MATCH
DEPENDENCIES ADDED: none
```
