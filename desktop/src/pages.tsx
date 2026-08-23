import { DownloadOutlined, FolderOpenOutlined, PlayCircleOutlined, PlusOutlined, StopOutlined } from "@ant-design/icons";
import {
  Alert,
  App as AntApp,
  Button,
  Card,
  Col,
  Collapse,
  Descriptions,
  Drawer,
  Empty,
  Form,
  Input,
  InputNumber,
  Pagination,
  Row,
  Select,
  Space,
  Statistic,
  Switch,
  Table,
  Tabs,
  Tag,
  Typography,
} from "antd";
import { useEffect, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { crawlerTypeLabel, ErrorBlock, formatTime, LoadingBlock, StatusTag, TaskTable } from "./components";
import { useBackendRuntime } from "./desktopRuntime";
import type { AccountStatus, CreateTaskRequest, CrawlerType, PlatformDefinition, PlatformSession, ResultDataset, ResultRecord, Task, TaskLog, TaskResult, TaskStatus } from "./task";
import { useTaskApi } from "./taskApi";

export function DashboardPage() {
  const api = useTaskApi();
  const navigate = useNavigate();
  const [state, setState] = useState<{ loading: boolean; tasks: Task[]; error: string | null }>({ loading: true, tasks: [], error: null });
  useEffect(() => {
    let active = true;
    api.listTasks().then(
      (tasks) => active && setState({ loading: false, tasks, error: null }),
      (error: Error) => active && setState({ loading: false, tasks: [], error: error.message }),
    );
    return () => { active = false; };
  }, [api]);
  if (state.loading) return <LoadingBlock />;
  if (state.error) return <ErrorBlock message={state.error} />;
  const count = (statuses: TaskStatus[]) => state.tasks.filter((task) => statuses.includes(task.status)).length;
  return (
    <Page title="工作台" subtitle="任务运行概览与最近活动">
      <Row gutter={[16, 16]}>
        {[
          ["任务总数", state.tasks.length],
          ["运行中", count(["starting", "waiting_login", "running", "stopping"])],
          ["排队中", count(["queued"])],
          ["已完成", count(["completed"])],
          ["失败", count(["failed"])],
        ].map(([title, value]) => <Col flex="1 1 150px" key={title}><Card><Statistic title={title} value={value} /></Card></Col>)}
      </Row>
      <Card title="最近任务" className="section-card" extra={<Button type="primary" icon={<PlusOutlined />} onClick={() => navigate("/new")}>新建任务</Button>}>
        <TaskTable tasks={state.tasks.slice(0, 5)} onOpen={(task) => navigate(`/tasks/${task.id}`)} />
      </Card>
    </Page>
  );
}

export function NewTaskPage() {
  const api = useTaskApi();
  const navigate = useNavigate();
  const { message } = AntApp.useApp();
  const [form] = Form.useForm<CreateTaskRequest>();
  const [platforms, setPlatforms] = useState<PlatformDefinition[]>([]);
  const [platformError, setPlatformError] = useState<string | null>(null);
  const platformId = Form.useWatch("platform", form) ?? platforms[0]?.id;
  const platform = platforms.find((item) => item.id === platformId);
  const crawlerType = Form.useWatch("crawlerType", form) ?? platform?.crawlerTypes[0] ?? "search";
  const comments = Form.useWatch("comments", form) ?? false;
  const label = platform?.inputs[crawlerType] ?? "采集目标";
  useEffect(() => {
    let active = true;
    api.listPlatforms().then(
      (items) => { if (active) { setPlatforms(items); setPlatformError(null); } },
      (reason: Error) => active && setPlatformError(reason.message),
    );
    return () => { active = false; };
  }, [api]);
  const selectPlatform = (id: string) => {
    const next = platforms.find((item) => item.id === id);
    if (!next) return;
    const currentType = form.getFieldValue("crawlerType");
    form.setFieldsValue({
      platform: id,
      crawlerType: next.crawlerTypes.includes(currentType) ? currentType : next.crawlerTypes[0],
      loginType: next.loginMethods[0],
      maxItems: next.defaults.maxItems,
      comments: next.defaults.comments,
      subComments: next.defaults.subComments,
      headless: next.defaults.headless,
      saveOption: next.result.formats[0],
    });
  };
  const submit = async (request: CreateTaskRequest) => {
    try {
      const task = await api.createTask(request);
      message.success("任务已创建，等待手动启动");
      navigate(`/tasks/${task.id}`);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "创建任务失败");
    }
  };
  if (platformError) return <ErrorBlock message={platformError} />;
  if (!platforms.length) return <LoadingBlock />;
  return (
    <Page title="新建任务" subtitle="创建任务不会自动开始采集">
      <Card className="form-card">
        <Form<CreateTaskRequest>
          form={form}
          layout="vertical"
          initialValues={{
            platform: platforms[0].id,
            crawlerType: platforms[0].crawlerTypes[0],
            loginType: platforms[0].loginMethods[0],
            maxItems: platforms[0].defaults.maxItems,
            comments: platforms[0].defaults.comments,
            subComments: platforms[0].defaults.subComments,
            saveOption: platforms[0].result.formats[0],
            headless: platforms[0].defaults.headless,
          }}
          onFinish={submit}
        >
          <Row gutter={16}>
            <Col span={12}><Form.Item name="platform" label="平台" rules={[{ required: true }]}><Select onChange={selectPlatform} options={platforms.map((item) => ({ value: item.id, label: item.name }))} /></Form.Item></Col>
            <Col span={12}><Form.Item name="crawlerType" label="采集模式" rules={[{ required: true }]}><Select options={crawlerOptions.filter((item) => platform?.crawlerTypes.includes(item.value))} /></Form.Item></Col>
          </Row>
          <Form.Item name="input" label={label} rules={[{ required: true, whitespace: true, message: `请输入${label}` }]}>
            <Input placeholder={`请输入${label}`} allowClear />
          </Form.Item>
          <Form.Item name="loginType" label="登录方式"><Select options={platform?.loginMethods.map((value) => ({ value, label: loginTypeLabel(value) }))} /></Form.Item>
          <Collapse ghost items={[{ key: "advanced", label: "高级选项", forceRender: true, children: (
            <Row gutter={16}>
              <Col span={12}><Form.Item name="maxItems" label="最大采集数量" rules={[{ required: true }]}><InputNumber min={crawlerType === "search" ? platform?.limits.minItems : 1} max={platform?.limits.maxItems} style={{ width: "100%" }} /></Form.Item></Col>
              <Col span={12}><Form.Item name="saveOption" label="保存格式"><Select options={platform?.result.formats.map((value) => ({ value, label: value.toUpperCase() }))} /></Form.Item></Col>
              {platform?.capabilities.comments && <Col span={8}><Form.Item name="comments" label="采集评论" valuePropName="checked"><Switch /></Form.Item></Col>}
              {platform?.capabilities.subComments && <Col span={8}><Form.Item name="subComments" label="采集二级评论" valuePropName="checked" rules={[{ validator: (_, value) => value && !comments ? Promise.reject(new Error("采集二级评论需要同时采集评论")) : Promise.resolve() }]}><Switch disabled={!comments} /></Form.Item></Col>}
              <Col span={8}><Form.Item name="headless" label="无头模式" valuePropName="checked"><Switch /></Form.Item></Col>
            </Row>
          ) }]} />
          <Button type="primary" htmlType="submit" icon={<PlusOutlined />} size="large">创建任务</Button>
        </Form>
      </Card>
    </Page>
  );
}

