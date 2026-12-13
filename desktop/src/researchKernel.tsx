import { Alert, Button, Card, Select, Space, Table, Tag, Typography } from "antd";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { ApiError, type Research, type ResearchAction, type ResearchActionInput, type ResearchKernelDetail, type TaskResult } from "./task";
import { useTaskApi } from "./taskApi";

const actionNames = { plan: "生成采集计划", collect: "执行采集计划", analyze: "分析所选结果并保存报告" };

function actionError(reason: unknown): string {
  const messages: Record<string, string> = {
    RESEARCH_REAL_BACKEND_REQUIRED: "浏览器演示不执行研究，请使用桌面应用连接真实后端。",
    RESEARCH_INVALID_STATE: "当前阶段不允许此操作，请刷新研究状态。",
    RESEARCH_IDEMPOTENCY_CONFLICT: "此请求已登记，请刷新调用记录确认结果。",
    RESEARCH_DATASET_INVALID: "所选结果暂时无法读取，请在结果中心检查。",
    RESEARCH_DATASET_OWNERSHIP: "所选任务属于另一项研究。",
    RESEARCH_DATASET_EMPTY: "所选结果没有可分析的正文。",
    RESEARCH_COLLECTION_ACTIVE: "采集仍在运行，请等待结束后分析。",
    RESEARCH_BUSY: "研究步骤正在执行，请等待当前操作完成。",
  };
  return reason instanceof ApiError ? messages[reason.code] ?? `操作未完成（${reason.code}），请查看调用记录。` : "结果尚未确认，请刷新；重试会沿用同一请求。";
}

