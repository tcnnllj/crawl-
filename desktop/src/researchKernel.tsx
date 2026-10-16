import { Alert, Button, Card, Collapse, Form, Input, Space, Table, Tag, Typography } from "antd";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { ApiError, type Research, type ResearchAction, type ResearchActionInput, type ResearchKernelDetail } from "./task";
import { useTaskApi } from "./taskApi";

const actionNames = { plan: "生成采集计划", collect: "执行计划 / 归并证据", bind: "绑定所选证据", analyze: "分析并保存报告" };

function actionError(reason: unknown): string {
  const messages: Record<string, string> = {
    RESEARCH_REAL_BACKEND_REQUIRED: "浏览器演示不执行研究，请使用桌面应用连接真实后端。",
    RESEARCH_INVALID_STATE: "当前阶段不允许此操作，请刷新研究状态。",
    RESEARCH_IDEMPOTENCY_CONFLICT: "此请求已登记，请刷新调用记录确认结果。",
    RESEARCH_EVIDENCE_INVALID: "证据不可用，请检查版本与采集结果。",
    RESEARCH_EVIDENCE_OWNERSHIP: "该证据属于另一项研究。",
    RESEARCH_NO_EVIDENCE: "尚无可用证据，请先完成采集并归并结果。",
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
  const [versions, setVersions] = useState("");
  const [uncertain, setUncertain] = useState<ResearchAction | null>(null);
  const mounted = useRef(false);
  const generation = useRef(0);
  const currentAction = useRef(false);
  const pending = useRef<{ action: ResearchAction; input: ResearchActionInput } | null>(null);
  const refresh = useCallback(async () => {
    const request = ++generation.current;
    const next = await api.getResearchKernel(id);
    if (mounted.current && generation.current === request) setDetail(next);
  }, [api, id]);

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
    const input = retry && pending.current?.action === action ? pending.current.input
      : action === "bind" ? { evidenceVersionIds: [...new Set(versions.split(/\s+/).filter(Boolean))] }
      : action === "collect" ? {} : { idempotencyKey: crypto.randomUUID() };
    if (action === "bind" && !input.evidenceVersionIds?.length) { setError("请输入要绑定的精确证据版本 ID。"); return; }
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
      <Button type="primary" loading={busy === "analyze"} disabled={blocked || active || !detail?.bindings.length} onClick={() => void act("analyze")}>{actionNames.analyze}</Button>
      {research.cancellable && <Button danger loading={busy === "cancel"} onClick={() => void cancel()}>取消研究</Button>}
    </Space>
    <Typography.Paragraph type="secondary">每一步由你发起。采集完成后归并证据，再生成一次有来源引用的报告。已保存的报告可在重启后查看。</Typography.Paragraph>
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
    <Card size="small" title={`已绑定证据（${detail?.bindings.length ?? 0}）`} className="section-card">
      <Table size="small" rowKey="evidenceVersionId" pagination={{ pageSize: 5 }} dataSource={detail?.bindings ?? []} columns={[
        { title: "精确版本", dataIndex: "evidenceVersionId", render: (value: string) => <Typography.Text copyable code>{value}</Typography.Text> },
        { title: "结果文件", dataIndex: "datasetId" },
        { title: "来源", render: (_, item) => <Link to={`/results?task=${encodeURIComponent(item.taskId)}`}>查看采集结果</Link> },
      ]} />
      <Collapse ghost items={[{ key: "history", label: "绑定已有结果的证据", children: <Form layout="vertical" onFinish={() => void act("bind")}>
        <Form.Item label="证据版本 ID（每行一个）"><Input.TextArea aria-label="证据版本 ID" value={versions} onChange={(event) => setVersions(event.target.value)} maxLength={8192} rows={2} disabled={blocked || active} /></Form.Item>
        <Button htmlType="submit" disabled={blocked || active} loading={busy === "bind"}>{actionNames.bind}</Button>
      </Form> }]} />
    </Card>
    {detail?.report && <Card title="研究报告" className="section-card" extra={<Button onClick={() => {
      const url = URL.createObjectURL(new Blob([detail.report!.markdown], { type: "text/markdown;charset=utf-8" }));
      const anchor = document.createElement("a"); anchor.href = url; anchor.download = `${detail.report!.reportId}.md`; anchor.click(); URL.revokeObjectURL(url);
    }}>下载 Markdown</Button>}>
      <Typography.Paragraph aria-label="报告正文" style={{ whiteSpace: "pre-wrap" }}>{detail.report.markdown}</Typography.Paragraph>
      <Typography.Text type="secondary" copyable>SHA-256: {detail.report.contentHash}</Typography.Text>
      <Table size="small" rowKey="evidenceVersionId" pagination={false} dataSource={detail.report.citations} columns={[
        { title: "报告引用的版本", dataIndex: "evidenceVersionId" },
        { title: "结果文件", dataIndex: "datasetId" },
        { title: "捕获内容指纹", dataIndex: "contentHash", ellipsis: true },
      ]} />
    </Card>}
    {!!detail?.modelRuns.length && <Card size="small" title="模型调用记录" className="section-card"><Table size="small" rowKey="modelRunId" pagination={false} dataSource={detail.modelRuns} columns={[
      { title: "用途", dataIndex: "purpose", render: (value: string) => value === "planning" ? "采集规划" : "证据分析" },
      { title: "状态", dataIndex: "status", render: (value: string) => <Tag>{value}</Tag> },
      { title: "用量", render: (_, run) => run.usage.total_tokens ?? "未返回" },
      { title: "错误", dataIndex: "errorCode" },
      { title: "输入指纹", dataIndex: "manifestHash", ellipsis: true },
    ]} /></Card>}
  </div>;
}