export function TasksPage() {
  const api = useTaskApi();
  const navigate = useNavigate();
  const { message } = AntApp.useApp();
  const [tasks, setTasks] = useState<Task[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let active = true;
    api.listTasks().then(
      (items) => { if (active) { setTasks(items); setError(null); setLoading(false); } },
      (reason: Error) => { if (active) { setError(reason.message); setLoading(false); } },
    );
    return () => { active = false; };
  }, [api]);
  const act = async (action: "start" | "stop", task: Task) => {
    try {
      const updated = action === "start" ? await api.startTask(task.id) : await api.stopTask(task.id);
      setTasks((items) => items.map((item) => item.id === updated.id ? updated : item));
      message.success(action === "start" ? "任务已加入队列" : "已请求停止任务");
    } catch (reason) {
      message.error(reason instanceof Error ? reason.message : "操作失败");
    }
  };
  return (
    <Page title="任务" subtitle="查看和控制采集任务">
      {error ? <ErrorBlock message={error} /> : <Card><TaskTable tasks={tasks} loading={loading} onOpen={(task) => navigate(`/tasks/${task.id}`)} onStart={(task) => void act("start", task)} onStop={(task) => void act("stop", task)} /></Card>}
    </Page>
  );
}

export function TaskDetailPage() {
  const { id = "" } = useParams();
  const api = useTaskApi();
  const navigate = useNavigate();
  const { message } = AntApp.useApp();
  const [task, setTask] = useState<Task | null>(null);
  const [logs, setLogs] = useState<TaskLog[]>([]);
  const [taskResult, setTaskResult] = useState<TaskResult | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let active = true;
    Promise.all([api.getTask(id), api.getLogs(id)]).then(
      ([nextTask, nextLogs]) => { if (active) { setTask(nextTask); setLogs(nextLogs); setLoading(false); } },
      (reason: Error) => { if (active) { setError(reason.message); setLoading(false); } },
    );
    void api.getTaskResult(id).then((result) => active && setTaskResult(result), () => undefined);
    let unsubscribe = () => {};
    try {
      unsubscribe = api.subscribeTask(id, (event) => {
        if (!active) return;
        if (event.type === "LOG") {
          const { source, message: logMessage } = event.data;
          if ((source === "STDOUT" || source === "STDERR") && typeof logMessage === "string") {
            const logSource: TaskLog["source"] = source;
            setLogs((items) => [...items, { timestamp: event.timestamp, source: logSource, message: logMessage }].slice(-1_000));
          }
        } else {
          void api.getTask(id).then((nextTask) => active && setTask(nextTask), (reason: Error) => active && setError(reason.message));
          if (["COMPLETED", "FAILED"].includes(event.type) || ["completed", "failed", "cancelled"].includes(String(event.data.status))) {
            window.setTimeout(() => void api.getTaskResult(id).then((result) => active && setTaskResult(result), () => undefined), 100);
          }
        }
      });
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "订阅任务失败");
      setLoading(false);
    }
    return () => { active = false; unsubscribe(); };
  }, [api, id]);
  const act = async (action: "start" | "stop") => {
    try {
      setTask(action === "start" ? await api.startTask(id) : await api.stopTask(id));
      message.success(action === "start" ? "任务已加入队列" : "已请求停止任务");
    } catch (reason) {
      message.error(reason instanceof Error ? reason.message : "操作失败");
    }
  };
  if (loading) return <LoadingBlock />;
  if (error || !task) return <ErrorBlock message={error ?? "任务不存在"} />;
  return (
    <Page title="任务详情" subtitle={task.id} actions={(
      <Space>
        {task.status === "pending" && <Button type="primary" icon={<PlayCircleOutlined />} onClick={() => void act("start")}>开始采集</Button>}
        {["queued", "starting", "waiting_login", "running"].includes(task.status) && <Button danger icon={<StopOutlined />} onClick={() => void act("stop")}>停止任务</Button>}
      </Space>
    )}>
      {task.status === "waiting_login" && <Alert className="status-alert" type="warning" showIcon title="等待登录" description={`请在已打开的浏览器中完成${task.platformName}登录。登录完成后任务会自动继续。`} />}
      {task.status === "failed" && <Alert className="status-alert" type="error" showIcon title={errorText(task).title} description={errorText(task).detail} />}
      <Card>
        <Tabs items={[
          { key: "overview", label: "概览", children: <TaskOverview task={task} /> },
          { key: "results", label: `结果 (${taskResult?.recordCount ?? 0})`, children: taskResult ? (
            <ResultSummary result={taskResult} onOpen={() => navigate(`/results?task=${task.id}`)} />
          ) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无已归档结果" /> },
          { key: "logs", label: `日志 (${logs.length})`, children: <TaskLogs logs={logs} /> },
        ]} />
      </Card>
    </Page>
  );
}

