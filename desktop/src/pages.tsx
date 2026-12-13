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
import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { crawlerTypeLabel, ErrorBlock, formatTime, LoadingBlock, StatusTag, TaskTable } from "./components";
import type { AccountStatus, AgentRunResponse, AiCapability, AiCapabilitySnapshot, AiConnection, AiConnectionInput, AiModelConnectionResult, AiModelProfile, AiModelProfileInput, AiModelProvider, AiProviderPreset, AppSettings, CreateTaskRequest, CrawlerType, Diagnostics, EngineCatalogEntry, EngineCapability, EngineDefinition, EngineHealth, EngineInstallationStatus, EngineOperation, EvidenceStatus, PlatformDefinition, PlatformSession, ResultDataset, ResultRecord, SettingsUpdate, Task, TaskLog, TaskResult, TaskStatus } from "./task";
import { aiCapabilities, ApiError, engineIsBuiltIn, engineIsInstallable, engineIsOptional, engineIsUninstallable, engineLifecycleBusy, engineUpdateAvailable, isEvidenceMode, isEvidenceStatus } from "./task";
import { useTaskApi, type TaskApiClient } from "./taskApi";

const aiCapabilityLabels: Record<AiCapability, string> = {
  TEXT: "文本",
  TOOL_CALLING: "Agent 工具",
  STRUCTURED_OUTPUT: "结构化输出",
  VISION: "视觉",
  AUDIO_INPUT: "音频输入",
};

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
  const [engines, setEngines] = useState<EngineDefinition[]>([]);
  const [settings, setSettings] = useState<AppSettings | null>(null);
  const [platformError, setPlatformError] = useState<string | null>(null);
  const platformId = Form.useWatch("platform", form) ?? platforms[0]?.id;
  const platform = platforms.find((item) => item.id === platformId);
  const crawlerType = Form.useWatch("crawlerType", form) ?? platform?.crawlerTypes[0] ?? "search";
  const comments = Form.useWatch("comments", form) ?? false;
  const label = platform?.inputs[crawlerType] ?? "采集目标";
  useEffect(() => {
    let active = true;
    Promise.all([api.listPlatforms(), api.getSettings(), api.listEngines()]).then(
      ([items, nextSettings, nextEngines]) => { if (active) { setPlatforms(items); setSettings(nextSettings); setEngines(nextEngines); setPlatformError(null); } },
      (reason: Error) => active && setPlatformError(reason.message),
    );
    return () => { active = false; };
  }, [api]);
  const selectPlatform = (id: string) => {
    const next = platforms.find((item) => item.id === id);
    if (!next || !settings) return;
    const currentType = form.getFieldValue("crawlerType");
    const nextType = next.crawlerTypes.includes(currentType) ? currentType : next.crawlerTypes[0];
    form.setFieldsValue({
      platform: id,
      allowedEngineIds: undefined,
      crawlerType: nextType,
      loginType: next.loginMethods[0] ?? "qrcode",
      maxItems: clampMaxItems(
        next,
        nextType,
        form.getFieldValue("maxItems") ?? settings.advanced.defaultMaxItems,
      ),
      comments: settings.advanced.commentsDefault && next.capabilities.comments,
      subComments: next.defaults.subComments,
      headless: next.defaults.headless,
      browserMode: next.browserModes.includes(settings.browser.mode) ? settings.browser.mode : next.browserModes[0],
      saveOption: next.result.formats[0],
    });
  };
  const selectCrawlerType = (nextType: CrawlerType) => {
    form.setFieldValue("allowedEngineIds", undefined);
    const currentPlatform = platforms.find((item) => item.id === form.getFieldValue("platform"));
    if (!currentPlatform || !settings) return;
    form.setFieldValue(
      "maxItems",
      clampMaxItems(
        currentPlatform,
        nextType,
        form.getFieldValue("maxItems") ?? settings.advanced.defaultMaxItems,
      ),
    );
  };
  const submit = async (request: CreateTaskRequest) => {
    try {
      const task = await api.createTask({
        ...request,
        allowedEngineIds: request.allowedEngineIds?.length ? request.allowedEngineIds : undefined,
      });
      message.success("任务已创建，等待手动启动");
      navigate(`/tasks/${task.id}`);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "创建任务失败");
    }
  };
  if (platformError) return <ErrorBlock message={platformError} />;
  if (!platforms.length || !settings) return <LoadingBlock />;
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
            maxItems: settingsMaxItems(platforms[0], platforms[0].crawlerTypes[0], settings),
            comments: settings.advanced.commentsDefault && platforms[0].capabilities.comments,
            subComments: platforms[0].defaults.subComments,
            saveOption: platforms[0].result.formats[0],
            headless: platforms[0].defaults.headless,
            browserMode: settings.browser.mode,
          }}
          onFinish={submit}
        >
          <Row gutter={16}>
            <Col span={12}><Form.Item name="platform" label="平台" rules={[{ required: true }]}><Select onChange={selectPlatform} options={platforms.map((item) => ({ value: item.id, label: item.name }))} /></Form.Item></Col>
            <Col span={12}><Form.Item name="crawlerType" label="采集模式" rules={[{ required: true }]}><Select onSelect={selectCrawlerType} options={crawlerOptions.filter((item) => platform?.crawlerTypes.includes(item.value))} /></Form.Item></Col>
          </Row>
          <Form.Item name="allowedEngineIds" label="采集引擎" extra="留空时按采集要求自动选择可用引擎。">
            <Select
              mode="multiple"
              allowClear
              placeholder="自动选择"
              options={engines.filter((engine) => engine.enabled && engine.installationStatus === "installed"
                && engine.health !== "unhealthy" && engine.capabilities.some((capability) => capability.platform === platformId && capability.operation === crawlerType))
                .map((engine) => ({ value: engine.engineId, label: engine.displayName }))}
            />
          </Form.Item>
          <Form.Item name="input" label={label} rules={[{ required: true, whitespace: true, message: `请输入${label}` }]}>
            <Input.TextArea placeholder={`请输入${label}`} maxLength={8192} autoSize={{ minRows: 2, maxRows: 8 }} allowClear />
          </Form.Item>
          {platform?.id === "web" && <Alert className="status-alert" type="info" showIcon title="公开网页正文" description="每行一个公开网页 URL，无需登录。首轮仅采集页面直接返回的正文；不执行网页脚本，登录墙和空页面会报告失败。" />}
          {!!platform?.loginMethods.length && <Form.Item name="loginType" label="登录方式" extra="先在账号管理中登录一次；后续任务自动复用有效会话。"><Select options={platform.loginMethods.map((value) => ({ value, label: loginTypeLabel(value) }))} /></Form.Item>}
          <Form.Item name="browserMode" hidden><Input /></Form.Item>
          <Collapse ghost items={[{ key: "advanced", label: "高级选项", forceRender: true, children: (
            <Row gutter={16}>
              <Col span={12}><Form.Item name="maxItems" label="最大采集数量" rules={[{ required: true }]}><InputNumber min={crawlerType === "search" ? platform?.limits.minItems : 1} max={platform?.limits.maxItems} style={{ width: "100%" }} /></Form.Item></Col>
              <Col span={12}><Form.Item name="saveOption" label="保存格式"><Select options={platform?.result.formats.map((value) => ({ value, label: value.toUpperCase() }))} /></Form.Item></Col>
              {platform?.capabilities.comments && <Col span={8}><Form.Item name="comments" label="采集评论" valuePropName="checked"><Switch /></Form.Item></Col>}
              {platform?.capabilities.subComments && <Col span={8}><Form.Item name="subComments" label="采集二级评论" valuePropName="checked" rules={[{ validator: (_, value) => value && !comments ? Promise.reject(new Error("采集二级评论需要同时采集评论")) : Promise.resolve() }]}><Switch disabled={!comments} /></Form.Item></Col>}
              {!!platform?.loginMethods.length && <Col span={8}><Form.Item name="headless" label="无头模式" valuePropName="checked"><Switch /></Form.Item></Col>}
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
  const changing = tasks.some((task) => ["queued", "starting", "waiting_login", "running", "stopping"].includes(task.status));
  useEffect(() => {
    if (!changing) return;
    const timer = window.setInterval(() => void api.listTasks().then(setTasks, () => undefined), 1_000);
    return () => window.clearInterval(timer);
  }, [api, changing]);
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
    let resultTimer: number | undefined;
    let resultGeneration = 0;
    const refreshResult = (retries = 0, generation = ++resultGeneration) => {
      void api.getTaskResult(id).then(
        (result) => active && generation === resultGeneration && setTaskResult(result),
        () => {
          if (active && generation === resultGeneration && retries > 0) {
            resultTimer = window.setTimeout(() => refreshResult(retries - 1, generation), 250);
          }
        },
      );
    };
    Promise.all([api.getTask(id), api.getLogs(id)]).then(
      ([nextTask, nextLogs]) => {
        if (active) {
          setTask(nextTask);
          setLogs(nextLogs);
          setLoading(false);
          refreshResult(["completed", "failed", "cancelled"].includes(nextTask.status) ? 60 : 0);
        }
      },
      (reason: Error) => { if (active) { setError(reason.message); setLoading(false); } },
    );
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
            if (resultTimer !== undefined) window.clearTimeout(resultTimer);
            refreshResult(60);
          }
        }
      });
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "订阅任务失败");
      setLoading(false);
    }
    return () => {
      active = false;
      if (resultTimer !== undefined) window.clearTimeout(resultTimer);
      unsubscribe();
    };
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
      {task.errorCode === "ACCOUNT_LOGIN_REQUIRED" && <Button className="status-alert" onClick={() => navigate("/accounts")}>前往账号管理</Button>}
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
      {selected && <ResultViewer key={selected.id} result={selected} />}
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
    <Alert className="status-alert" type="info" showIcon title="登录一次，后续采集复用会话" description="登录完成后会话保存在本应用的独立浏览器目录，退出应用后仍保留。重启后“未知”表示尚未验证；平台使会话失效时才需要重新登录。" />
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

