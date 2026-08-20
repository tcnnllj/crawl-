import {
  BarChartOutlined,
  DatabaseOutlined,
  HomeOutlined,
  PlusCircleOutlined,
  SettingOutlined,
  TeamOutlined,
  UnorderedListOutlined,
} from "@ant-design/icons";
import { App as AntApp, ConfigProvider, Layout, Menu, Typography } from "antd";
import { useState } from "react";
import { HashRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { AccountsPage, DashboardPage, NewTaskPage, ResultsPage, SettingsPage, TaskDetailPage, TasksPage } from "./pages";
import { MockTaskApiClient } from "./mockTaskApi";
import type { TaskApiClient } from "./taskApi";
import { TaskApiProvider } from "./taskApi";
import "./styles.css";

const defaultClient = new MockTaskApiClient();

export default function App({ client = defaultClient }: { client?: TaskApiClient }) {
  return (
    <ConfigProvider theme={{ token: { colorPrimary: "#2563eb", borderRadius: 8, colorBgLayout: "#f3f6fa" } }}>
      <AntApp>
        <TaskApiProvider client={client}>
          <HashRouter>
            <AppShell />
          </HashRouter>
        </TaskApiProvider>
      </AntApp>
    </ConfigProvider>
  );
}

function AppShell() {
  const [collapsed, setCollapsed] = useState(false);
  const location = useLocation();
  const navigate = useNavigate();
  const selected = location.pathname.startsWith("/tasks/") ? "/tasks" : location.pathname;
  const title = navItems.find((item) => item.key === selected)?.label ?? "任务详情";
  return (
    <Layout className="app-shell">
      <Layout.Sider collapsible collapsed={collapsed} onCollapse={setCollapsed} width={232} theme="dark">
        <div className="brand"><DatabaseOutlined /><span>{collapsed ? "MC" : "MediaCrawler"}</span></div>
        <Menu theme="dark" mode="inline" selectedKeys={[selected]} items={navItems} onClick={({ key }) => navigate(key)} />
        {!collapsed && <div className="version">Desktop · Phase 5 Mock</div>}
      </Layout.Sider>
      <Layout>
        <Layout.Header className="top-header"><Typography.Text strong>{title}</Typography.Text><Typography.Text type="secondary">本地数据采集工作台</Typography.Text></Layout.Header>
        <Layout.Content className="content">
          <Routes>
            <Route path="/" element={<DashboardPage />} />
            <Route path="/new" element={<NewTaskPage />} />
            <Route path="/tasks" element={<TasksPage />} />
            <Route path="/tasks/:id" element={<TaskDetailPage />} />
            <Route path="/results" element={<ResultsPage />} />
            <Route path="/accounts" element={<AccountsPage />} />
            <Route path="/settings" element={<SettingsPage />} />
          </Routes>
        </Layout.Content>
      </Layout>
    </Layout>
  );
}

const navItems = [
  { key: "/", icon: <HomeOutlined />, label: "工作台" },
  { key: "/new", icon: <PlusCircleOutlined />, label: "新建任务" },
  { key: "/tasks", icon: <UnorderedListOutlined />, label: "任务" },
  { key: "/results", icon: <BarChartOutlined />, label: "结果中心" },
  { key: "/accounts", icon: <TeamOutlined />, label: "账号" },
  { key: "/settings", icon: <SettingOutlined />, label: "设置" },
];