function TaskOverview({ task }: { task: Task }) {
  return <Descriptions bordered size="small" column={2} items={[
    { key: "id", label: "任务 ID", children: <Typography.Text copyable>{task.id}</Typography.Text> },
    { key: "status", label: "状态", children: <StatusTag status={task.status} /> },
    { key: "platform", label: "平台", children: task.platformName },
    { key: "type", label: "模式", children: crawlerTypeLabel(task.crawlerType) },
    { key: "input", label: "目标", children: task.input, span: 2 },
    { key: "created", label: "创建时间", children: formatTime(task.createdAt) },
    { key: "started", label: "开始时间", children: formatTime(task.startedAt) },
    { key: "finished", label: "结束时间", children: formatTime(task.finishedAt) },
    { key: "exit", label: "退出码", children: task.exitCode ?? "—" },
    { key: "errorCode", label: "错误代码", children: task.errorCode ?? "—" },
    { key: "error", label: "错误信息", children: task.errorMessage ?? "—" },
  ]} />;
}

function TaskLogs({ logs }: { logs: TaskLog[] }) {
  if (!logs.length) return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无日志" />;
  return <div className="log-panel" aria-label="任务日志">{logs.map((line, index) => (
    <div className={`log-line ${line.source.toLowerCase()}`} key={`${line.timestamp}-${index}`}>
      <span>{formatTime(line.timestamp)}</span><strong>{line.source}</strong><span>{line.message}</span>
    </div>
  ))}</div>;
}