const engineInstallationMeta: Record<EngineInstallationStatus, { label: string; color: string }> = {
  not_installed: { label: "未安装", color: "default" },
  installing: { label: "安装中", color: "processing" },
  installed: { label: "已安装", color: "success" },
  updating: { label: "更新中", color: "processing" },
  uninstalling: { label: "卸载中", color: "warning" },
  failed: { label: "安装失败", color: "error" },
};

const engineHealthMeta: Record<EngineHealth, { label: string; color: string }> = {
  healthy: { label: "健康", color: "success" },
  unhealthy: { label: "异常", color: "error" },
  unknown: { label: "未知", color: "default" },
};

const engineErrorLabels: Record<string, string> = {
  ENGINE_UNKNOWN: "未知引擎",
  ENGINE_PLATFORM_UNSUPPORTED: "当前平台不受支持",
  ENGINE_NOT_INSTALLED: "引擎未安装",
  ENGINE_NOT_OPTIONAL: "该引擎不支持此操作",
  ENGINE_LIFECYCLE_BUSY: "引擎正在执行其他操作，请稍后重试",
  ENGINE_TASKS_ACTIVE: "该引擎当前有进行中的任务，无法执行此操作",
  ENGINE_DOWNLOAD_FAILED: "下载失败",
  ENGINE_DOWNLOAD_SIZE_MISMATCH: "下载内容不完整",
  ENGINE_DOWNLOAD_TOO_LARGE: "下载内容超出限制",
  ENGINE_DOWNLOAD_UNTRUSTED: "下载来源不受信任",
  ENGINE_INTEGRITY_FAILED: "完整性校验失败",
  ENGINE_HEALTH_FAILED: "健康检查失败",
  ENGINE_HEALTH_TIMEOUT: "健康检查超时",
  ENGINE_ROOT_UNTRUSTED: "引擎安装目录不可用",
  ENGINE_DISTRIBUTION_LEGACY_REINSTALL_REQUIRED: "检测到旧版本安装，需要重新安装",
  ENGINE_INSTALL_FAILED: "安装失败",
  ENGINE_INSTALL_CORRUPT: "安装内容损坏",
  ENGINE_INSTALL_INTERRUPTED: "安装被中断",
  ENGINE_INSTALLATION_INVALID: "安装记录无效",
  ENGINE_UPDATE_INTERRUPTED: "更新被中断",
  ENGINE_UNINSTALL_FAILED: "卸载失败",
  ENGINE_UNINSTALL_INTERRUPTED: "卸载被中断",
  ENGINE_RUNTIME_ARCHIVE_INVALID: "运行时归档无效",
  ENGINE_MANIFEST_INVALID: "安装清单无效",
  ENGINE_VERSION_UNKNOWN: "版本不可用",
  ENGINE_LIFECYCLE_UNAVAILABLE: "引擎管理暂时不可用",
};

export function engineErrorMessage(reason: unknown): string {
  const code = reason instanceof ApiError ? reason.code : null;
  if (code?.startsWith("ENGINE_")) return engineErrorLabels[code] ?? `操作失败（${code}）`;
  if (reason instanceof Error && reason.message) return reason.message;
  return "操作失败";
}

const enginePlatformLabels: Record<string, string> = {
  xhs: "小红书", bili: "哔哩哔哩", dy: "抖音", ks: "快手", wb: "微博", tieba: "百度贴吧", zhihu: "知乎",
};

const engineOperationLabels: Record<EngineOperation, string> = {
  search: "搜索", detail: "详情", creator: "创作者", account: "账号",
};

const engineOsLabels: Record<string, string> = { windows: "Windows", darwin: "macOS", linux: "Linux" };
const engineArchLabels: Record<string, string> = { x86_64: "x64", aarch64: "ARM64", arm64: "ARM64" };

/** Only product-verified capability rows are shown, never upstream theory. */
function engineCapabilityLines(engine: EngineDefinition): React.ReactNode {
  const groups = new Map<string, EngineCapability[]>();
  for (const capability of engine.capabilities) {
    groups.set(capability.platform, [...(groups.get(capability.platform) ?? []), capability]);
  }
  if (!groups.size) return <Typography.Text type="secondary">无已登记能力</Typography.Text>;
  return (
    <Space direction="vertical" size={0}>
      {[...groups.entries()].map(([platform, capabilities]) => {
        const operations = capabilities.map((item) => engineOperationLabels[item.operation] ?? item.operation);
        const accountRequired = capabilities.some((item) => item.requiresAccount);
        return (
          <Typography.Text key={platform}>
            {enginePlatformLabels[platform] ?? platform}：{operations.join("、")}{accountRequired ? "（需要账号登录）" : ""}
          </Typography.Text>
        );
      })}
    </Space>
  );
}

function enginePlatformsText(engine: EngineDefinition): string {
  const os = engine.supportedOs.map((item) => engineOsLabels[item] ?? item).join("、");
  const arch = engine.supportedArchitecture.map((item) => engineArchLabels[item] ?? item).join("、");
  return [os, arch].filter(Boolean).join(" · ") || "—";
}

type EngineLifecycleAction = "install" | "update" | "uninstall" | "enable" | "disable";

function runEngineAction(api: TaskApiClient, action: EngineLifecycleAction, engineId: string): Promise<EngineDefinition> {
  return {
    install: api.installEngine,
    update: api.updateEngine,
    uninstall: api.uninstallEngine,
    enable: api.enableEngine,
    disable: api.disableEngine,
  }[action].call(api, engineId);
}

const engineActionSuccessLabels: Record<EngineLifecycleAction, string> = {
  install: "引擎已安装；可选引擎首次安装后默认禁用",
  update: "引擎已更新",
  uninstall: "引擎已卸载；历史任务和结果已保留",
  enable: "引擎已启用",
  disable: "引擎已禁用",
};

