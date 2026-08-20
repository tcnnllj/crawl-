import { EyeOutlined, PlayCircleOutlined, StopOutlined } from "@ant-design/icons";
import { Button, Empty, Space, Spin, Table, Tag, Tooltip, Typography, type TableProps } from "antd";
import type { Task, TaskStatus } from "./task";

const statusMeta: Record<TaskStatus, { label: string; color: string }> = {
  pending: { label: "待启动", color: "default" },
  queued: { label: "排队中", color: "processing" },
  starting: { label: "启动中", color: "processing" },
  waiting_login: { label: "等待登录", color: "warning" },
  running: { label: "运行中", color: "success" },
  stopping: { label: "停止中", color: "warning" },
  completed: { label: "已完成", color: "blue" },
  failed: { label: "失败", color: "error" },
  cancelled: { label: "已取消", color: "default" },
};

export function StatusTag({ status }: { status: TaskStatus }) {
  const meta = statusMeta[status];
  return <Tag color={meta.color}>{meta.label}</Tag>;
}

export function formatTime(value: string | null): string {
  return value ? new Intl.DateTimeFormat("zh-CN", { dateStyle: "short", timeStyle: "medium" }).format(new Date(value)) : "—";
}

export function TaskTable({
  tasks,
  loading = false,
  onOpen,
  onStart,
  onStop,
}: {
  tasks: Task[];
  loading?: boolean;
  onOpen: (task: Task) => void;
  onStart?: (task: Task) => void;
  onStop?: (task: Task) => void;
}) {
  const columns: TableProps<Task>["columns"] = [
    {
      title: "任务 ID",
      dataIndex: "id",
      width: 145,
      render: (id: string) => <Tooltip title={id}><Typography.Text code>{id.slice(0, 14)}</Typography.Text></Tooltip>,
    },
    { title: "平台", dataIndex: "platform", width: 90, render: platformLabel },
    { title: "模式", dataIndex: "crawlerType", width: 90, render: crawlerTypeLabel },
    { title: "目标", dataIndex: "input", ellipsis: true },
    { title: "状态", dataIndex: "status", width: 110, render: (status: TaskStatus) => <StatusTag status={status} /> },
    { title: "创建时间", dataIndex: "createdAt", width: 180, render: formatTime },
    {
      title: "操作",
      key: "actions",
      width: 190,
      render: (_, task) => (
        <Space size="small">
          <Button size="small" icon={<EyeOutlined />} onClick={() => onOpen(task)}>查看</Button>
          {task.status === "pending" && onStart && (
            <Button size="small" type="primary" icon={<PlayCircleOutlined />} onClick={() => onStart(task)}>开始</Button>
          )}
          {["queued", "starting", "waiting_login", "running"].includes(task.status) && onStop && (
            <Button size="small" danger icon={<StopOutlined />} onClick={() => onStop(task)}>停止</Button>
          )}
        </Space>
      ),
    },
  ];
  return (
    <Table
      rowKey="id"
      size="middle"
      loading={loading}
      columns={columns}
      dataSource={tasks}
      pagination={{ pageSize: 8, hideOnSinglePage: true }}
      locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无任务" /> }}
    />
  );
}

export function LoadingBlock() {
  return <div className="center-state"><Spin size="large" /></div>;
}

export function ErrorBlock({ message }: { message: string }) {
  return <div className="center-state"><Empty description={message} /></div>;
}

export function platformLabel(platform: Task["platform"]): string {
  return { xhs: "小红书", dy: "抖音", ks: "快手", bili: "Bilibili", wb: "微博", tieba: "贴吧", zhihu: "知乎" }[platform];
}

export function crawlerTypeLabel(type: Task["crawlerType"]): string {
  return { search: "搜索", detail: "详情", creator: "创作者" }[type];
}
