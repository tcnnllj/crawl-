import { Alert, Button, Card, Checkbox, Descriptions, Form, Input, Radio, Space, Tag, Typography } from "antd";
import { useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { ApiError, type EngineDefinition, type Research, type ResearchCreateRequest, type ResearchDepth, type ResearchPhase, type ResearchState } from "./task";
import { useTaskApi } from "./taskApi";
import { ResearchKernel } from "./researchKernel";

const stateLabels: Record<ResearchState, string> = {
  queued: "排队中", running: "运行中", paused: "已暂停", completed: "已完成",
  partial: "部分完成", failed: "失败", cancelling: "正在取消", cancelled: "已取消",
};
const phaseLabels: Record<ResearchPhase, string> = {
  planning: "规划中", collecting: "采集中", reporting: "报告中", budget_reached: "已达到预算",
};

function safeResearchError(reason: unknown): string {
  const messages: Record<string, string> = {
    RESEARCH_ALLOWED_ENGINES_EMPTY: "请至少选择一个允许引擎，或使用服务端默认范围。",
    RESEARCH_ENGINE_UNKNOWN: "所选引擎不在受信目录中，请刷新后重新选择。",
    RESEARCH_ENGINES_UNAVAILABLE: "当前没有可用引擎，请到设置检查安装、启用和健康状态。",
    RESEARCH_ENGINE_SNAPSHOT_MISSING: "历史研究缺少允许引擎快照，无法继续新增采集。",
    RESEARCH_NOT_FOUND: "未找到该 Research，请检查 ID。",
    RESEARCH_IDEMPOTENCY_CONFLICT: "该请求与已有研究不一致，请刷新并检查已有 Research。",
    RESEARCH_CONNECTION_UNAVAILABLE: "默认 API 连接不可用，请先检查 API 设置。",
    RESEARCH_WORKER_DEGRADED: "研究服务暂时不可用，请检查本地服务。",
    AI_CONNECTION_REQUIRED: "请先配置可用的默认 API 连接。",
    UNAUTHORIZED: "本地服务认证已失效，请重新打开应用。",
    INVALID_INPUT: "研究请求无效，请检查问题和允许引擎。",
  };
  return reason instanceof ApiError && Object.prototype.hasOwnProperty.call(messages, reason.code)
    ? messages[reason.code]
    : "操作未完成，请检查本地服务后重试。";
}

/** A thin persistent Research control surface; all runtime state belongs to the server. */
export function ResearchPane() {
  const api = useTaskApi();
  const [search, setSearch] = useSearchParams();
  const [engines, setEngines] = useState<EngineDefinition[]>([]);
  const [items, setItems] = useState<Research[]>([]);
  const [research, setResearch] = useState<Research | null>(null);
  const [question, setQuestion] = useState("");
  const [depth, setDepth] = useState<ResearchDepth>("standard");
  const [mode, setMode] = useState<"legacy" | "explicit">("legacy");
  const [explicit, setExplicit] = useState(false);
  const [allowedIds, setAllowedIds] = useState<string[]>([]);
  const [researchId, setResearchId] = useState(search.get("research") ?? "");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [unknownOutcome, setUnknownOutcome] = useState(false);
  const mounted = useRef(false);
  const generation = useRef(0);
  const selectedId = useRef<string | null>(search.get("research"));
  const inFlight = useRef(false);
  const originalRequest = useRef<ResearchCreateRequest | null>(null);

  const refresh = useCallback(async () => {
    const current = ++generation.current;
    const id = selectedId.current;
    try {
      const [nextEngines, page, nextResearch] = await Promise.all([
        api.listEngines(), api.listResearch(), id ? api.getResearch(id) : Promise.resolve(null),
      ]);
      if (!mounted.current || current !== generation.current) return;
      setEngines(nextEngines);
      setItems(page.items);
      setResearch(nextResearch);
      setError(null);
    } catch (reason) {
      if (mounted.current && current === generation.current) setError(safeResearchError(reason));
    }
  }, [api]);

  useEffect(() => {
    mounted.current = true;
    void refresh();
    return () => { mounted.current = false; generation.current += 1; };
  }, [refresh]);

  useEffect(() => {
    const id = search.get("research");
    if (id === selectedId.current) return;
    selectedId.current = id;
    setResearchId(id ?? "");
    setResearch(null);
    void refresh();
  }, [search, refresh]);

  const changing = research && ["queued", "running", "cancelling"].includes(research.state) || research?.ownedTasks.some((task) => !["completed", "failed", "cancelled"].includes(task.status));
  useEffect(() => {
    if (!changing) return;
    const timer = window.setInterval(() => void refresh(), 2_000);
    return () => window.clearInterval(timer);
  }, [changing, refresh]);

  const load = (id: string) => {
    if (inFlight.current || !id.trim()) return;
    selectedId.current = id.trim();
    setResearchId(id.trim());
    setSearch({ research: id.trim() });
    setResearch(null);
    void refresh();
  };

  const create = async (retry = false) => {
    if (inFlight.current || (unknownOutcome && !retry)) return;
    let request = retry ? originalRequest.current : null;
    if (!retry) {
      if (!question.trim()) { setError("请输入研究问题"); return; }
      if (explicit && !allowedIds.length) {
        setError("请至少选择一个允许引擎，或使用服务端默认范围。");
        return;
      }
      request = {
        mode,
        question: question.trim(), depth, idempotencyKey: `research-ui-${crypto.randomUUID()}`,
        ...(explicit ? { allowedEngineIds: [...allowedIds] } : {}),
      };
      originalRequest.current = request;
    }
    if (!request) return;
    inFlight.current = true;
    setSubmitting(true);
    setError(null);
    try {
      const created = await api.createResearch(request);
      if (!mounted.current) return;
      originalRequest.current = null;
      setUnknownOutcome(false);
      selectedId.current = created.researchId;
      setResearchId(created.researchId);
      setSearch({ research: created.researchId });
      setResearch(null);
      await refresh();
    } catch (reason) {
      if (!mounted.current) return;
      // An initial 4xx rejection can release the request. Once an outcome is
      // unknown, a retry rejection cannot disprove earlier persistence.
      const status = reason instanceof ApiError ? reason.status ?? 0 : 0;
      const conflict = reason instanceof ApiError && reason.code === "RESEARCH_IDEMPOTENCY_CONFLICT";
      const rejected = status >= 400 && status < 500 && !conflict && !retry;
      if (rejected) originalRequest.current = null;
      setUnknownOutcome(!rejected);
      setError(safeResearchError(reason));
    } finally {
      inFlight.current = false;
      if (mounted.current) setSubmitting(false);
    }
  };

  const locked = submitting || unknownOutcome;
  return <Card className="section-card" title="研究工作台" extra={<Button onClick={() => void refresh()}>刷新研究</Button>}>
    <Typography.Paragraph type="secondary">自动研究由模型选择已注册工具，完成采集和分析。分步研究由你分别发起规划、采集和结果分析。</Typography.Paragraph>
    {error && <Alert className="status-alert" type="error" showIcon title={error} />}
    {unknownOutcome && <Alert className="status-alert" type="warning" showIcon title="创建结果尚未确认；重试会使用原请求，避免重复创建。" action={<Button loading={submitting} onClick={() => void create(true)}>重试原请求</Button>} />}
    <Form layout="vertical" onFinish={() => void create()}>
      <Form.Item label="持久研究问题" required>
        <Input.TextArea aria-label="持久研究问题" rows={3} maxLength={10_000} value={question} disabled={locked} onChange={(event) => setQuestion(event.target.value)} />
      </Form.Item>
      <Form.Item label="研究深度">
        <Radio.Group value={depth} disabled={locked} onChange={(event) => setDepth(event.target.value as ResearchDepth)}>
          <Radio value="standard">标准研究</Radio><Radio value="deep">深入研究</Radio>
        </Radio.Group>
      </Form.Item>
      <Form.Item label="执行方式">
        <Radio.Group value={mode} disabled={locked} onChange={(event) => setMode(event.target.value)}>
          <Radio value="legacy">自动工具研究</Radio><Radio value="explicit">分步研究</Radio>
        </Radio.Group>
      </Form.Item>
      <Form.Item label="允许引擎">
        <Space orientation="vertical">
          <Checkbox checked={explicit} disabled={locked} onChange={(event) => setExplicit(event.target.checked)}>自选允许引擎</Checkbox>
          {!explicit && <Typography.Text type="secondary">默认范围由服务端在创建时确定并保存。</Typography.Text>}
          {engines.map((engine) => <Checkbox
            key={engine.engineId}
            checked={explicit && allowedIds.includes(engine.engineId)}
            disabled={!explicit || locked}
            onChange={(event) => setAllowedIds((previous) => event.target.checked ? [...previous, engine.engineId] : previous.filter((id) => id !== engine.engineId))}
          >{engine.displayName} ({engine.engineId})</Checkbox>)}
          {explicit && <Typography.Text type="secondary">勾选表示允许范围；实际执行仍由服务端检查安装、启用、健康和请求能力。</Typography.Text>}
        </Space>
      </Form.Item>
      <Button type="primary" htmlType="submit" loading={submitting} disabled={locked} onClick={(event) => { event.preventDefault(); void create(); }}>创建研究</Button>
    </Form>
    <Typography.Title level={5}>已有 Research</Typography.Title>
    <Space wrap>{items.map((item) => <Button key={item.researchId} disabled={submitting} onClick={() => load(item.researchId)}>打开 {item.researchId}</Button>)}</Space>
    <Form layout="inline" className="engine-actions" onFinish={() => load(researchId)}>
      <Form.Item label="Research ID"><Input aria-label="Research ID" value={researchId} disabled={submitting} onChange={(event) => setResearchId(event.target.value)} /></Form.Item>
      <Button htmlType="submit" disabled={submitting}>加载 Research</Button>
    </Form>
    {research && <section aria-label="Research 详情" className="section-card">
      <Descriptions bordered size="small" column={1} items={[
        { key: "id", label: "Research ID", children: research.researchId },
        { key: "state", label: "状态", children: research.mode === "explicit" && research.state === "paused" ? "等待下一步操作" : stateLabels[research.state] },
        { key: "phase", label: "阶段", children: phaseLabels[research.phase] },
        { key: "question", label: "问题", children: research.question },
        { key: "engines", label: "创建时允许引擎", children: research.allowedEngineIds === null
          ? "历史记录未保存允许引擎快照，无法确定创建时范围。"
          : <Space wrap>{research.allowedEngineIds.map((id) => <Tag key={id}>{id}</Tag>)}</Space> },
      ]} />
      {research.mode === "explicit" ? <ResearchKernel key={research.researchId} research={research} onRefresh={refresh} />
        : <Card title="自动工具研究" className="section-card">
          <Typography.Paragraph>模型调用 {research.usage.modelCalls} 次，工具执行 {research.usage.toolCalls} 次，采集任务 {research.usage.collectionTasks} 项。</Typography.Paragraph>
          <Typography.Paragraph style={{ whiteSpace: "pre-wrap" }}>{research.resultText ?? "模型会从已注册工具中选择操作，进度自动更新。"}</Typography.Paragraph>
          <Space wrap>
            {research.cancellable && <Button onClick={() => void api.cancelResearch(research.researchId).then(refresh).catch((reason) => setError(safeResearchError(reason)))}>取消研究</Button>}
            {research.resumable && <Button onClick={() => void api.resumeResearch(research.researchId).then(refresh).catch((reason) => setError(safeResearchError(reason)))}>继续研究</Button>}
            {research.resultText && <Button onClick={() => {
              const url = URL.createObjectURL(new Blob([research.resultText!], { type: "text/markdown;charset=utf-8" }));
              const anchor = document.createElement("a"); anchor.href = url; anchor.download = `${research.researchId}.md`; anchor.click(); URL.revokeObjectURL(url);
            }}>下载报告</Button>}
          </Space>
        </Card>}
    </section>}
  </Card>;
}