function EngineCard({
  engine,
  catalog,
  busy,
  onAction,
  onToggleEnabled,
  onConfirmUninstall,
}: {
  engine: EngineDefinition;
  catalog: EngineCatalogEntry | undefined;
  busy: boolean;
  onAction: (engine: EngineDefinition, action: EngineLifecycleAction) => void;
  onToggleEnabled: (engine: EngineDefinition, enabled: boolean) => void;
  onConfirmUninstall: (engine: EngineDefinition) => void;
}) {
  const transient = engineLifecycleBusy(engine.installationStatus);
  const actionsDisabled = busy || transient;
  const installation = engineInstallationMeta[engine.installationStatus];
  const health = engineHealthMeta[engine.health];
  const updateAvailable = engineUpdateAvailable(engine, catalog);
  return (
    <Card
      className="engine-card"
      title={
        <Space wrap>
          <Typography.Text strong>{engine.displayName}</Typography.Text>
          <Typography.Text code>{engine.engineId}</Typography.Text>
          {engineIsBuiltIn(engine) && <Tag color="blue">内置引擎</Tag>}
          {engineIsOptional(engine) && <Tag>可选引擎</Tag>}
        </Space>
      }
      extra={
        <Space wrap>
          <Typography.Text type="secondary">安装状态</Typography.Text>
          <Tag color={installation.color}>{installation.label}</Tag>
          <Typography.Text type="secondary">健康</Typography.Text>
          <Tag color={health.color}>{health.label}</Tag>
        </Space>
      }
    >
      <Descriptions bordered size="small" column={2} items={[
        { key: "version", label: "当前版本", children: engine.installedVersion ?? "—" },
        { key: "available", label: "可用版本", children: catalog?.currentVersion ?? "—" },
        { key: "platforms", label: "支持平台", children: enginePlatformsText(engine) },
        { key: "source", label: "来源（只读）", children: <Typography.Text>{engine.trustedSource}</Typography.Text> },
        { key: "license", label: "许可证", children: engine.licenseSpdx ?? "—" },
        {
          key: "enabled",
          label: "允许使用",
          children: engineIsOptional(engine)
            ? (
              <Switch
                checked={engine.enabled}
                disabled={engine.installationStatus !== "installed" || actionsDisabled}
                loading={busy}
                aria-label={`允许使用 ${engine.displayName}`}
                onChange={(checked) => onToggleEnabled(engine, checked)}
              />
            )
            : <Tag color={engine.enabled ? "success" : "default"}>{engine.enabled ? "已启用" : "已禁用"}</Tag>,
        },
        { key: "capabilities", label: "能力", children: engineCapabilityLines(engine), span: 2 },
        { key: "description", label: "说明", children: engine.description, span: 2 },
      ]} />
      {engine.lastErrorCode && (
        <Alert
          className="status-alert"
          type={engine.installationStatus === "installed" ? "warning" : "error"}
          showIcon
          title={engineErrorLabels[engine.lastErrorCode] ?? `操作失败（${engine.lastErrorCode}）`}
          description={engine.installationStatus === "installed" ? "之前安装的版本已保留。" : undefined}
        />
      )}
      <Space wrap className="engine-actions">
        {engineIsInstallable(engine) && (
          <Button
            type="primary"
            loading={busy}
            disabled={actionsDisabled}
            onClick={() => onAction(engine, "install")}
          >
            {engine.installationStatus === "failed" ? "重新安装" : "安装"}
          </Button>
        )}
        {updateAvailable && (
          <Button loading={busy} disabled={actionsDisabled} onClick={() => onAction(engine, "update")}>更新</Button>
        )}
        {engineIsUninstallable(engine) && (
          <Button danger loading={busy} disabled={actionsDisabled} onClick={() => onConfirmUninstall(engine)}>卸载</Button>
        )}
      </Space>
    </Card>
  );
}

export function EnginesPane({ active = true, pollIntervalMs = 2_500 }: { active?: boolean; pollIntervalMs?: number }) {
  const api = useTaskApi();
  const { message, modal } = AntApp.useApp();
  const [state, setState] = useState<{ loading: boolean; engines: EngineDefinition[]; catalog: EngineCatalogEntry[]; error: string | null }>({
    loading: true, engines: [], catalog: [], error: null,
  });
  const [pendingIds, setPendingIds] = useState<Set<string>>(new Set());
  const pending = useRef(new Set<string>());
  const mounted = useRef(false);
  const refreshGeneration = useRef(0);

  const refresh = useCallback(() => {
    const generation = ++refreshGeneration.current;
    Promise.all([api.listEngines(), api.getEngineCatalog()]).then(
      ([engines, catalog]) => {
        if (mounted.current && generation === refreshGeneration.current) {
          setState({ loading: false, engines, catalog, error: null });
        }
      },
      (reason: Error) => {
        if (mounted.current && generation === refreshGeneration.current) {
          setState((previous) => ({ ...previous, loading: false, error: reason.message }));
        }
      },
    );
  }, [api]);

  useEffect(() => {
    mounted.current = true;
    refresh();
    return () => {
      mounted.current = false;
      ++refreshGeneration.current;
    };
  }, [refresh]);

  // Light local polling reuses the existing refresh path; lifecycle mutations
  // (including ones from another session or a reload) converge on the
  // authoritative server projection instead of React memory.
  useEffect(() => {
    if (!active) return undefined;
    const timer = window.setInterval(refresh, pollIntervalMs);
    return () => window.clearInterval(timer);
  }, [active, pollIntervalMs, refresh]);

  const run = useCallback(async (engineId: string, action: EngineLifecycleAction) => {
    if (!mounted.current || pending.current.has(engineId)) return;
    pending.current.add(engineId);
    setPendingIds(new Set(pending.current));
    try {
      await runEngineAction(api, action, engineId);
      if (mounted.current) message.success(engineActionSuccessLabels[action]);
    } catch (reason) {
      if (mounted.current) message.error(engineErrorMessage(reason));
    } finally {
      pending.current.delete(engineId);
      if (mounted.current) {
        setPendingIds(new Set(pending.current));
        refresh();
      }
    }
  }, [api, message, refresh]);

  const confirmUninstall = useCallback((engine: EngineDefinition) => {
    if (!mounted.current || pending.current.has(engine.engineId)) return;
    modal.confirm({
      title: `卸载 ${engine.displayName}？`,
      content: "卸载后历史任务和结果不会删除，但该引擎将无法用于新的 Research。",
      okText: "卸载",
      okButtonProps: { danger: true },
      cancelText: "取消",
      onOk: () => run(engine.engineId, "uninstall"),
    });
  }, [modal, run]);

  if (state.loading) return <LoadingBlock />;
  if (state.error || !state.engines.length) return <ErrorBlock message={state.error ?? "引擎状态不可用"} />;
  return (
    <div className="settings-pane">
      <Alert
        className="status-alert"
        type="info"
        showIcon
        title="已安装、已启用与健康相互独立"
        description="已安装表示组件存在于本机；已启用表示允许系统在 Research 中使用；健康表示当前运行环境可用。可选引擎首次安装后默认禁用，需要手动启用。"
      />
      <Space direction="vertical" size="middle" className="engine-list">
        {state.engines.map((engine) => (
          <EngineCard
            key={engine.engineId}
            engine={engine}
            catalog={state.catalog.find((entry) => entry.engineId === engine.engineId)}
            busy={pendingIds.has(engine.engineId)}
            onAction={(target, action) => void run(target.engineId, action)}
            onToggleEnabled={(target, enabled) => void run(target.engineId, enabled ? "enable" : "disable")}
            onConfirmUninstall={(target) => confirmUninstall(target)}
          />
        ))}
      </Space>
    </div>
  );
}

