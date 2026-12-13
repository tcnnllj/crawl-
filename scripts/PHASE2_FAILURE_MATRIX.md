# 旧研究读取路径检查

本文件供 `kernel_phase2_acceptance.py` 复制到运行记录中。当前产品方向与待完成工作见 [项目审查](../docs/REFACTOR_REPORT.md)。

在项目根目录运行现有脚本。

```powershell
.venv/Scripts/python.exe scripts/kernel_e2e.py --phase2
```

脚本使用独立后端、采集子进程、数据库和受控模型服务，检查旧研究路径的数据读取行为。运行记录写入 `data/research-mvp-phase2-e2e/`。

| 场景 | 脚本检查的行为 |
| --- | --- |
| P2-PERF | 读取少量记录时的数据库工作量、运行时间和内存占用 |
| P2-ISOLATION | 同类型文件之间的记录归属 |
| P2-OWNERSHIP | 混入其他研究的记录时，整批操作能否正确失败 |
| P2-HISTORY | 原始文件变化或丢失后，分页、搜索、导出、分析与重启后读取是否一致 |
| P2-METADATA | 无效元数据是否在分析前被拒绝 |
| P2-TRANSACTION | 批量操作失败后能否完整回滚 |

这些检查服务于现有实现的维护。新的工具链和模型调度应从用户入口完成真实任务，并检查实际输出。
