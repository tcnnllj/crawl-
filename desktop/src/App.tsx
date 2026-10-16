import {
  BarChartOutlined,
  DatabaseOutlined,
  HomeOutlined,
  PlusCircleOutlined,
  RobotOutlined,
  SettingOutlined,
  TeamOutlined,
  UnorderedListOutlined,
} from "@ant-design/icons";
import { App as AntApp, ConfigProvider, Layout, Menu, theme as antTheme, Typography } from "antd";
import { useEffect, useRef, useState } from "react";
import { HashRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { DesktopRuntime } from "./desktopRuntime";
import { ResearchPane } from "./researchPane";
import { AccountsPage, AiWorkspacePage, DashboardPage, NewTaskPage, ResultsPage, SettingsPage, TaskDetailPage, TasksPage } from "./pages";
import type { AppSettings } from "./task";
import type { TaskApiClient } from "./taskApi";
import { TaskApiProvider, useTaskApi } from "./taskApi";
import "./styles.css";

export default function App({ client }: { client?: TaskApiClient }) {
  const application = <ConfiguredApp />;
  return client ? <TaskApiProvider client={client}>{application}</TaskApiProvider> : <DesktopRuntime>{application}</DesktopRuntime>;
}

function ConfiguredApp() {
  const api = useTaskApi();
  const [settings, setSettings] = useState<AppSettings | null>(null);
  useEffect(() => {
    let active = true;
    void api.getSettings().then((value) => active && setSettings(value), () => undefined);
    return () => { active = false; };
  }, [api]);
  const dark = settings?.general.theme === "dark"
    || (settings?.general.theme === "system" && window.matchMedia?.("(prefers-color-scheme: dark)").matches);
  return <ConfigProvider theme={{
    algorithm: dark ? antTheme.darkAlgorithm : antTheme.defaultAlgorithm,
    token: { colorPrimary: "#2563eb", borderRadius: 8, colorBgLayout: dark ? "#101827" : "#f3f6fa" },
  }}><AntApp><HashRouter><AppShell settings={settings} onSettingsSaved={setSettings} /></HashRouter></AntApp></ConfigProvider>;
}

function AppShell({ settings, onSettingsSaved }: { settings: AppSettings | null; onSettingsSaved: (settings: AppSettings) => void }) {
  const [collapsed, setCollapsed] = useState(false);
  const location = useLocation();
  const navigate = useNavigate();
  const startupApplied = useRef(false);
  useEffect(() => {
    if (!settings || startupApplied.current) return;
    startupApplied.current = true;
    const target = { dashboard: "/", new: "/new", tasks: "/tasks" }[settings.general.startBehavior];
    if (location.pathname === "/" && target !== "/") navigate(target, { replace: true });
  }, [location.pathname, navigate, settings]);
  const selected = location.pathname.startsWith("/tasks/") ? "/tasks" : location.pathname;
  const title = navItems.find((item) => item.key === selected)?.label ?? "任务详情";
  return (
    <Layout className="app-shell">
      <Layout.Sider collapsible collapsed={collapsed} onCollapse={setCollapsed} width={232} theme="dark">
        <div className="brand"><DatabaseOutlined /><span>{collapsed ? "MC" : "MediaCrawler"}</span></div>
        <Menu theme="dark" mode="inline" selectedKeys={[selected]} items={navItems} onClick={({ key }) => navigate(key)} />
        {!collapsed && <div className="version">Desktop · Local</div>}
      </Layout.Sider>
      <Layout>
        <Layout.Header className="top-header"><Typography.Text strong>{title}</Typography.Text><Typography.Text type="secondary">本地数据采集工作台</Typography.Text></Layout.Header>
        <Layout.Content className="content">
          <Routes>
            <Route path="/" element={<DashboardPage />} />
            <Route path="/research" element={<ResearchPane />} />
            <Route path="/new" element={<NewTaskPage />} />
            <Route path="/tasks" element={<TasksPage />} />
            <Route path="/tasks/:id" element={<TaskDetailPage />} />
            <Route path="/results" element={<ResultsPage />} />
            <Route path="/accounts" element={<AccountsPage />} />
            <Route path="/ai" element={<AiWorkspacePage />} />
            <Route path="/settings" element={<SettingsPage onSaved={onSettingsSaved} />} />
          </Routes>
        </Layout.Content>
      </Layout>
    </Layout>
  );
}

const navItems = [
  { key: "/", icon: <HomeOutlined />, label: "工作台" },
  { key: "/research", icon: <RobotOutlined />, label: "研究" },
  { key: "/new", icon: <PlusCircleOutlined />, label: "新建任务" },
  { key: "/tasks", icon: <UnorderedListOutlined />, label: "任务" },
  { key: "/results", icon: <BarChartOutlined />, label: "结果中心" },
  { key: "/accounts", icon: <TeamOutlined />, label: "账号" },
  { key: "/ai", icon: <RobotOutlined />, label: "AI 工作区" },
  { key: "/settings", icon: <SettingOutlined />, label: "设置" },
];
