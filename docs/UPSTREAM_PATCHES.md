# Upstream Compatibility

[架构入口](ARCHITECTURE.md)

`vendor/mediacrawler/` 提供当前默认社交平台采集引擎；导入时的源码指纹保存在 `vendor/mediacrawler-source-manifest.json`。产品编排、界面、证据与本地控制面位于本仓库；上游兼容修改限定在以下能力边界。打包校验读取源文件指纹和运行时清单，本文件提供维护参考。

## 当前兼容范围

| 标识 | 稳定行为与边界 |
| --- | --- |
| `XHS_BROWSER_001` | CLI 显式选择浏览器归属；只关闭自行创建的资源，保留外部 CDP 上下文；小红书 Search 按剩余请求数量截取响应 |
| `TIEBA_SEARCH_001` | 贴吧关键词 Search 使用该端点所需的无 PC 签名请求；详情与作者接口保留原有签名语义 |
| `ZHIHU_LOG_001` | 知乎响应日志只记录数量和安全诊断，避免输出完整内容与秘密字段 |
| `KUAISHOU_GRAPHQL_001` | 按模块资源目录解析 GraphQL 文件，确保采集与打包模式使用同一资源来源 |
| `BILI_LOGIN_001` | 哔哩哔哩登录入口使用当前选择器和兼容回退，保持会话及采集行为边界 |
| `QR_IMAGE_SRC_001` | 直接读取二维码元素的非空 src 属性，保留 HTTP/data-URI 与空值错误处理 |
| `MANAGED_SESSION_001` | 七个平台统一应用托管 profile；显式登录、非交互验证与采集分离；正常关闭浏览器后保存会话 Cookie，确认子进程成功才显示已登录；失效不自动扫码 |

本轮以 Python 3.12 为开发与打包环境。`aiofiles` 调整为 `>=24.1.0,<26`，兼容 Crawl4AI；Playwright 在两套开发环境及打包锁中均固定到 1.63.0。原项目源码和账号目录不作为运行依赖。

平台页面、接口与资源格式可能变化，注册能力不能保证远端行为永久不变。浏览器资源归属、数量约束和秘密日志边界应在上游更新时重新核实。

## 源文件指纹

打包脚本 [build_backend_sidecar.ps1](../scripts/build_backend_sidecar.ps1) 的受控清单是源文件 SHA-256 与源码树摘要的唯一权威。上游变化后运行下面的只读校验，不在本文复制一份可能过期的哈希表。这些指纹用于引擎兼容校验，不是研究 Evidence 指纹。

## 维护与验证边界

上游升级时，应先检查实际 CLI、平台接口、浏览器清理与资源读取行为，再维护必要的兼容差异；不能盲目重放旧修改。验证应覆盖真实资源归属、请求约束、任务结果与 Evidence，并保留可复查、可重复执行的非秘密端到端产物。

既有只读打包指纹检查入口：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build_backend_sidecar.ps1 -VerifyOnly
```

打包过程同时要求全部七份平台 GraphQL 文件存在且非空。精确版本与文件指纹以打包校验清单为准；第三方分发内容见 [THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES.md)。
