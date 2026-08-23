import { PlayCircleOutlined, PlusOutlined, StopOutlined } from "@ant-design/icons";
import {
  Alert,
  App as AntApp,
  Button,
  Card,
  Col,
  Collapse,
  Descriptions,
  Empty,
  Form,
  Input,
  InputNumber,
  Result,
  Row,
  Select,
  Space,
  Statistic,
  Switch,
  Tabs,
  Typography,
} from "antd";
import { useEffect, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { crawlerTypeLabel, ErrorBlock, formatTime, LoadingBlock, platformLabel, StatusTag, TaskTable } from "./components";
import { useBackendRuntime } from "./desktopRuntime";
import type { CreateTaskRequest, Task, TaskLog, TaskStatus } from "./task";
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
  const crawlerType = Form.useWatch("crawlerType", form) ?? "search";
  const comments = Form.useWatch("comments", form) ?? false;
  const label = { search: "关键词", detail: "内容 ID / 内容链接", creator: "作者 ID / 作者主页链接" }[crawlerType];
  const submit = async (request: CreateTaskRequest) => {
    try {
      const task = await api.createTask(request);
      message.success("任务已创建，等待手动启动");
      navigate(`/tasks/${task.id}`);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "创建任务失败");
    }
  };
  return (
    <Page title="新建任务" subtitle="创建任务不会自动开始采集">
      <Card className="form-card">
        <Form<CreateTaskRequest>
          form={form}
          layout="vertical"
          initialValues={{ platform: "xhs", crawlerType: "search", loginType: "qrcode", maxItems: 3, comments: false, subComments: false, saveOption: "jsonl", headless: false }}
          onFinish={submit}
        >
          <Row gutter={16}>
            <Col span={12}><Form.Item name="platform" label="平台" rules={[{ required: true }]}><Select options={platformOptions} /></Form.Item></Col>
            <Col span={12}><Form.Item name="crawlerType" label="采集模式" rules={[{ required: true }]}><Select options={crawlerOptions} /></Form.Item></Col>
          </Row>
          <Form.Item name="input" label={label} rules={[{ required: true, whitespace: true, message: `请输入${label}` }]}>
            <Input placeholder={`请输入${label}`} allowClear />
          </Form.Item>
          <Form.Item name="loginType" label="登录方式"><Select options={[{ value: "qrcode", label: "扫码登录" }]} /></Form.Item>
          <Collapse ghost items={[{ key: "advanced", label: "高级选项", forceRender: true, children: (
            <Row gutter={16}>
              <Col span={12}><Form.Item name="maxItems" label="最大采集数量" rules={[{ required: true }]}><InputNumber min={1} max={10000} style={{ width: "100%" }} /></Form.Item></Col>
              <Col span={12}><Form.Item name="saveOption" label="保存格式"><Select options={saveOptions} /></Form.Item></Col>
              <Col span={8}><Form.Item name="comments" label="采集评论" valuePropName="checked"><Switch /></Form.Item></Col>
              <Col span={8}><Form.Item name="subComments" label="采集二级评论" valuePropName="checked" rules={[{ validator: (_, value) => value && !comments ? Promise.reject(new Error("采集二级评论需要同时采集评论")) : Promise.resolve() }]}><Switch disabled={!comments} /></Form.Item></Col>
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
  const { message } = AntApp.useApp();
  const [task, setTask] = useState<Task | null>(null);
  const [logs, setLogs] = useState<TaskLog[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let active = true;
    Promise.all([api.getTask(id), api.getLogs(id)]).then(
      ([nextTask, nextLogs]) => { if (active) { setTask(nextTask); setLogs(nextLogs); setLoading(false); } },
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
      {task.status === "waiting_login" && <Alert className="status-alert" type="warning" showIcon title="等待登录" description="请在已打开的浏览器中完成小红书登录。登录完成后任务会自动继续。" />}
      {task.status === "failed" && <Alert className="status-alert" type="error" showIcon title={errorText(task).title} description={errorText(task).detail} />}
      <Card>
        <Tabs items={[
          { key: "overview", label: "概览", children: <TaskOverview task={task} /> },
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
    { key: "platform", label: "平台", children: platformLabel(task.platform) },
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
  return <Placeholder title="结果中心尚未接入" detail="采集结果浏览与导出将在后续阶段提供。" />;
}

export function AccountsPage() {
  return <Placeholder title="账号管理尚未接入" detail="平台账号与安全凭据管理将在后续阶段提供。" />;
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

function Placeholder({ title, detail }: { title: string; detail: string }) {
  return <Card><Result status="info" title={title} subTitle={detail} /></Card>;
}

function Page({ title, subtitle, actions, children }: { title: string; subtitle: string; actions?: React.ReactNode; children: React.ReactNode }) {
  return <div className="page"><div className="page-header"><div><Typography.Title level={2}>{title}</Typography.Title><Typography.Text type="secondary">{subtitle}</Typography.Text></div>{actions}</div>{children}</div>;
}

const platformOptions = [{ value: "xhs", label: "小红书" }];
const crawlerOptions = [{ value: "search", label: "关键词搜索" }, { value: "detail", label: "指定内容" }, { value: "creator", label: "指定作者" }];
const saveOptions = ["jsonl", "json", "csv", "excel"].map((value) => ({ value, label: value.toUpperCase() }));

function errorText(task: Task): { title: string; detail: string | null } {
  const known: Record<string, { title: string; detail: string }> = {
    AUTH_REQUIRED: { title: "需要登录小红书", detail: "请在浏览器中完成登录后重试。" },
    AUTH_EXPIRED: { title: "小红书登录已失效", detail: "请重新登录后重试。" },
    NETWORK_ERROR: { title: "网络连接异常", detail: "请检查网络或代理设置。" },
    PLATFORM_LIMIT: { title: "平台暂时限制访问", detail: "请稍后再试。" },
    BROWSER_ERROR: { title: "浏览器启动失败", detail: "请确认 Chrome、Edge 或 Playwright 浏览器可用。" },
    OUTPUT_ERROR: { title: "未发现采集结果", detail: "请检查目标是否公开且仍然存在。" },
    PROCESS_CRASH: { title: "采集进程异常退出", detail: "请查看任务日志了解详情。" },
  };
  return known[task.errorCode ?? ""] ?? { title: task.errorCode ?? "任务失败", detail: task.errorMessage };
}