export function SettingsPage({ onSaved = () => undefined }: { onSaved?: (settings: AppSettings) => void }) {
  const api = useTaskApi();
  const { message, modal } = AntApp.useApp();
  const [search, setSearch] = useSearchParams();
  const [form] = Form.useForm<SettingsUpdate>();
  const [settings, setSettings] = useState<AppSettings | null>(null);
  const [diagnostics, setDiagnostics] = useState<Diagnostics | null>(null);
  const [report, setReport] = useState<{ fileName: string; content: string } | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState(() => settingsTab(search.get("tab")));
  const proxyMode = Form.useWatch(["proxy", "mode"], form);

  const refreshDiagnostics = async () => {
    try {
      setDiagnostics(await api.getDiagnostics());
    } catch (reason) {
      message.error(reason instanceof Error ? reason.message : "环境检查失败");
    }
  };

  useEffect(() => {
    let active = true;
    Promise.all([api.getSettings(), api.getDiagnostics()]).then(
      ([nextSettings, nextDiagnostics]) => {
        if (!active) return;
        setSettings(nextSettings);
        setDiagnostics(nextDiagnostics);
        form.setFieldsValue(settingsUpdate(nextSettings));
        setLoading(false);
      },
      (reason: Error) => { if (active) { setError(reason.message); setLoading(false); } },
    );
    return () => { active = false; };
  }, [api, form]);

  useEffect(() => {
    setActiveTab(settingsTab(search.get("tab")));
  }, [search]);

  const selectTab = (nextTab: string) => {
    setActiveTab(nextTab);
    const nextSearch = new URLSearchParams(search);
    nextSearch.set("tab", nextTab);
    setSearch(nextSearch, { replace: true });
  };

  const save = async (values: SettingsUpdate) => {
    setSaving(true);
    try {
      const updated = await api.updateSettings(values);
      setSettings(updated);
      form.setFieldsValue(settingsUpdate(updated));
      onSaved(updated);
      message.success("设置已保存；数据目录只用于后续新任务，不迁移历史数据");
      await refreshDiagnostics();
    } catch (reason) {
      message.error(reason instanceof Error ? reason.message : "保存设置失败");
    } finally {
      setSaving(false);
    }
  };

  const createReport = async () => {
    try {
      setReport(await api.createDiagnosticsReport());
    } catch (reason) {
      message.error(reason instanceof Error ? reason.message : "生成诊断报告失败");
    }
  };

  const clearData = () => modal.confirm({
    title: "清除所有采集数据？",
    content: "将删除任务历史、任务日志、导出文件和采集结果；设置与登录会话会保留。此操作不可恢复。",
    okText: "确认清除",
    okButtonProps: { danger: true },
    cancelText: "取消",
    onOk: async () => {
      try {
        const cleared = await api.clearData();
        message.success(`已清除 ${cleared.tasks} 个任务及其数据`);
      } catch (reason) {
        message.error(reason instanceof Error ? reason.message : "清除数据失败");
        throw reason;
      }
    },
  });

  if (loading) return <LoadingBlock />;
  if (error || !settings || !diagnostics) return <ErrorBlock message={error ?? "设置不可用"} />;
  return <Page title="设置与诊断" subtitle="本地配置、运行环境检查与脱敏报告" actions={["ai", "engines"].includes(activeTab) ? undefined : <Button type="primary" loading={saving} onClick={() => form.submit()}>保存设置</Button>}>
    <Form<SettingsUpdate> form={form} layout="vertical" onFinish={save} component={false}>
      <Card>
        <Tabs activeKey={activeTab} onChange={selectTab} tabPlacement="start" items={[
          { key: "general", label: "通用", forceRender: true, children: <div className="settings-pane">
            <Form.Item name={["general", "language"]} label="语言"><Select disabled options={[{ value: "zh-CN", label: "简体中文" }]} /></Form.Item>
            <Form.Item name={["general", "theme"]} label="主题"><Select options={[{ value: "light", label: "浅色" }, { value: "dark", label: "深色" }, { value: "system", label: "跟随系统" }]} /></Form.Item>
            <Form.Item name={["general", "startBehavior"]} label="启动后打开"><Select options={[{ value: "dashboard", label: "工作台" }, { value: "new", label: "新建任务" }, { value: "tasks", label: "任务列表" }]} /></Form.Item>
          </div> },
          { key: "browser", label: "浏览器", forceRender: true, children: <div className="settings-pane">
            <Form.Item name={["browser", "mode"]} label="浏览器模式"><Select options={[{ value: "managed", label: "应用托管窗口" }, { value: "existing", label: "连接已有浏览器" }]} /></Form.Item>
            <Descriptions bordered size="small" column={1} items={[
              { key: "current", label: "当前检测", children: settings.browser.currentBrowser ?? "未检测到" },
              ...settings.browser.detectedBrowsers.map((browser) => ({ key: browser.id, label: browser.name, children: <Tag color={browser.installed ? "success" : "error"}>{browser.installed ? "已安装" : "未找到"}</Tag> })),
              ...settings.browser.managedProfiles.map((profile) => ({ key: profile.platform, label: `${profile.platformName} 托管会话`, children: <Space><Typography.Text code>{profile.profileId}</Typography.Text><Tag color={profile.exists ? "success" : "default"}>{profile.exists ? "已创建" : "未创建"}</Tag></Space> })),
            ]} />
          </div> },
          { key: "data", label: "数据", forceRender: true, children: <div className="settings-pane">
            <Alert className="status-alert" type="info" showIcon title="不会迁移历史数据" description="修改后仅影响后续新任务及其导出；已有任务和结果保留在原目录。" />
            <Form.Item name={["data", "dataDirectory"]} label="任务、日志与导出目录" rules={[{ required: true, whitespace: true }]}><Input /></Form.Item>
            <Form.Item name={["data", "resultsDirectory"]} label="采集结果目录" rules={[{ required: true, whitespace: true }]}><Input /></Form.Item>
            <Descriptions bordered size="small" column={1} items={[
              { key: "exports", label: "导出目录", children: <Typography.Text code copyable>{settings.data.exportDirectory}</Typography.Text> },
            ]} />
            <Button danger onClick={clearData}>清除任务与采集数据</Button>
          </div> },
          { key: "proxy", label: "代理", forceRender: true, children: <div className="settings-pane">
            <Alert className="status-alert" type="warning" showIcon title="不保存代理凭据" description="手动代理只接受不含用户名和密码的 HTTP(S) 地址。" />
            <Form.Item name={["proxy", "mode"]} label="代理模式"><Select options={[{ value: "none", label: "不使用代理" }, { value: "system", label: "系统代理" }, { value: "manual", label: "手动代理" }]} /></Form.Item>
            {proxyMode === "manual" && <Form.Item name={["proxy", "url"]} label="代理地址" preserve={false} rules={[{ required: true, message: "请输入代理地址" }]}><Input placeholder="http://127.0.0.1:7890" /></Form.Item>}
          </div> },
          { key: "advanced", label: "高级", forceRender: true, children: <div className="settings-pane">
            <Form.Item name={["advanced", "defaultMaxItems"]} label="默认最大采集数量"><InputNumber min={1} max={10_000} style={{ width: "100%" }} /></Form.Item>
            <Form.Item name={["advanced", "commentsDefault"]} label="默认采集评论" valuePropName="checked"><Switch /></Form.Item>
            <Form.Item name={["advanced", "debugLogLevel"]} label="日志级别"><Select options={["error", "warning", "info", "debug"].map((value) => ({ value, label: value.toUpperCase() }))} /></Form.Item>
            <Descriptions bordered size="small" column={1} items={[{ key: "port", label: "后端端口（只读）", children: <Typography.Text code>{settings.advanced.backendPort}</Typography.Text> }]} />
          </div> },
          { key: "ai", label: "AI / 模型设置", children: <AiModelSettings /> },
          { key: "engines", label: "引擎", children: <EnginesPane active={activeTab === "engines"} /> },
          { key: "doctor", label: "环境检查", children: <div className="settings-pane">
            <Space className="status-alert"><Button onClick={() => void refreshDiagnostics()}>重新检查</Button><Button type="primary" onClick={() => void createReport()}>生成脱敏报告</Button></Space>
            <Descriptions bordered size="small" column={1} items={diagnostics.checks.map((check) => ({
              key: check.id,
              label: check.label,
              children: <Space orientation="vertical" size={0}><Space>{diagnosticStatusTag(check.status)}<Typography.Text code>{check.code}</Typography.Text></Space><Typography.Text type="secondary">{check.message}</Typography.Text></Space>,
            }))} />
            {report && <Card className="section-card" size="small" title={report.fileName}><pre className="diagnostics-report">{report.content}</pre><Typography.Paragraph copyable={{ text: report.content }}>复制报告内容</Typography.Paragraph></Card>}
          </div> },
        ]} />
      </Card>
    </Form>
  </Page>;
}

function settingsTab(value: string | null): string {
  return ["general", "browser", "data", "proxy", "advanced", "ai", "engines", "doctor"].includes(value ?? "") ? value! : "general";
}

type ModelTestState = {
  status: "testing" | "success" | "failure";
  result?: AiModelConnectionResult;
  error?: string;
};

type ConnectionForm = AiConnectionInput;