export function ResultsPage() {
  const api = useTaskApi();
  const [search, setSearch] = useSearchParams();
  const [results, setResults] = useState<TaskResult[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [platformFilter, setPlatformFilter] = useState<string>();
  const selectedId = search.get("task");
  useEffect(() => {
    let active = true;
    api.listResults().then(
      (items) => { if (active) { setResults(items); setLoading(false); } },
      (reason: Error) => { if (active) { setError(reason.message); setLoading(false); } },
    );
    return () => { active = false; };
  }, [api]);
  if (loading) return <LoadingBlock />;
  if (error) return <ErrorBlock message={error} />;
  const selected = results.find((item) => item.taskId === selectedId) ?? null;
  const visibleResults = platformFilter ? results.filter((item) => item.platform === platformFilter) : results;
  const resultPlatforms = [...new Map(results.map((item) => [item.platform, item.platformName])).entries()];
  return (
    <Page title="结果中心" subtitle="浏览、搜索并导出任务采集结果">
      <Card extra={<Select allowClear placeholder="全部平台" value={platformFilter} onChange={setPlatformFilter} style={{ width: 150 }} options={resultPlatforms.map(([value, label]) => ({ value, label }))} />}>
        <Table<TaskResult>
          rowKey="id"
          size="middle"
          dataSource={visibleResults}
          pagination={{ pageSize: 8, hideOnSinglePage: true }}
          locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无采集结果" /> }}
          columns={[
            { title: "任务 ID", dataIndex: "taskId", render: (value: string) => <Typography.Text code>{value.slice(0, 18)}</Typography.Text> },
            { title: "平台", dataIndex: "platform", width: 100, render: (_, result) => result.platformName },
            { title: "模式", dataIndex: "crawlerType", width: 100, render: crawlerTypeLabel },
            { title: "结果状态", dataIndex: "status", width: 120, render: resultStatusTag },
            { title: "记录数", dataIndex: "recordCount", width: 100 },
            { title: "发现时间", dataIndex: "discoveredAt", width: 180, render: formatTime },
            { title: "操作", width: 90, render: (_, result) => <Button size="small" onClick={() => setSearch({ task: result.taskId })}>查看</Button> },
          ]}
        />
      </Card>
      {selected && <ResultViewer result={selected} />}
    </Page>
  );
}

export function AccountsPage() {
  const api = useTaskApi();
  const { message, modal } = AntApp.useApp();
  const [accounts, setAccounts] = useState<PlatformSession[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [acting, setActing] = useState<string | null>(null);
  const pending = accounts.some((account) => ["verifying", "waiting_login"].includes(account.status));

  useEffect(() => {
    let active = true;
    api.listAccounts().then(
      (items) => { if (active) { setAccounts(items); setError(null); setLoading(false); } },
      (reason: Error) => { if (active) { setError(reason.message); setLoading(false); } },
    );
    return () => { active = false; };
  }, [api]);

  useEffect(() => {
    if (!pending) return;
    const timer = window.setInterval(() => void api.listAccounts().then(setAccounts, () => undefined), 1_000);
    return () => window.clearInterval(timer);
  }, [api, pending]);

  const run = async (action: "verify" | "login" | "relogin" | "logout", account: PlatformSession) => {
    setActing(`${account.platform}:${action}`);
    try {
      const updated = action === "verify" ? await api.verifyAccount(account.platform)
        : action === "login" ? await api.loginAccount(account.platform)
        : action === "relogin" ? await api.reloginAccount(account.platform)
        : await api.logoutAccount(account.platform);
      setAccounts((items) => items.map((item) => item.platform === updated.platform ? updated : item));
      message.success(action === "logout" ? "已退出登录" : "账号操作已开始");
    } catch (reason) {
      message.error(reason instanceof Error ? reason.message : "账号操作失败");
    } finally {
      setActing(null);
    }
  };

  const confirm = (action: "relogin" | "logout", account: PlatformSession) => modal.confirm({
    title: action === "logout" ? `退出${account.platformName}登录？` : `重新登录${account.platformName}？`,
    content: "这会删除该平台由本应用管理的浏览器会话，不会影响其他浏览器配置。",
    okText: "继续",
    okButtonProps: { danger: true },
    cancelText: "取消",
    onOk: () => run(action, account),
  });

  if (loading) return <LoadingBlock />;
  if (error) return <ErrorBlock message={error} />;
  return <Page title="账号管理" subtitle="验证和维护采集任务复用的平台登录会话">
    <Alert className="status-alert" type="info" showIcon title="登录在独立浏览器窗口中完成" description="这里只保存会话状态与验证时间，不保存 Cookie、令牌或密码。" />
    <Row gutter={[16, 16]}>
      {accounts.map((account) => <Col xs={24} lg={12} key={account.platform}>
        <Card title={account.platformName} extra={accountStatusTag(account.status)}>
          {account.status === "waiting_login" && <Alert className="status-alert" type="warning" showIcon title="等待扫码登录" description={`请在已打开的浏览器中完成${account.platformName}登录。`} />}
          {account.status === "error" && <Alert className="status-alert" type="error" showIcon title={account.errorCode ?? "账号操作失败"} description={account.errorMessage} />}
          <Descriptions size="small" column={1} items={[
            { key: "verified", label: "最后验证", children: formatTime(account.lastVerifiedAt) },
            { key: "profile", label: "托管会话", children: <Typography.Text code>{account.profileId}</Typography.Text> },
          ]} />
          <Space wrap>
            <Button disabled={pending} loading={acting === `${account.platform}:verify`} onClick={() => void run("verify", account)}>验证状态</Button>
            {account.status !== "logged_in" && <Button type="primary" disabled={pending} loading={acting === `${account.platform}:login`} onClick={() => void run("login", account)}>登录</Button>}
            {["logged_in", "expired", "error"].includes(account.status) && <Button disabled={pending} loading={acting === `${account.platform}:relogin`} onClick={() => confirm("relogin", account)}>重新登录</Button>}
            {account.supportsLogout && account.status !== "logged_out" && <Button danger disabled={pending} loading={acting === `${account.platform}:logout`} onClick={() => confirm("logout", account)}>退出登录</Button>}
          </Space>
        </Card>
      </Col>)}
    </Row>
  </Page>;
}

export function SettingsPage() {
  const backend = useBackendRuntime();
  const status = backend.status === "ready" ? "已连接" : backend.status === "starting" ? "启动中" : "已断开";
  return <Page title="设置" subtitle="桌面应用基础配置预览"><Card><Descriptions column={1} items={[
    { key: "theme", label: "主题", children: <Select value="light" disabled style={{ width: 180 }} options={[{ value: "light", label: "浅色" }]} /> },
    { key: "language", label: "语言", children: <Select value="zh-CN" disabled style={{ width: 180 }} options={[{ value: "zh-CN", label: "简体中文" }]} /> },
    { key: "data", label: "数据目录", children: <Typography.Text type="secondary">由本地服务管理</Typography.Text> },
    { key: "backend", label: "本地服务", children: <Typography.Text type={backend.status === "ready" ? "success" : "danger"}>{status}</Typography.Text> },
    { key: "address", label: "服务地址", children: <Typography.Text code>{backend.address}</Typography.Text> },
  ]} /></Card></Page>;
}

function ResultSummary({ result, onOpen }: { result: TaskResult; onOpen: () => void }) {
  return <Space direction="vertical" size="middle">
    <Space><span>结果状态：</span>{resultStatusTag(result.status)}<span>记录数：{result.recordCount}</span></Space>
    <Typography.Text type="secondary">{result.datasets.map((dataset) => `${dataset.type} · ${dataset.recordCount}`).join("，") || "未发现结果文件"}</Typography.Text>
    <Button type="primary" onClick={onOpen}>在结果中心查看</Button>
  </Space>;
}

function ResultViewer({ result }: { result: TaskResult }) {
  const api = useTaskApi();
  const { message } = AntApp.useApp();
  const [datasetId, setDatasetId] = useState(result.datasets[0]?.id ?? "");
  const [page, setPage] = useState(1);
  const [query, setQuery] = useState("");
  const [records, setRecords] = useState<ResultRecord[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<ResultRecord | null>(null);
  const [exportFormat, setExportFormat] = useState<"json" | "jsonl" | "csv">("jsonl");
  const dataset = result.datasets.find((item) => item.id === datasetId) ?? result.datasets[0];
  useEffect(() => {
    const next = result.datasets[0]?.id ?? "";
    setDatasetId(next);
    setPage(1);
  }, [result.id]);
  useEffect(() => {
    if (!dataset || dataset.format === "excel" || result.status === "missing") return;
    let active = true;
    setLoading(true);
    api.getResultRecords(result.taskId, dataset.id, (page - 1) * 50, 50, query).then(
      (response) => { if (active) { setRecords(response.items); setTotal(response.total); setError(null); setLoading(false); } },
      (reason: Error) => { if (active) { setError(reason.message); setLoading(false); } },
    );
    return () => { active = false; };
  }, [api, dataset, page, query, result.status, result.taskId]);
  const exportData = async () => {
    if (!dataset) return;
    try {
      const output = await api.exportResult(result.taskId, dataset.id, exportFormat);
      message.success(`已导出 ${output.recordCount} 条记录：${output.fileName}`);
    } catch (reason) {
      message.error(reason instanceof Error ? reason.message : "导出失败");
    }
  };
  const openFolder = async () => {
    try {
      await api.openResultFolder(result.taskId);
    } catch (reason) {
      message.error(reason instanceof Error ? reason.message : "无法打开结果目录");
    }
  };
  return <Card className="section-card" title={`任务结果 · ${result.taskId}`} extra={<Button icon={<FolderOpenOutlined />} onClick={() => void openFolder()}>打开结果目录</Button>}>
    {result.status === "missing" && <Alert type="error" showIcon title="结果文件已不存在" description="索引仍保留，但原始结果文件已被移动或删除。" />}
    {result.status === "discovery_failed" && <Alert type="error" showIcon title="结果发现失败" description={result.errorMessage} />}
    {!result.datasets.length ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="该任务没有可浏览的数据集" /> : <>
      <Tabs activeKey={dataset?.id} onChange={(id) => { setDatasetId(id); setPage(1); }} items={result.datasets.map((item) => ({ key: item.id, label: `${datasetLabel(item)} (${item.recordCount})` }))} />
      {dataset?.format === "excel" ? <Alert type="info" showIcon title="Excel 文件已归档" description="当前版本提供文件元数据与打开目录；表格预览需后续加入 Excel 读取能力。" /> : <>
        <Space className="result-toolbar" wrap>
          <Input.Search allowClear placeholder="搜索标题、正文或作者" onSearch={(value) => { setQuery(value); setPage(1); }} style={{ width: 320 }} />
          <Select value={exportFormat} onChange={setExportFormat} options={["jsonl", "json", "csv"].map((value) => ({ value, label: value.toUpperCase() }))} style={{ width: 110 }} />
          <Button icon={<DownloadOutlined />} onClick={() => void exportData()}>导出</Button>
        </Space>
        {error ? <ErrorBlock message={error} /> : <Table<ResultRecord>
          rowKey={(record) => String(record.normalized.id ?? JSON.stringify(record.normalized))}
          loading={loading}
          dataSource={records}
          pagination={false}
          onRow={(record) => ({ onClick: () => setSelected(record) })}
          columns={recordColumns(dataset)}
          locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无匹配记录" /> }}
        />}
        <Pagination className="result-pagination" current={page} pageSize={50} total={total} hideOnSinglePage onChange={setPage} showTotal={(value) => `共 ${value} 条`} />
      </>}
    </>}
    <Drawer title="记录详情" size="large" open={Boolean(selected)} onClose={() => setSelected(null)}>
      {selected && <><Descriptions column={1} bordered size="small" items={Object.entries(selected.normalized).map(([key, value]) => ({ key, label: key, children: String(value ?? "—") }))} /><Typography.Title level={5}>原始记录（已脱敏）</Typography.Title><pre className="raw-record">{JSON.stringify(selected.raw, null, 2)}</pre></>}
    </Drawer>
  </Card>;
}

function recordColumns(dataset: ResultDataset) {
  const fields = dataset.type === "comments"
    ? [["author", "作者"], ["content", "评论"], ["likes", "点赞"], ["publishTime", "发布时间"]]
    : [["title", "标题"], ["author", "作者"], ["content", "正文"], ["likes", "点赞"], ["comments", "评论"]];
  return fields.map(([key, title]) => ({ title, key, ellipsis: true, render: (_: unknown, record: ResultRecord) => String(record.normalized[key] ?? "—") }));
}

function datasetLabel(dataset: ResultDataset): string {
  return { contents: "内容", comments: "评论", creators: "创作者", workbook: "Excel", unknown: "数据" }[dataset.type];
}

function resultStatusTag(status: TaskResult["status"]) {
  const meta = {
    available: ["可用", "success"], empty: ["空结果", "default"], partial: ["部分结果", "warning"],
    discovery_failed: ["发现失败", "error"], missing: ["文件缺失", "error"],
  }[status];
  return <Tag color={meta[1]}>{meta[0]}</Tag>;
}

function accountStatusTag(status: AccountStatus) {
  const meta: Record<AccountStatus, [string, string]> = {
    unknown: ["未知", "default"],
    logged_out: ["未登录", "default"],
    verifying: ["验证中", "processing"],
    waiting_login: ["等待登录", "warning"],
    logged_in: ["已登录", "success"],
    expired: ["已失效", "error"],
    error: ["异常", "error"],
  };
  return <Tag color={meta[status][1]}>{meta[status][0]}</Tag>;
}

function Page({ title, subtitle, actions, children }: { title: string; subtitle: string; actions?: React.ReactNode; children: React.ReactNode }) {
  return <div className="page"><div className="page-header"><div><Typography.Title level={2}>{title}</Typography.Title><Typography.Text type="secondary">{subtitle}</Typography.Text></div>{actions}</div>{children}</div>;
}

const crawlerOptions: { value: CrawlerType; label: string }[] = [
  { value: "search", label: "关键词搜索" },
  { value: "detail", label: "指定内容" },
  { value: "creator", label: "指定作者" },
];

function loginTypeLabel(value: CreateTaskRequest["loginType"]): string {
  return { qrcode: "扫码登录", cookie: "Cookie 登录", phone: "手机号登录" }[value];
}

function errorText(task: Task): { title: string; detail: string | null } {
  const known: Record<string, { title: string; detail: string }> = {
    AUTH_REQUIRED: { title: `需要登录${task.platformName}`, detail: "请在浏览器中完成登录后重试。" },
    AUTH_EXPIRED: { title: `${task.platformName}登录已失效`, detail: "请重新登录后重试。" },
    NETWORK_ERROR: { title: "网络连接异常", detail: "请检查网络或代理设置。" },
    PLATFORM_LIMIT: { title: "平台暂时限制访问", detail: "请稍后再试。" },
    BROWSER_ERROR: { title: "浏览器启动失败", detail: "请确认 Chrome、Edge 或 Playwright 浏览器可用。" },
    OUTPUT_ERROR: { title: "未发现采集结果", detail: "请检查目标是否公开且仍然存在。" },
    PROCESS_CRASH: { title: "采集进程异常退出", detail: "请查看任务日志了解详情。" },
  };
  return known[task.errorCode ?? ""] ?? { title: task.errorCode ?? "任务失败", detail: task.errorMessage };
}
