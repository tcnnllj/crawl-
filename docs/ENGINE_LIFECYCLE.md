# 采集引擎生命周期与执行边界

[架构入口](ARCHITECTURE.md)

采集引擎是执行信息获取任务的可替换实现。平台定义与引擎适配器分离，使研究编排按能力选择工具，而不依赖某个采集程序的参数、日志或部署形式。本专题记录当前引擎契约。

## 平台与引擎分离

平台适配负责平台标识、支持操作、输入规则和请求验证；引擎适配负责具体运行方式、进程结果解释和标准输出。Engine Registry 提供已注册能力，Selector 在允许集合内依据安装、启用、健康与操作支持选择引擎。TaskService 统一应用默认值和账户占用规则，Scheduler 执行已经选定的任务。

每个任务在排队前保存引擎 ID、版本与选择原因，之后不因安装、更新或设置变化改写。未知历史版本保持未知，不给历史任务补造引擎来源。持久 Research 同样保存创建时的允许引擎集合，不因后来注册表变化扩大范围，详见 [控制平面 API](API_CONTROL_PLANE.md)。

当前内置引擎为 MediaCrawler 与 Crawl4AI 0.9.4。MediaCrawler 负责七个社交平台，使用应用托管登录会话；Crawl4AI 负责 `web/detail` 公开静态网页正文，独立子进程不继承账户、代理或浏览器 profile，不执行页面脚本。每次连接固定经公网地址校验的 IP，重定向重新校验；每页最多 2 MiB HTML，一次最多 10 个 URL。可选引擎 `yt-dlp` 仅支持 Windows x64 的公开 Bilibili `detail`，提供无需账户的独立元数据获取路径；不将上游支持的全部站点、媒体下载或登录能力暴露为产品能力。

## 受信目录与状态

引擎目录是产品控制的封闭目录，不是用户编辑的下载源或任意插件仓库。它固定引擎 ID、版本、运行时、wheel、SHA-256、许可文件及支持能力。实际版本和摘要以目录与安装 manifest 为准，不在架构文档中复制发布流水。

控制面分别公开：

- 安装状态：`not_installed`、`installing`、`installed`、`updating`、`uninstalling`、`failed`。
- 启用状态：是否允许 Selector 选择。
- 健康状态：当前受信运行时是否可用。

安装不表示启用，启用不表示健康。可选引擎首次安装默认禁用，需用户通过已认证控制面显式启用。内置引擎没有可选引擎卸载入口。

安装、更新、卸载、启用和禁用 API 仅接受目录引擎 ID 与 `{}`，不接受执行文件、URL、版本、hash、shell 命令、Cookie、代理或环境变量。生命周期操作不进入 ToolRegistry，模型不能自行改变本地引擎安装与执行能力。

## 生命周期不变量

成功状态转换为：

```text
not_installed → installing → installed
installed     → updating   → installed
installed     → uninstalling → not_installed
```

失败时若旧的验证安装仍可保留，则保持旧安装状态并返回安全操作错误；没有可用验证安装时才进入 `failed`。更新失败不能把残留目录显示为新版本可用。

引擎存储根固定在应用数据库父目录下的 `engines`，后端启动时绑定，不跟随用户可修改的任务或结果存储偏好。安装在同卷 `.staging` 中下载、验证、解包、健康检查后原子提升到 `<engine-id>/<version>`：

```text
<backend-database-parent>/engines/
├── .mediacrawler-engine-root.json
├── .staging/
└── <engine-id>/<version>/
    ├── engine-manifest.json
    └── runtime/
        ├── python.exe
        ├── python313._pth
        ├── LICENSE.txt
        ├── yt_dlp-<version>-py3-none-any.whl
        └── yt-dlp-LICENSE.txt
```

持久安装记录包含目录 ID、版本、wheel 摘要、相对解释器路径、状态、根 marker ID 和安全错误；绝对根从产品位置推导，不从数据库任意路径恢复。恢复、健康检查、更新与删除均需根 marker 匹配、路径安全与 manifest 验证；manifest 记录运行时、wheel、许可来源和每个安装文件的 SHA-256。

非终态任务已绑定某引擎时，拒绝对该引擎的生命周期变更，避免替换排队、启动、登录等待、运行或停止中的执行文件。卸载仅删除目录指定、根 marker 所属且无重解析点的已验证引擎目录，保留任务、结果与 Evidence 历史。

重启只从持久目录版本与受信 manifest 恢复可选适配器；文件缺失、hash 不符或来源不明的目录不注册为可用。旧 standalone `yt-dlp.exe` 布局保持拒绝执行，以 `ENGINE_DISTRIBUTION_LEGACY_REINSTALL_REQUIRED` 请求显式重装。

## 下载与分发边界