/** The server owns all transitions; switching research unmounts this view. */
export function ResearchKernel({ research, onRefresh }: { research: Research; onRefresh(): Promise<void> }) {
  const api = useTaskApi();
  const id = research.researchId;
  const [detail, setDetail] = useState<ResearchKernelDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<ResearchAction | "cancel" | null>(null);
  const [results, setResults] = useState<TaskResult[]>([]);
  const [selected, setSelected] = useState<string[] | null>(null);
  const [uncertain, setUncertain] = useState<ResearchAction | null>(null);
  const mounted = useRef(false);
  const generation = useRef(0);
  const currentAction = useRef(false);
  const pending = useRef<{ action: ResearchAction; input: ResearchActionInput } | null>(null);
  const refresh = useCallback(async () => {
    const request = ++generation.current;
    const [next, available] = await Promise.all([api.getResearchKernel(id), api.listResults()]);
    if (mounted.current && generation.current === request) { setDetail(next); setResults(available); }
  }, [api, id]);
  const owned = new Set(research.ownedTasks.map((task) => task.taskId));
  const choices = results.flatMap((result) => result.datasets.filter((dataset) => dataset.recordCount > 0).map((dataset) => ({
    value: JSON.stringify({ taskId: result.taskId, datasetId: dataset.id }),
    label: `${result.platformName} · ${result.taskId} · ${dataset.type}（${dataset.recordCount} 条）`,
    owned: owned.has(result.taskId),
  })));
  const selectedKeys = selected ?? choices.filter((item) => item.owned).map((item) => item.value);

  useEffect(() => {
    mounted.current = true;
    void refresh().catch((reason) => mounted.current && setError(actionError(reason)));
    const timer = window.setInterval(() => {
      void refresh().catch(() => undefined);
    }, 2_000);
    return () => { mounted.current = false; generation.current += 1; window.clearInterval(timer); };
  }, [refresh]);

  const act = async (action: ResearchAction, retry = false) => {
    if (currentAction.current) return;
    const input: ResearchActionInput = retry && pending.current?.action === action ? pending.current.input
      : action === "collect" ? {} : { idempotencyKey: crypto.randomUUID(),
        ...(action === "analyze" ? { datasets: selectedKeys.map((value) => JSON.parse(value)) } : {}) };
    if (action === "analyze" && !input.datasets?.length) { setError("请选择要分析的采集结果。"); return; }
    pending.current = { action, input };
    currentAction.current = true;
    setBusy(action); setError(null);
    try {
      await api.researchAction(id, action, input);
      if (!mounted.current) return;
      pending.current = null; setUncertain(null);
      await Promise.all([refresh(), onRefresh()]);
    } catch (reason) {
      if (!mounted.current) return;
      const unknown = !(reason instanceof ApiError) || (reason.status ?? 0) === 0 || (reason.status ?? 0) >= 500;
      setUncertain(unknown ? action : null);
      if (!unknown) pending.current = null;
      setError(actionError(reason));
      void refresh().catch(() => undefined);
    } finally {
      currentAction.current = false;
      if (mounted.current) setBusy(null);
    }
  };

  const cancel = async () => {
    setBusy("cancel");
    try { await api.cancelResearch(id); if (mounted.current) await Promise.all([refresh(), onRefresh()]); }
    catch (reason) { if (mounted.current) setError(actionError(reason)); }
    finally { if (mounted.current) setBusy(null); }
  };
  const blocked = !!busy || !!uncertain || research.state === "cancelled" || !!detail?.report;
  const active = detail?.modelRuns.some((run) => run.status === "running");
  return <div aria-label="研究流程">
    {error && <Alert className="status-alert" type="error" title={error} />}
    {uncertain && <Alert className="status-alert" type="warning" title="上次请求的结果尚未确认" action={<Button disabled={!!busy} onClick={() => void act(uncertain, true)}>重试原操作</Button>} />}
    <Space wrap className="engine-actions">
      <Button loading={busy === "plan"} disabled={blocked || active || !!detail?.plan} onClick={() => void act("plan")}>{actionNames.plan}</Button>
      <Button loading={busy === "collect"} disabled={blocked || active || !detail?.plan} onClick={() => void act("collect")}>{actionNames.collect}</Button>
      <Button type="primary" loading={busy === "analyze"} disabled={blocked || active || !selectedKeys.length} onClick={() => void act("analyze")}>{actionNames.analyze}</Button>
      {research.cancellable && <Button danger loading={busy === "cancel"} onClick={() => void cancel()}>取消研究</Button>}
    </Space>
    <Typography.Paragraph type="secondary">采集结束后选择结果即可分析，也可以选择已有任务的数据。已保存的报告可在重启后查看。</Typography.Paragraph>
    {detail?.plan && <Card size="small" title="已保存的采集计划" className="section-card">
      <Typography.Paragraph>{detail.plan.timeRange ? `采样时间范围：${detail.plan.timeRange.start} 至 ${detail.plan.timeRange.end}（${detail.plan.timeRange.timeZone}）` : "未限定发布时间；报告会说明实际采样覆盖。"}</Typography.Paragraph>
      <Table size="small" rowKey="operationId" pagination={false} dataSource={detail.plan.operations} columns={[
        { title: "平台", render: (_, operation) => operation.request.platform },
        { title: "模式", render: (_, operation) => operation.request.crawlerType },
        { title: "采集目标", render: (_, operation) => operation.request.input },
        { title: "数量上限", render: (_, operation) => operation.request.maxItems },
      ]} />
    </Card>}
    {!!research.ownedTasks.length && <Card size="small" title="采集任务" className="section-card"><Space wrap>{research.ownedTasks.map((task) => <Link key={task.taskId} to={`/tasks/${task.taskId}`}>{task.platform} · {task.status}{task.errorCode ? `（${task.errorCode}）` : ""}</Link>)}</Space></Card>}
    <Card size="small" title="选择分析结果" className="section-card">
      <Select mode="multiple" aria-label="选择分析结果" style={{ width: "100%" }} value={selectedKeys}
        onChange={setSelected} options={choices} disabled={blocked || active} placeholder="选择已完成任务的数据集" />
    </Card>
    {detail?.report && <Card title="研究报告" className="section-card" extra={<Button onClick={() => {
      const url = URL.createObjectURL(new Blob([detail.report!.markdown], { type: "text/markdown;charset=utf-8" }));
      const anchor = document.createElement("a"); anchor.href = url; anchor.download = `${detail.report!.reportId}.md`; anchor.click(); URL.revokeObjectURL(url);
    }}>下载 Markdown</Button>}>
      <Typography.Paragraph aria-label="报告正文" style={{ whiteSpace: "pre-wrap" }}>{detail.report.markdown}</Typography.Paragraph>
      <Table size="small" rowKey={(item) => item.sourceId ?? item.evidenceVersionId ?? item.datasetId} pagination={false} dataSource={detail.report.citations} columns={[
        { title: "来源", render: (_, item) => <Link to={`/results?task=${encodeURIComponent(item.taskId)}`}>查看采集结果</Link> },
        { title: "结果文件", dataIndex: "datasetId" },
      ]} />
    </Card>}
    {!!detail?.modelRuns.length && <Card size="small" title="模型调用记录" className="section-card"><Table size="small" rowKey="modelRunId" pagination={false} dataSource={detail.modelRuns} columns={[
      { title: "用途", dataIndex: "purpose", render: (value: string) => value === "planning" ? "采集规划" : "结果分析" },
      { title: "状态", dataIndex: "status", render: (value: string) => <Tag>{value}</Tag> },
      { title: "用量", render: (_, run) => run.usage.total_tokens ?? "未返回" },
      { title: "错误", dataIndex: "errorCode" },
    ]} /></Card>}
  </div>;
}
