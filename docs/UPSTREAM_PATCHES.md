# 上游兼容维护

`vendor/mediacrawler/` 提供当前社交平台采集引擎。产品的工具编排、界面和本地接口位于本仓库。导入记录保存在 `vendor/mediacrawler-source-manifest.json`，打包脚本检查引擎源码和运行资源。

## 当前兼容修改

| 标识 | 维护内容 |
| --- | --- |
| `XHS_BROWSER_001` | 显式选择浏览器归属，只关闭自行创建的资源，小红书搜索按剩余数量截取响应 |
| `TIEBA_SEARCH_001` | 贴吧关键词搜索使用该端点所需的请求方式 |
| `ZHIHU_LOG_001` | 知乎响应日志记录数量和诊断信息 |
| `KUAISHOU_GRAPHQL_001` | 按模块目录读取 GraphQL 文件，供源码和打包程序使用 |
| `BILI_LOGIN_001` | 哔哩哔哩登录入口选择器及兼容处理 |
| `QR_IMAGE_SRC_001` | 读取二维码元素的图片地址并处理空值 |
| `MANAGED_SESSION_001` | 七个平台使用应用管理的登录目录，复用会话，子进程成功退出后确认登录状态 |

开发和打包使用 Python 3.12。依赖版本分别记录在项目、引擎和打包目录的锁文件中。

## 更新引擎

更新时检查平台接口、浏览器退出、数量限制和资源读取，再实际完成一个目标平台任务。通过任务页面查看退出状态，并在结果中心检查采集内容。

现有只读打包资源检查命令如下。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build_backend_sidecar.ps1 -VerifyOnly
```

第三方文件和许可证见 [第三方说明](THIRD_PARTY_NOTICES.md)。新增引擎与任务调度的接入方式见 [引擎说明](ENGINE_LIFECYCLE.md)。