可选引擎仅下载产品目录中的官方 Embedded Python 运行时和 PyPI wheel。安装器检查初始 URL、每次重定向和最终 URL；只接受目录允许的 `www.python.org` / `files.pythonhosted.org` HTTPS 目标，不接受 HTTP、URL 凭据、非默认端口或跳到其他主机。每个制品上限 16 MiB，使用前必须符合目录 SHA-256。

下载内容先安全解包与健康检查，再提升至安装目录。wheel 通过固定运行时直接加载，不运行 pip、包解析器、系统 Python、工作区解释器或 PATH 查找。当前可选安装不包含 FFmpeg、浏览器、额外可选依赖或 standalone 可执行包；运行时与 wheel 的许可副本随 manifest 保留。目录中的 `legalReviewRequired` 是该制品集合的工程分类，不能被解读为完整产品的商业发布许可。

## 进程与凭据隔离

进程由 ProcessManager 使用 `create_subprocess_exec` 启动，不通过 shell。解释器、工作目录和 argv 由产品定义；唯一外部业务输入是经过校验的 Bilibili HTTPS URL。采集运行与 staging 健康检查共用隔离启动形式：

```text
python.exe -I -s -E -B -m yt_dlp
  --ignore-config --no-plugin-dirs --no-remote-components
  --no-playlist --dump-single-json --skip-download --no-warnings <url>
```

健康检查使用相同隔离解释器并以 `--version` 检查目录版本。`-I -s -E -B` 排除环境 Python 配置、用户 site packages 和字节码缓存；`python313._pth` 仅允许固定标准库、运行时目录与已验证 wheel。关闭配置文件、外部插件与远程组件发现，不提供自更新工具。

子进程不继承后端环境，只保留任务局部 `TEMP` / `TMP` 以及必要 Windows 变量 `SystemRoot`、`WINDIR`、`ComSpec`。API token、模型凭据、Cookie、代理设置和浏览器资料不会由后端环境传入此账户无关引擎。日志及来源元数据继续经过统一脱敏，包括签名媒体 URL 查询字段。

这些措施控制产品进程可获得的配置与凭据，不是针对同一 Windows 用户下恶意并发进程的操作系统沙箱。

## 标准输出与任务结果

可选引擎只向产品所有的任务目录写标准 `records.jsonl`，Result Center 按适配器无关的输出契约发现记录。平台日志解析只作为内置引擎路径的规则；不同引擎由各自适配器解释结果，不能借另一引擎的日志关键词判断成功。

引擎元数据持久化统一经过 SafeSerializer：当前深度上限 16、节点 4096、Mapping 512 项、Sequence 1024 项，单字符串与 metadata JSON 各 32 KiB，最终引擎记录 64 KiB。预算在遍历期间约束实际工作；超限在写文件前拒绝并返回 `ENGINE_OUTPUT_ERROR`，不将截断元数据当成完整证据。后续捕获遵守 [Evidence](EVIDENCE.md) 的独立快照与验证预算。

进程退出码与数据可用性分别表达。输出后非零退出时，可保留安全解析的任务所属记录，但任务仍失败，结果标为 `partial`；非零退出且无可用输出时返回失败或空结果，不合成成功。取消执行需终止进程树并标记 `cancelled`，不能因已写部分元数据标为完成。

## 失败时的安全行为

| 条件 | 契约 |
| --- | --- |
| 下载失败、hash 不匹配或健康检查失败 | 不提升 staging；可用旧安装保留，否则显示失败 |
| 根 marker 不符、重解析点或文件来源不明 | 拒绝恢复、执行和删除，返回安全错误码 |
| 未安装、未启用、不健康或能力不支持 | Selector 拒绝选择，不伪装为可用 |
| 活动任务已绑定引擎 | 拒绝生命周期修改，保留执行绑定 |
| 配置、插件或环境发现可能改变行为 | 使用固定隔离参数与最小子进程环境 |
| 取消或并发停止 | 使用既有进程树终止；等待和清理不丢失已获取的运行绑定 |
| 输出越界、解析失败或路径不属于任务 | 拒绝不安全输出，不索引任意文件 |
| 部分输出后进程失败 | 保留可用安全记录并明确失败与 partial |
| 重启后安装缺失或损坏 | 显式 `not_installed` / `failed`，不恢复虚构可用状态 |

Desktop 从控制面读取安装、启用、健康与能力状态，生命周期按钮不提供自定义下载或执行输入。界面失败只显示稳定安全错误，不显示 staging 路径、完整命令、原始异常或秘密；保留旧版本不等于当前健康。

当前 Research Kernel 只复用已有引擎选择与执行边界，不扩展引擎生命周期；目标模型见 [Research Kernel Architecture](RESEARCH_KERNEL_ARCHITECTURE.md)。