export function AiModelSettings() {
  const api = useTaskApi();
  const { message, modal } = AntApp.useApp();
  const [form] = Form.useForm<ConnectionForm>();
  const [providers, setProviders] = useState<AiProviderPreset[]>([]);
  const [connections, setConnections] = useState<AiConnection[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [credentialDrawerOpen, setCredentialDrawerOpen] = useState(false);
  const [customConnection, setCustomConnection] = useState<string | null>(null);
  const [editing, setEditing] = useState<AiConnection | null>(null);
  const [saving, setSaving] = useState(false);
  const [credential, setCredential] = useState("");
  const [credentialSaving, setCredentialSaving] = useState(false);
  const [actionId, setActionId] = useState<string | null>(null);
  const [testStates, setTestStates] = useState<Record<string, ModelTestState>>({});
  const testingProfileIds = useRef(new Set<string>());
  const enabled = Form.useWatch("enabled", form) ?? true;

  const refreshConnections = useCallback(async () => {
    const [nextProviders, nextConnections] = await Promise.all([api.listAiProviders(), api.listAiConnections()]);
    setProviders(nextProviders);
    setConnections(nextConnections);
    setLoadError(null);
  }, [api]);

  useEffect(() => {
    let active = true;
    Promise.all([api.listAiProviders(), api.listAiConnections()]).then(
      ([nextProviders, nextConnections]) => {
        if (!active) return;
        setProviders(nextProviders);
        setConnections(nextConnections);
        setLoadError(null);
        setLoading(false);
      },
      (reason: unknown) => {
        if (!active) return;
        setLoadError(safeAiError(reason));
        setLoading(false);
      },
    );
    return () => { active = false; };
  }, [api]);

  useEffect(() => {
    if (providers.length && !form.getFieldValue("providerPresetId")) {
      form.setFieldsValue({
        providerPresetId: providers[0].providerPresetId,
        credential: "",
        enabled: true,
        isDefault: true,
      });
    }
  }, [form, providers]);

  const closeCredentialDrawer = () => {
    setCredentialDrawerOpen(false);
    setEditing(null);
    setCredential("");
  };

  const openCredentialDrawer = (connection: AiConnection) => {
    setEditing(connection);
    setCredential("");
    setCredentialDrawerOpen(true);
  };

  const createConnection = async (values: ConnectionForm) => {
    if (!values.credential.trim()) {
      message.error("请输入 API Key");
      return;
    }
    setSaving(true);
    try {
      const created = await api.createAiConnection({
        providerPresetId: values.providerPresetId,
        credential: values.credential,
        enabled: values.enabled ?? true,
        isDefault: values.enabled === false ? false : values.isDefault ?? true,
      });
      form.setFieldsValue({
        providerPresetId: values.providerPresetId,
        credential: "",
        enabled: true,
        isDefault: true,
      });
      message.success("API 连接已创建");
      void testConnection(created);
      await refreshConnections();
    } catch (reason) {
      message.error(safeAiError(reason));
    } finally {
      setSaving(false);
    }
  };

  const saveCredential = async () => {
    if (!editing) return;
    const nextCredential = credential;
    if (!nextCredential.trim()) {
      message.error("请输入 API Key");
      return;
    }
    setCredentialSaving(true);
    setCredential("");
    try {
      await api.setAiConnectionCredential(editing.connectionId, nextCredential);
      message.success("API Key 已安全保存");
      closeCredentialDrawer();
      await refreshConnections();
    } catch (reason) {
      message.error(safeAiError(reason));
    } finally {
      setCredentialSaving(false);
    }
  };

  const deleteCredential = (connection: AiConnection) => modal.confirm({
    title: "删除已保存的 API Key？",
    content: "删除后该连接无法运行，直到重新设置 API Key。",
    okText: "删除密钥",
    cancelText: "取消",
    okButtonProps: { danger: true },
    onOk: async () => {
      setActionId(`${connection.connectionId}:credential`);
      try {
        await api.deleteAiConnectionCredential(connection.connectionId);
        message.success("API Key 已删除");
        await refreshConnections();
      } catch (reason) {
        message.error(safeAiError(reason));
        throw reason;
      } finally {
        setActionId(null);
      }
    },
  });

  const deleteConnection = (connection: AiConnection) => modal.confirm({
    title: `删除连接“${connection.displayName}”？`,
    content: "将同时删除该连接及其已保存的 API Key，此操作不可恢复。",
    okText: "删除连接",
    cancelText: "取消",
    okButtonProps: { danger: true },
    onOk: async () => {
      setActionId(`${connection.connectionId}:delete`);
      try {
        await api.deleteAiConnection(connection.connectionId);
        message.success("连接已删除");
        await refreshConnections();
      } catch (reason) {
        message.error(safeAiError(reason));
        throw reason;
      } finally {
        setActionId(null);
      }
    },
  });

  const setDefault = async (connection: AiConnection) => {
    setActionId(`${connection.connectionId}:default`);
    try {
      await api.updateAiConnection(connection.connectionId, { isDefault: true });
      message.success("已设为默认连接");
      await refreshConnections();
    } catch (reason) {
      message.error(safeAiError(reason));
    } finally {
      setActionId(null);
    }
  };

  const toggleEnabled = async (connection: AiConnection, nextEnabled: boolean) => {
    setActionId(`${connection.connectionId}:enabled`);
    try {
      await api.updateAiConnection(connection.connectionId, { enabled: nextEnabled });
      await refreshConnections();
    } catch (reason) {
      setLoadError(safeAiError(reason));
      message.error(safeAiError(reason));
    } finally {
      setActionId(null);
    }
  };

  const testConnection = async (connection: AiConnection) => {
    if (testingProfileIds.current.has(connection.connectionId) || testStates[connection.connectionId]?.status === "testing") return;
    testingProfileIds.current.add(connection.connectionId);
    setTestStates((items) => ({ ...items, [connection.connectionId]: { status: "testing" } }));
    try {
      const result = await api.testAiConnection(connection.connectionId);
      setTestStates((items) => ({
        ...items,
        [connection.connectionId]: result.success
          ? { status: "success", result }
          : { status: "failure", result, error: safeAiErrorCode(result.errorCode) },
      }));
    } catch (reason) {
      setTestStates((items) => ({ ...items, [connection.connectionId]: { status: "failure", error: safeAiError(reason) } }));
    } finally {
      testingProfileIds.current.delete(connection.connectionId);
      void refreshConnections().catch((reason) => setLoadError(safeAiError(reason)));
    }
  };

  if (loading) return <LoadingBlock />;
  return <div className="settings-pane ai-model-settings">
    <Space className="status-alert" wrap>
      <Typography.Text type="secondary">选择预设 API 服务，或填写自建服务的地址和模型。API Key 保存到当前 Windows 用户的安全凭据存储。</Typography.Text>
      <Button onClick={() => setCustomConnection("")}>添加自定义服务</Button>
      <Button onClick={() => void refreshConnections().catch((reason) => setLoadError(safeAiError(reason)))}>刷新</Button>
    </Space>
    {loadError && <Alert className="status-alert" type="error" showIcon title="AI 连接加载失败" description={loadError} />}
    <Card size="small" className="section-card" title="新建 API 连接">
      <Form<ConnectionForm> form={form} layout="vertical" onFinish={createConnection}>
        <Row gutter={16}>
          <Col xs={24} md={10}><Form.Item name="providerPresetId" label="API 服务" rules={[{ required: true, message: "请选择 API 服务" }]}><Select options={providers.map((item) => ({ value: item.providerPresetId, label: item.displayName }))} /></Form.Item></Col>
          <Col xs={24} md={10}><Form.Item name="credential" label="API Key" rules={[{ required: true, whitespace: true, message: "请输入 API Key" }]}><Input.Password autoComplete="new-password" maxLength={16_384} /></Form.Item></Col>
          <Col xs={12} md={2}><Form.Item name="enabled" label="启用" valuePropName="checked"><Switch onChange={(checked) => { if (!checked) form.setFieldValue("isDefault", false); }} /></Form.Item></Col>
          <Col xs={12} md={2}><Form.Item name="isDefault" label="默认" valuePropName="checked"><Switch disabled={!enabled} /></Form.Item></Col>
        </Row>
        <Button type="primary" htmlType="submit" loading={saving}>连接</Button>
      </Form>
    </Card>
    {!connections.length ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无 API 连接" /> : <Row gutter={[16, 16]}>
      {connections.map((connection) => {
        const test = testStates[connection.connectionId];
        const testing = test?.status === "testing";
        return <Col xs={24} xl={12} key={connection.connectionId}><Card size="small" title={connection.displayName} extra={<Space>{connection.isDefault && <Tag color="blue">默认</Tag>}<Tag color={connection.enabled ? "success" : "default"}>{connection.enabled ? "已启用" : "已停用"}</Tag></Space>}>
          <Descriptions size="small" column={1} items={[
            { key: "service", label: "API 服务", children: connection.legacy ? "Legacy / Compatibility" : connection.displayName },
            { key: "credential", label: "API Key", children: <Tag color={connection.credentialPresent ? "success" : "warning"}>{connection.credentialPresent ? "已配置" : "未配置"}</Tag> },
            { key: "status", label: "连接状态", children: connectionStatusLabel(connection.connectionStatus) },
            ...aiCapabilities.map((capability) => ({
              key: `capability:${capability}`,
              label: aiCapabilityLabels[capability],
              children: capabilityStatusLabel(capabilitySnapshot(connection, capability)),
            })),
            { key: "catalog", label: "目录版本", children: connection.catalogVersion ?? "兼容连接" },
          ]} />
          <Space wrap className="ai-model-actions">
            {connection.providerPresetId === "legacy-custom" && <Button onClick={() => setCustomConnection(connection.connectionId)}>配置地址和模型</Button>}
            <Button onClick={() => openCredentialDrawer(connection)}>更新 API Key</Button>
            {!connection.isDefault && <Button disabled={!connection.enabled || (!connection.credentialPresent && connection.providerPresetId !== "legacy-custom")} loading={actionId === `${connection.connectionId}:default`} onClick={() => void setDefault(connection)}>设为默认</Button>}
            <Button loading={testing} disabled={!connection.enabled || (!connection.credentialPresent && connection.providerPresetId !== "legacy-custom")} onClick={() => void testConnection(connection)}>测试连接</Button>
            <Button loading={actionId === `${connection.connectionId}:enabled`} onClick={() => void toggleEnabled(connection, !connection.enabled)}>{connection.enabled ? "停用" : "启用"}</Button>
            {connection.credentialPresent && <Button danger loading={actionId === `${connection.connectionId}:credential`} onClick={() => deleteCredential(connection)}>删除密钥</Button>}
            <Button danger loading={actionId === `${connection.connectionId}:delete`} onClick={() => deleteConnection(connection)}>删除</Button>
          </Space>
          <ModelTestResult state={test} />
        </Card></Col>;
      })}
    </Row>}
    <Drawer title={editing ? `更新 API Key：${editing.displayName}` : "更新 API Key"} open={credentialDrawerOpen} onClose={closeCredentialDrawer} footer={null} destroyOnHidden>
      <Typography.Paragraph type="secondary">不会显示或读取已保存的 API Key。输入的新 Key 仅保留在当前表单内存中，保存后立即清空。</Typography.Paragraph>
      <Input.Password aria-label="API Key" value={credential} onChange={(event) => setCredential(event.target.value)} autoComplete="new-password" maxLength={16_384} placeholder={editing?.credentialPresent ? "输入新 API Key 以替换" : "输入 API Key"} />
      <Space className="ai-credential-actions">
        <Button type="primary" loading={credentialSaving} onClick={() => void saveCredential()}>保存密钥</Button>
        <Button onClick={closeCredentialDrawer}>取消</Button>
      </Space>
    </Drawer>
    {customConnection !== null && <CustomModelDrawer profileId={customConnection || undefined} onClose={() => setCustomConnection(null)} onSaved={refreshConnections} />}
  </div>;
}

function CustomModelDrawer({ profileId, onClose, onSaved }: { profileId?: string; onClose: () => void; onSaved: () => Promise<void> }) {
  const api = useTaskApi();
  const { message } = AntApp.useApp();
  const [form] = Form.useForm<AiModelProfileInput & { credential?: string }>();
  const [profile, setProfile] = useState<AiModelProfile | null>(null);
  const [loading, setLoading] = useState(!!profileId);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const enabled = Form.useWatch("enabled", form) ?? true;

  useEffect(() => {
    if (!profileId) return;
    let active = true;
    api.getAiModel(profileId).then((value) => {
      if (!active) return;
      setProfile(value);
      form.setFieldsValue(value);
      setLoading(false);
    }).catch((reason) => {
      if (active) { setError(safeAiError(reason)); setLoading(false); }
    });
    return () => { active = false; };
  }, [api, form, profileId]);

  const save = async (values: AiModelProfileInput & { credential?: string }) => {
    setSaving(true);
    setError(null);
    try {
      const input: AiModelProfileInput = {
        name: values.name, provider: "custom", model: values.model,
        baseUrl: values.baseUrl, timeoutSeconds: values.timeoutSeconds, enabled: values.enabled,
      };
      let saved = profile
        ? await api.updateAiModel(profile.id, input)
        : await api.createAiModel({ ...input, isDefault: false });
      setProfile(saved);
      if (values.credential?.trim()) {
        await api.setAiModelCredential(saved.id, values.credential);
        saved = { ...saved, credentialPresent: true };
        setProfile(saved);
        form.setFieldValue("credential", "");
      }
      await api.updateAiConnection(saved.id, { isDefault: values.enabled === false ? false : !!values.isDefault });
      message.success("自定义模型连接已保存");
      onClose();
      await onSaved();
    } catch (reason) {
      setError(safeAiError(reason));
      await onSaved().catch(() => undefined);
    } finally {
      setSaving(false);
    }
  };

  return <Drawer title="自定义模型服务" open onClose={saving ? undefined : onClose} destroyOnHidden>
    <Typography.Paragraph type="secondary">使用兼容 OpenAI Chat Completions 的服务，填写完整请求地址，例如 http://127.0.0.1:8080/v1/chat/completions。本地服务可留空 API Key。</Typography.Paragraph>
    {error && <Alert type="error" showIcon title={error} />}
    {loading ? <LoadingBlock /> : <Form name="custom-model" form={form} layout="vertical" onFinish={save} initialValues={{ timeoutSeconds: 120, enabled: true, isDefault: true }}>
      <Form.Item name="name" label="连接名称" rules={[{ required: true, whitespace: true }]}><Input maxLength={120} /></Form.Item>
      <Form.Item name="baseUrl" label="完整请求地址" rules={[{ required: true, type: "url" }]} extra={profile?.credentialPresent ? "更换地址前，请先在连接卡片删除已保存的密钥。" : undefined}><Input disabled={profile?.credentialPresent} maxLength={2048} /></Form.Item>
      <Form.Item name="model" label="模型名称" rules={[{ required: true, whitespace: true }]}><Input maxLength={200} /></Form.Item>
      <Form.Item name="timeoutSeconds" label="请求超时（秒）" rules={[{ required: true }]}><InputNumber min={1} max={600} /></Form.Item>
      <Form.Item name="credential" label="API Key（可选）"><Input.Password autoComplete="new-password" maxLength={16384} /></Form.Item>
      <Space>
        <Form.Item name="enabled" label="启用连接" valuePropName="checked"><Switch onChange={(checked) => { if (!checked) form.setFieldValue("isDefault", false); }} /></Form.Item>
        <Form.Item name="isDefault" label="设为默认连接" valuePropName="checked"><Switch disabled={!enabled} /></Form.Item>
      </Space>
      <Button type="primary" htmlType="submit" loading={saving} disabled={!!profileId && !profile}>保存自定义连接</Button>
    </Form>}
  </Drawer>;
}

function connectionStatusLabel(status: AiConnection["connectionStatus"]): string {
  return {
    configured: "已配置",
    missing_credential: "缺少 API Key",
    disabled: "已停用",
    legacy: "兼容连接",
  }[status];
}

function capabilitySnapshot(connection: AiConnection, capability: AiCapability): AiCapabilitySnapshot | null {
  return (connection.capabilities ?? []).find((item) => item.capability === capability) ?? null;
}

function capabilityStatusLabel(snapshot: AiCapabilitySnapshot | null): string {
  if (!snapshot) return "未确认";
  if (snapshot.status === "available") return snapshot.verifiedAt ? "已验证可用" : "可用（验证时间未知）";
  if (snapshot.status === "unavailable") return "不可用";
  return snapshot.catalogDeclared ? "目录支持，尚未验证" : "未确认";
}

function ModelTestResult({ state }: { state?: ModelTestState }) {
  if (!state) return <Typography.Text type="secondary" className="ai-test-result">连接/文本：未验证</Typography.Text>;
  if (state.status === "testing") return <Typography.Text type="secondary" className="ai-test-result">连接/文本：正在验证…</Typography.Text>;
  if (state.status === "success") return <Alert className="ai-test-result" type="success" showIcon title="连接/文本验证成功" description={`${aiProviderLabel(state.result?.provider)}${state.result?.latencyMs === undefined || state.result.latencyMs === null ? "" : ` · ${state.result.latencyMs} ms`}；各项能力请以当前状态为准。`} />;
  return <Alert className="ai-test-result" type="error" showIcon title="连接/文本验证失败" description={state.error ?? "模型连接未成功，请检查配置后重试。"} />;
}

type AgentRunState =
  | { status: "idle" }
  | { status: "running" }
  | { status: "completed"; response: AgentRunResponse }
  | { status: "incomplete"; response: AgentRunResponse }
  | { status: "failed"; response?: AgentRunResponse; error: string; retryable: boolean };

export function AiWorkspacePage() {
  const api = useTaskApi();
  const navigate = useNavigate();
  const [connections, setConnections] = useState<AiConnection[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [prompt, setPrompt] = useState("");
  const [promptError, setPromptError] = useState<string | null>(null);
  const [runState, setRunState] = useState<AgentRunState>({ status: "idle" });
  const running = useRef(false);

  const refreshConnections = useCallback(async () => {
    const nextConnections = await api.listAiConnections();
    setConnections(nextConnections);
    setLoadError(null);
  }, [api]);

  useEffect(() => {
    let active = true;
    api.listAiConnections().then(
      (nextConnections) => {
        if (!active) return;
        setConnections(nextConnections);
        setLoadError(null);
        setLoading(false);
      },
      (reason: unknown) => {
        if (!active) return;
        setLoadError(safeAiError(reason));
        setLoading(false);
      },
    );
    return () => { active = false; };
  }, [api]);

  const runAgent = async () => {
    if (running.current || runState.status === "running") return;
    const cleanPrompt = prompt.trim();
    if (!cleanPrompt) {
      setPromptError("请输入研究需求");
      return;
    }
    const connection = defaultAiConnection(connections);
    if (!connection) {
      setRunState({ status: "failed", error: "请先配置可用的 API 连接。", retryable: false });
      return;
    }
    setPromptError(null);
    running.current = true;
    setRunState({ status: "running" });
    try {
      const response = await api.runAiAgent({
        prompt: cleanPrompt,
        connectionId: connection.connectionId,
      });
      if (response.status === "completed" && !response.errorCode && !response.modelErrorCode) {
        setRunState({ status: "completed", response });
      } else if (response.status === "incomplete") {
        setRunState({ status: "incomplete", response });
      } else {
        setRunState({
          status: "failed",
          response,
          error: safeAiErrorCode(response.modelErrorCode ?? response.errorCode),
          retryable: response.toolCallsCount === 0,
        });
      }
    } catch (reason) {
      setRunState({ status: "failed", error: safeAiError(reason), retryable: false });
    } finally {
      running.current = false;
    }
  };

  const available = availableAiConnections(connections);
  const activeConnection = defaultAiConnection(connections);
  if (loading) return <LoadingBlock />;
  return <Page title="AI 工作区" subtitle="运行兼容的一次性 Agent 请求">
    <Button className="status-alert" onClick={() => navigate("/research")}>前往研究工作台</Button>
    {loadError && <Alert className="status-alert" type="error" showIcon title="AI 连接加载失败" description={loadError} action={<Button size="small" onClick={() => void refreshConnections().catch((reason) => setLoadError(safeAiError(reason)))}>重试</Button>} />}
    <Card>
      {!available.length ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="请先配置 API 连接">
        <Button type="primary" onClick={() => navigate("/settings?tab=ai")}>前往 API 设置</Button>
      </Empty> : <>
        <Alert className="status-alert" type="info" showIcon title="默认 API 连接" description={activeConnection ? activeConnection.displayName : "将使用第一个可用连接。"} />
        <Form layout="vertical" onFinish={() => void runAgent()}>
          <Form.Item label="研究需求" required validateStatus={promptError ? "error" : undefined} help={promptError}>
            <Input.TextArea aria-label="研究需求" value={prompt} onChange={(event) => { setPrompt(event.target.value); if (promptError) setPromptError(null); }} rows={7} maxLength={1_000_000} placeholder="例如：分析新能源汽车最近的用户讨论趋势，并生成总结。" />
          </Form.Item>
          <Button type="primary" htmlType="submit" loading={runState.status === "running"} disabled={runState.status === "running"}>运行 AI</Button>
        </Form>
        {runState.status === "idle" && <Typography.Text type="secondary" className="ai-run-idle">执行状态：等待运行</Typography.Text>}
      </>}
    </Card>
    {runState.status === "running" && <Alert className="section-card" type="info" showIcon title="AI 正在处理…" description="当前 Agent API 为同步调用；完成后将在此显示最终结果。" />}
    {runState.status === "failed" && <Alert
      className="section-card"
      type="error"
      showIcon
      title="AI 执行失败"
      description={<>{runState.error}{!runState.retryable && <><br />本次请求可能仍在后端完成；为避免创建重复采集任务，请先到任务列表确认后再提交新的需求。</>}</>}
      action={runState.retryable
        ? <Button size="small" onClick={() => void runAgent()}>再次运行</Button>
        : <Button size="small" onClick={() => navigate("/tasks")}>查看任务</Button>}
    />}
    {runState.status === "incomplete" && <Card className="section-card" title="AI 执行结果" extra={<Tag color="warning">结果不完整</Tag>}>
      <Alert type="warning" showIcon title="响应不完整" description="响应不完整，因为模型输出已达到上限。以下内容仅为部分结果。" />
      <Descriptions size="small" column={2} items={[
        { key: "status", label: "状态", children: "部分结果" },
        { key: "steps", label: "执行步骤", children: runState.response.steps },
        { key: "tools", label: "工具调用", children: runState.response.toolCallsCount },
      ]} />
      <Typography.Title level={5}>部分回答</Typography.Title>
      <pre className="ai-result" aria-label="AI 执行结果">{runState.response.text}</pre>
    </Card>}
    {runState.status === "completed" && <Card className="section-card" title="AI 执行结果" extra={<Tag color="success">已完成</Tag>}>
      <Descriptions size="small" column={2} items={[
        { key: "status", label: "状态", children: "已完成" },
        { key: "steps", label: "执行步骤", children: runState.response.steps },
        { key: "tools", label: "工具调用", children: runState.response.toolCallsCount },
      ]} />
      <Typography.Title level={5}>最终回答 / 报告</Typography.Title>
      <pre className="ai-result" aria-label="AI 执行结果">{runState.response.text}</pre>
    </Card>}
  </Page>;
}

function availableAiConnections(connections: AiConnection[]) {
  return connections.filter((connection) => connection.enabled && (connection.credentialPresent || connection.legacy) && capabilitySnapshot(connection, "TEXT")?.status !== "unavailable");
}

function defaultAiConnection(connections: AiConnection[]) {
  const available = availableAiConnections(connections);
  return available.find((connection) => connection.isDefault) ?? available[0] ?? null;
}

function aiProviderLabel(provider: AiModelProvider | undefined): string {
  return {
    openai: "OpenAI",
    qwen: "通义千问",
    deepseek: "DeepSeek",
    claude: "Claude",
    gemini: "Gemini",
    custom: "自定义兼容服务",
  }[provider ?? "custom"] ?? "模型服务";
}

function safeAiError(reason: unknown): string {
  return reason instanceof ApiError ? safeAiErrorCode(reason.code) : "操作未完成，请检查本地服务和模型配置后重试。";
}

function safeAiErrorCode(code: string | null | undefined): string {
  const messages: Record<string, string> = {
    BACKEND_UNAVAILABLE: "无法连接本地服务，请确认应用后端正在运行。",
    BACKEND_TIMEOUT: "本地服务响应超时，请稍后重试。",
    MODEL_PROFILE_NOT_FOUND: "API 连接不存在，请刷新后重试。",
    MODEL_PROFILE_DISABLED: "该 API 连接已停用，请在设置中启用后重试。",
    MODEL_PROFILE_INVALID: "API 连接无效，请重新创建连接。",
    MODEL_PROFILE_CREDENTIAL_REQUIRES_RESET: "请先删除已保存的 API Key，再重新创建连接。",
    MODEL_PROFILE_READ_FAILED: "API 连接读取失败，请稍后重试。",
    MODEL_PROFILE_SAVE_FAILED: "API 连接保存失败，请稍后重试。",
    MODEL_PROFILE_DELETE_FAILED: "API 连接删除失败，请稍后重试。",
    AI_CONNECTION_REQUIRED: "请先配置可用的 API 连接。",
    AI_CONNECTION_UNSUPPORTED: "该兼容连接不受当前服务目录支持。",
    MODEL_CREDENTIAL_INVALID: "API Key 格式无效，请检查后重新输入。",
    CREDENTIAL_NOT_FOUND: "该连接尚未配置 API Key。",
    CREDENTIAL_READ_FAILED: "无法读取安全凭据状态，请稍后重试。",
    CREDENTIAL_WRITE_FAILED: "API Key 保存失败，请稍后重试。",
    CREDENTIAL_DELETE_FAILED: "API Key 删除失败，请稍后重试。",
    CREDENTIAL_UNAVAILABLE: "Windows 安全凭据存储当前不可用。",
    MODEL_AUTH_FAILED: "模型认证失败，请更新 API Key 后重试。",
    MODEL_RATE_LIMITED: "模型服务限流，请稍后再试。",
    MODEL_NETWORK_ERROR: "无法连接模型服务，请检查网络。",
    MODEL_TIMEOUT: "模型响应超时，请稍后重试或调整超时设置。",
    MODEL_REQUEST_REJECTED: "模型服务拒绝了请求，请检查模型配置。",
    MODEL_INVALID_CONFIG: "模型配置无效，请检查后重试。",
    MODEL_REQUEST_INVALID: "模型请求无效，请调整需求或模型配置后重试。",
    MODEL_RESPONSE_INVALID: "模型返回无效结果，请稍后重试。",
    MODEL_SERVICE_ERROR: "模型服务暂时不可用，请稍后重试。",
    AGENT_TIMEOUT: "AI 执行超时，请缩小需求范围后重试。",
    AGENT_STEP_LIMIT: "AI 执行步骤达到上限，请缩小或拆分需求后重试。",
    AGENT_CONTEXT_LIMIT: "AI 请求上下文过大，请缩小需求范围后重试。",
    AGENT_TOOL_CALL_LIMIT: "单个执行步骤的工具调用过多，请缩小需求范围后重试。",
    AGENT_MODEL_TRUNCATED: "模型输出已达到上限，结果不完整。",
    AGENT_MODEL_ERROR: "模型调用失败，请检查模型配置后重试。",
    AGENT_REQUEST_INVALID: "研究需求或运行参数无效，请调整后重试。",
    AGENT_BUSY: "已有 AI 请求正在执行，请等待当前请求完成后再试。",
    AGENT_ERROR: "AI 执行未完成，请稍后重试。",
    TOOL_NOT_FOUND: "所需工具当前不可用，请稍后重试。",
    TOOL_INVALID_ARGUMENTS: "AI 工具请求无效，请调整需求后重试。",
    TOOL_UNAVAILABLE: "AI 工具当前不可用，请稍后重试。",
    TOOL_EXECUTION_FAILED: "数据查询、分析或报告生成失败，请稍后重试。",
    TOOL_FORBIDDEN: "当前请求不允许使用该工具。",
    TOOL_BUSY: "AI 工具正忙，请稍后重试。",
    ANALYSIS_INVALID_INPUT: "分析请求无效，请调整需求后重试。",
    ANALYSIS_DATA_TOO_LARGE: "待分析数据过多，请缩小需求范围后重试。",
    ANALYSIS_MODEL_ERROR: "分析生成失败，请稍后重试。",
    ANALYSIS_RESPONSE_INVALID: "分析结果无效，请稍后重试。",
    REPORT_INVALID_INPUT: "报告请求无效，请调整需求后重试。",
    REPORT_MODEL_ERROR: "报告生成失败，请稍后重试。",
    REPORT_RESPONSE_INVALID: "报告内容无效，请稍后重试。",
    REPORT_SOURCE_INVALID: "报告引用数据无效，请稍后重试。",
  };
  return code ? messages[code] ?? "操作未完成，请检查配置后重试。" : "操作未完成，请检查配置后重试。";
}

function ResultSummary({ result, onOpen }: { result: TaskResult; onOpen: () => void }) {
  return <Space orientation="vertical" size="middle">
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
  const [pageEvidenceDatasetId, setPageEvidenceDatasetId] = useState<string | null>(null);
  const [pageEvidenceStatus, setPageEvidenceStatus] = useState<ResultDataset["evidenceStatus"]>();
  const [pageEvidenceErrorCode, setPageEvidenceErrorCode] = useState<ResultDataset["evidenceErrorCode"]>();
  const [refreshKey, setRefreshKey] = useState(0);
  const dataset = result.datasets.find((item) => item.id === datasetId) ?? result.datasets[0];
  const pageEvidenceMatchesDataset = pageEvidenceDatasetId === dataset?.id;
  const evidenceStatus = pageEvidenceMatchesDataset && pageEvidenceStatus !== undefined ? pageEvidenceStatus : dataset?.evidenceStatus ?? null;
  const evidenceErrorCode = pageEvidenceMatchesDataset && pageEvidenceErrorCode !== undefined ? pageEvidenceErrorCode : dataset?.evidenceErrorCode ?? null;
  const evidenceMode = dataset?.evidenceMode ?? null;
  const evidenceState = evidenceStatusDetails(evidenceStatus, evidenceErrorCode, evidenceMode);
  useEffect(() => {
    const next = result.datasets[0]?.id ?? "";
    setDatasetId(next);
    setPage(1);
    setPageEvidenceDatasetId(null);
    setPageEvidenceStatus(undefined);
    setPageEvidenceErrorCode(undefined);
  }, [result.id]);
  useEffect(() => {
    if (!dataset || dataset.format === "excel" || result.status === "missing") return;
    let active = true;
    setLoading(true);
    setPageEvidenceDatasetId(dataset.id);
    setPageEvidenceStatus(dataset.evidenceStatus);
    setPageEvidenceErrorCode(dataset.evidenceErrorCode);
    api.getResultRecords(result.taskId, dataset.id, (page - 1) * 50, 50, query).then(
      (response) => {
        if (active) {
          setRecords(response.items);
          setTotal(response.total);
          setPageEvidenceDatasetId(dataset.id);
          setPageEvidenceStatus(response.evidenceStatus === undefined ? dataset.evidenceStatus : response.evidenceStatus);
          setPageEvidenceErrorCode(response.evidenceErrorCode === undefined ? dataset.evidenceErrorCode : response.evidenceErrorCode);
          setError(null);
          setLoading(false);
        }
      },
      (reason: Error) => { if (active) { setError(reason.message); setLoading(false); } },
    );
    return () => { active = false; };
  }, [api, dataset, page, query, refreshKey, result.status, result.taskId]);
  const exportData = async () => {
    if (!dataset || !evidenceExportAvailable(evidenceStatus, evidenceErrorCode, evidenceMode)) return;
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
      <Tabs activeKey={dataset?.id} onChange={(id) => { setDatasetId(id); setPage(1); setPageEvidenceDatasetId(null); setPageEvidenceStatus(undefined); setPageEvidenceErrorCode(undefined); }} items={result.datasets.map((item) => ({ key: item.id, label: `${datasetLabel(item)} (${item.recordCount})` }))} />
      {evidenceState && <Alert className="status-alert" type={evidenceState.type} showIcon title={evidenceState.title} description={evidenceState.description} />}
      {dataset?.format === "excel" ? <Alert type="info" showIcon title="Excel 文件已归档" description="当前版本提供文件元数据与打开目录；表格预览需后续加入 Excel 读取能力。" /> : <>
        <Space className="result-toolbar" wrap>
          <Input.Search allowClear placeholder="搜索标题、正文或作者" onSearch={(value) => { setQuery(value); setPage(1); }} style={{ width: 320 }} />
          <Select value={exportFormat} onChange={setExportFormat} options={["jsonl", "json", "csv"].map((value) => ({ value, label: value.toUpperCase() }))} style={{ width: 110 }} />
          <Button onClick={() => setRefreshKey((value) => value + 1)}>刷新数据状态</Button>
          <Button icon={<DownloadOutlined />} disabled={!evidenceExportAvailable(evidenceStatus, evidenceErrorCode, evidenceMode)} onClick={() => void exportData()}>导出</Button>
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

function evidenceStatusDetails(status: ResultDataset["evidenceStatus"], errorCode: ResultDataset["evidenceErrorCode"], mode: ResultDataset["evidenceMode"]) {
  const details: Record<EvidenceStatus, { title: string; type: "success" | "info" | "warning" | "error"; description: string }> = {
    verified: { title: "数据可用", type: "success", description: "已保存的数据与当前来源一致。" },
    changed: { title: "来源已变化", type: "warning", description: "查看和导出使用采集时保存的数据。" },
    missing: { title: "来源已缺失", type: "warning", description: "查看和导出使用采集时保存的数据。" },
    parse_error: { title: "来源无法解析", type: "error", description: "请检查结果文件后刷新。" },
    unverifiable: { title: "数据状态待确认", type: "warning", description: "暂时无法检查来源，请稍后刷新。" },
    verification_required: { title: "数据等待检查", type: "warning", description: "刷新数据状态后继续查看。" },
    legacy_unverifiable: { title: "历史数据", type: "info", description: "此数据集由旧版本保存。" },
  };
  const fallback = { title: "数据状态待确认", type: "warning" as const, description: "请刷新数据状态或更新应用。" };
  const detail = isEvidenceStatus(status) ? details[status] : fallback;
  const modeMissing = mode === null || mode === undefined;
  const modeUnknown = !modeMissing && !isEvidenceMode(mode);
  const unavailable = errorCode === "EVIDENCE_UNAVAILABLE";
  const metadataMissing = errorCode === "EVIDENCE_METADATA_MISSING";
  return {
    title: unavailable ? "数据暂不可用" : metadataMissing ? "数据索引不完整" : modeMissing || modeUnknown ? "数据格式待确认" : detail.title,
    type: unavailable ? "error" as const : modeMissing || modeUnknown || metadataMissing ? "warning" as const : detail.type,
    description: <>{unavailable ? "请检查结果文件后刷新。" : modeMissing || modeUnknown ? "请刷新数据状态或更新应用。" : detail.description}{errorCode && <> <Typography.Text code>{errorCode}</Typography.Text></>}</>,
  };
}

function evidenceExportAvailable(status: ResultDataset["evidenceStatus"], errorCode: ResultDataset["evidenceErrorCode"], mode: ResultDataset["evidenceMode"]): boolean {
  // Verification warnings keep immutable snapshots, but a missing/unknown
  // mode/status or any evidence metadata error cannot safely promise an export.
  return isEvidenceMode(mode) && isEvidenceStatus(status) && errorCode === null;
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

function diagnosticStatusTag(status: "ok" | "warning" | "error") {
  const meta = { ok: ["正常", "success"], warning: ["注意", "warning"], error: ["异常", "error"] }[status];
  return <Tag color={meta[1]}>{meta[0]}</Tag>;
}

function settingsMaxItems(platform: PlatformDefinition, crawlerType: CrawlerType, settings: AppSettings): number {
  return clampMaxItems(platform, crawlerType, settings.advanced.defaultMaxItems);
}

function clampMaxItems(platform: PlatformDefinition, crawlerType: CrawlerType, value: number): number {
  const minimum = crawlerType === "search" ? platform.limits.minItems : 1;
  return Math.min(platform.limits.maxItems, Math.max(minimum, value));
}

function settingsUpdate(settings: AppSettings): SettingsUpdate {
  return {
    general: { ...settings.general },
    browser: { mode: settings.browser.mode },
    data: { dataDirectory: settings.data.dataDirectory, resultsDirectory: settings.data.resultsDirectory },
    proxy: { ...settings.proxy },
    advanced: {
      defaultMaxItems: settings.advanced.defaultMaxItems,
      commentsDefault: settings.advanced.commentsDefault,
      debugLogLevel: settings.advanced.debugLogLevel,
    },
  };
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
    ACCOUNT_LOGIN_REQUIRED: { title: `${task.platformName}需要登录`, detail: "请在账号管理中登录，然后新建采集任务。有效会话会自动复用。" },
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
