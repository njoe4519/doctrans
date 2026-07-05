import { createFileRoute, Link } from "@tanstack/react-router";
import { motion } from "motion/react";
import { useEffect, useState } from "react";
import {
  LayoutDashboard, Languages, History, BookMarked, Code2, Settings,
  Upload, FileText, Search, Bell, Check, Clock, ArrowLeftRight, Sun, Moon,
} from "lucide-react";

export const Route = createFileRoute("/dashboard")({
  head: () => ({
    meta: [
      { title: "Bảng điều khiển — TranslateDocs" },
      { name: "description", content: "Dịch tài liệu, giữ nguyên bố cục gốc." },
    ],
  }),
  component: Dashboard,
});

const navItems = [
  { id: "Dashboard", icon: LayoutDashboard, label: "Bảng điều khiển" },
  { id: "Translate", icon: Languages, label: "Dịch" },
  { id: "History", icon: History, label: "Lịch sử" },
  { id: "Glossary", icon: BookMarked, label: "Thuật ngữ" },
  { id: "API", icon: Code2, label: "API" },
  { id: "Settings", icon: Settings, label: "Cài đặt" },
];

type Task = {
  id: string;
  status: "processing" | "done" | "error";
  progress: number;
  stage: string;
  file_name: string;
  lang_in: string;
  lang_out: string;
  created_at?: number;
  size_bytes?: number;
};

function formatSize(bytes: number) {
  if (!bytes) return "0 Bytes";
  const k = 1024;
  const sizes = ["Bytes", "KB", "MB"];
  const i = Math.floor(Math.log(bytes) / Math.log(k));
  return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + " " + sizes[i];
}

function timeAgo(timestamp?: number) {
  if (!timestamp) return "";
  const diffSec = Date.now() / 1000 - timestamp;
  if (diffSec < 60) return "Vừa xong";
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)} phút trước`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)} giờ trước`;
  if (diffSec < 172800) return "Hôm qua";
  return `${Math.floor(diffSec / 86400)} ngày trước`;
}

function ThemeToggle() {
  const [isDark, setIsDark] = useState(true);

  useEffect(() => {
    setIsDark(document.documentElement.classList.contains("dark"));
  }, []);

  const toggle = () => {
    const next = !isDark;
    setIsDark(next);
    document.documentElement.classList.toggle("dark", next);
    try {
      localStorage.setItem("theme", next ? "dark" : "light");
    } catch {}
  };

  return (
    <button
      onClick={toggle}
      aria-label="Đổi giao diện sáng/tối"
      className="grid h-9 w-9 place-items-center rounded-full border border-border bg-secondary/60 transition hover:bg-secondary"
    >
      {isDark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
    </button>
  );
}

function Dashboard() {
  const [activeTab, setActiveTab] = useState("Dashboard");
  const activeLabel = navItems.find((n) => n.id === activeTab)?.label ?? activeTab;

  const [tasks, setTasks] = useState<Task[]>([]);
  const [settings, setSettings] = useState({
    ollama_model: "qwen2.5:8b",
    ollama_url: "http://localhost:11434/v1",
    api_key: "ollama",
    mineru_api: "",
    no_think: false,
    modal_vllm_url: "",
    modal_mineru_url: "",
    modal_gpu_token: "",
    use_cloud: false,
    cloud_model: "Qwen/Qwen3.6-35B-A3B",
  });
  const [settingsLoading, setSettingsLoading] = useState(true);

  // Fetched once here (not inside the conditionally-rendered tabs) so
  // switching tabs doesn't re-trigger a full loading-spinner flash.
  useEffect(() => {
    fetch("/api/settings")
      .then((res) => res.json())
      .then((data) => setSettings(data))
      .catch(() => toast.error("Không tải được cài đặt"))
      .finally(() => setSettingsLoading(false));

    const fetchTasks = () => {
      fetch("/api/tasks")
        .then((res) => res.json())
        .then((data) => setTasks(data))
        .catch(() => {});
    };
    fetchTasks();
    const interval = setInterval(fetchTasks, 4000);
    return () => clearInterval(interval);
  }, []);

  return (
    <div className="flex min-h-screen bg-background text-foreground">
      {/* Sidebar */}
      <aside className="hidden w-60 shrink-0 flex-col border-r border-border bg-sidebar/60 backdrop-blur md:flex">
        <div className="flex h-16 items-center gap-2 px-5">
          <div className="grid h-8 w-8 place-items-center rounded-lg bg-gradient-accent shadow-glow">
            <svg viewBox="0 0 24 24" className="h-4 w-4 text-white" fill="none" stroke="currentColor" strokeWidth="2.5">
              <path d="M4 7h7M9 5v2M5 7c0 6 5 8 5 8M11 19l4-9 4 9M12.5 16h5" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </div>
          <span className="text-sm font-semibold">TranslateDocs</span>
        </div>
        <nav className="flex-1 space-y-1 px-3">
          {navItems.map((n) => (
            <button
              key={n.id}
              onClick={() => setActiveTab(n.id)}
              className={`group flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-sm transition ${
                activeTab === n.id
                  ? "bg-secondary text-foreground"
                  : "text-muted-foreground hover:bg-secondary/60 hover:text-foreground"
              }`}
            >
              <n.icon className="h-4 w-4" />
              <span>{n.label}</span>
              {activeTab === n.id && <span className="ml-auto h-1.5 w-1.5 rounded-full bg-gradient-accent" />}
            </button>
          ))}
        </nav>
      </aside>

      {/* Main */}
      <main className="flex min-w-0 flex-1 flex-col">
        {/* Top bar */}
        <header className="flex h-16 items-center justify-between gap-4 border-b border-border px-6">
          <div className="flex items-center gap-2 text-sm">
            <Link to="/" className="text-muted-foreground transition hover:text-foreground">Trang chủ</Link>
            <span className="text-muted-foreground/40">/</span>
            <span className="font-medium">{activeLabel}</span>
          </div>
          <div className="flex items-center gap-2">
            <div className="hidden items-center gap-2 rounded-full border border-border bg-secondary/60 px-3 py-1.5 text-sm sm:flex">
              <Search className="h-3.5 w-3.5 text-muted-foreground" />
              <input
                placeholder="Tìm tài liệu…"
                className="w-56 bg-transparent text-xs outline-none placeholder:text-muted-foreground"
              />
              <kbd className="rounded bg-secondary px-1.5 py-0.5 text-[10px] text-muted-foreground">⌘K</kbd>
            </div>
            <ThemeToggle />
            <button className="grid h-9 w-9 place-items-center rounded-full border border-border bg-secondary/60 transition hover:bg-secondary">
              <Bell className="h-4 w-4" />
            </button>
          </div>
        </header>

        <div className="flex-1 space-y-8 p-6 lg:p-10">
          {activeTab === "Dashboard" && (
            <>
              {/* Header */}
              <div className="grid grid-cols-[minmax(0,1fr)_auto] items-end gap-4">
                <div className="min-w-0">
                  <h1 className="truncate text-2xl font-semibold tracking-tight sm:text-3xl">Chào mừng trở lại</h1>
                  <p className="mt-1 text-sm text-muted-foreground">Kéo thả tài liệu vào để dịch, hoặc tiếp tục công việc dở dang.</p>
                </div>
                <div className="flex shrink-0 gap-2 text-xs">
                  <Stat label="Đã dịch" value={String(tasks.filter((t) => t.status === "done").length)} />
                  <Stat label="Đang xử lý" value={String(tasks.filter((t) => t.status === "processing").length)} />
                </div>
              </div>

              {/* Upload */}
              <UploadCard onTaskDone={() => fetch("/api/tasks").then((r) => r.json()).then(setTasks).catch(() => {})} />

              {/* Recent + Preview */}
              <div className="grid gap-6 lg:grid-cols-[1.1fr_0.9fr]">
                <RecentDocs tasks={tasks} />
                <PreviewPanel />
              </div>
            </>
          )}

          {activeTab === "Settings" && (
            <SettingsTab settings={settings} setSettings={setSettings} loading={settingsLoading} />
          )}
        </div>
      </main>
    </div>
  );
}

type SettingsShape = {
  ollama_model: string;
  ollama_url: string;
  api_key: string;
  mineru_api: string;
  no_think: boolean;
  modal_vllm_url: string;
  modal_mineru_url: string;
  modal_gpu_token: string;
  use_cloud: boolean;
  cloud_model: string;
};

function SettingsTab({
  settings,
  setSettings,
  loading,
}: {
  settings: SettingsShape;
  setSettings: (s: SettingsShape) => void;
  loading: boolean;
}) {
  const [saving, setSaving] = useState(false);

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    try {
      const res = await fetch("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(settings),
      });
      if (!res.ok) throw new Error("Không lưu được cài đặt");
      const data = await res.json();
      setSettings(data.settings);
      toast.success("Đã lưu cài đặt!");
    } catch (err: any) {
      toast.error(err.message || "Không lưu được cài đặt");
    } finally {
      setSaving(false);
    }
  };

  if (loading) {
    return <div className="text-center py-10 text-muted-foreground text-sm">Đang tải cài đặt…</div>;
  }

  return (
    <motion.div
      initial={{ opacity: 0, y: 12 }}
      animate={{ opacity: 1, y: 0 }}
      className="glass shadow-card max-w-2xl rounded-3xl p-6 sm:p-8"
    >
      <h2 className="text-xl font-semibold mb-6">Cài đặt</h2>
      <form onSubmit={handleSave} className="space-y-6">

        {/* Cloud Modal settings */}
        <div className="space-y-4 rounded-2xl border border-border bg-card p-5">
          <div className="flex items-center justify-between">
            <div>
              <div className="text-sm font-semibold">Dịch qua Modal Cloud GPU</div>
              <div className="text-xs text-muted-foreground mt-0.5">Dùng GPU serverless từ xa để dịch nhanh hơn.</div>
            </div>
            <label className="relative inline-flex cursor-pointer items-center">
              <input
                type="checkbox"
                checked={settings.use_cloud}
                onChange={(e) => setSettings({ ...settings, use_cloud: e.target.checked })}
                className="peer sr-only"
              />
              <div className="peer h-6 w-11 rounded-full bg-muted after:absolute after:left-[2px] after:top-[2px] after:h-5 after:w-5 after:rounded-full after:bg-white after:shadow-sm after:transition-all after:content-[''] peer-checked:bg-gradient-accent peer-checked:after:translate-x-full" />
            </label>
          </div>

          {settings.use_cloud && (
            <div className="space-y-4 pt-3 border-t border-border">
              <div className="text-[11px] text-muted-foreground/80">
                Deploy dịch vụ GPU-only một lần (<code>modal deploy backend/doctranslate/modal_runner.py</code>),
                sau đó dán 2 URL endpoint mà nó in ra bên dưới. Chỉ các lệnh gọi GPU vLLM/MinerU chạy trên Modal --
                phần parse và render PDF vẫn chạy trên máy này, nên chỉ tính phí cho thời gian GPU thực tế.
              </div>
              <div className="grid grid-cols-2 gap-4">
                <div>
                  <label className="text-[10px] uppercase tracking-wider text-muted-foreground">URL Endpoint vLLM</label>
                  <input
                    type="text"
                    placeholder="https://...--vllm-endpoint.modal.run/v1"
                    value={settings.modal_vllm_url}
                    onChange={(e) => setSettings({ ...settings, modal_vllm_url: e.target.value })}
                    className="mt-1.5 w-full rounded-lg border border-border bg-muted px-3 py-2 text-xs text-foreground outline-none placeholder:text-muted-foreground/50"
                  />
                </div>
                <div>
                  <label className="text-[10px] uppercase tracking-wider text-muted-foreground">URL Endpoint MinerU</label>
                  <input
                    type="text"
                    placeholder="https://...--mineru-endpoint.modal.run/parse"
                    value={settings.modal_mineru_url}
                    onChange={(e) => setSettings({ ...settings, modal_mineru_url: e.target.value })}
                    className="mt-1.5 w-full rounded-lg border border-border bg-muted px-3 py-2 text-xs text-foreground outline-none placeholder:text-muted-foreground/50"
                  />
                </div>
              </div>

              <div className="grid grid-cols-2 gap-4">
                <div>
                  <label className="text-[10px] uppercase tracking-wider text-muted-foreground">GPU Auth Token</label>
                  <input
                    type="password"
                    placeholder={settings.modal_gpu_token ? "••••••••••••" : "khớp với secret GPU_AUTH_TOKEN"}
                    value={settings.modal_gpu_token}
                    onChange={(e) => setSettings({ ...settings, modal_gpu_token: e.target.value })}
                    className="mt-1.5 w-full rounded-lg border border-border bg-muted px-3 py-2 text-xs text-foreground outline-none placeholder:text-muted-foreground/50"
                  />
                </div>
                <div>
                  <label className="text-[10px] uppercase tracking-wider text-muted-foreground">Model LLM trên Cloud</label>
                  <input
                    type="text"
                    placeholder="Qwen/Qwen3.6-35B-A3B"
                    value={settings.cloud_model}
                    onChange={(e) => setSettings({ ...settings, cloud_model: e.target.value })}
                    className="mt-1.5 w-full rounded-lg border border-border bg-muted px-3 py-2 text-xs text-foreground outline-none placeholder:text-muted-foreground/50"
                  />
                </div>
              </div>
            </div>
          )}
        </div>

        {/* Local settings */}
        <div className="space-y-4 rounded-2xl border border-border bg-card p-5">
          <div className="text-sm font-semibold">Cài đặt dịch cục bộ (Ollama)</div>
          <div className="grid grid-cols-2 gap-4">
            <div>
              <label className="text-[10px] uppercase tracking-wider text-muted-foreground">Model Ollama</label>
              <input
                type="text"
                value={settings.ollama_model}
                onChange={(e) => setSettings({ ...settings, ollama_model: e.target.value })}
                className="mt-1.5 w-full rounded-lg border border-border bg-muted px-3 py-2 text-xs text-foreground outline-none"
              />
            </div>
            <div>
              <label className="text-[10px] uppercase tracking-wider text-muted-foreground">URL API Ollama</label>
              <input
                type="text"
                value={settings.ollama_url}
                onChange={(e) => setSettings({ ...settings, ollama_url: e.target.value })}
                className="mt-1.5 w-full rounded-lg border border-border bg-muted px-3 py-2 text-xs text-foreground outline-none"
              />
            </div>
          </div>
          <div>
            <label className="text-[10px] uppercase tracking-wider text-muted-foreground">API Key cục bộ (không bắt buộc)</label>
            <input
              type="password"
              placeholder="Để trống hoặc nhập API key"
              value={settings.api_key}
              onChange={(e) => setSettings({ ...settings, api_key: e.target.value })}
              className="mt-1.5 w-full rounded-lg border border-border bg-muted px-3 py-2 text-xs text-foreground outline-none"
            />
          </div>
          <div>
            <label className="text-[10px] uppercase tracking-wider text-muted-foreground">URL API MinerU / WebUI phân tích PDF</label>
            <input
              type="text"
              placeholder="vd: http://localhost:8000/api/v1/parse"
              value={settings.mineru_api}
              onChange={(e) => setSettings({ ...settings, mineru_api: e.target.value })}
              className="mt-1.5 w-full rounded-lg border border-border bg-muted px-3 py-2 text-xs text-foreground outline-none"
            />
          </div>
          <div className="flex items-center justify-between pt-1">
            <div>
              <div className="text-xs font-medium">Tắt chế độ suy luận (thinking)</div>
              <div className="text-[10px] text-muted-foreground mt-0.5">Với các model cục bộ có khả năng suy luận (vd: Gemma 4) -- bỏ qua khối &lt;think&gt; để dịch nhanh hơn. Không ảnh hưởng model khác.</div>
            </div>
            <label className="relative inline-flex cursor-pointer items-center shrink-0 ml-4">
              <input
                type="checkbox"
                checked={settings.no_think}
                onChange={(e) => setSettings({ ...settings, no_think: e.target.checked })}
                className="peer sr-only"
              />
              <div className="peer h-6 w-11 rounded-full bg-muted after:absolute after:left-[2px] after:top-[2px] after:h-5 after:w-5 after:rounded-full after:bg-white after:shadow-sm after:transition-all after:content-[''] peer-checked:bg-gradient-accent peer-checked:after:translate-x-full" />
            </label>
          </div>
        </div>

        <button
          type="submit"
          disabled={saving}
          className="w-full rounded-full bg-gradient-accent py-2.5 text-xs font-semibold text-white shadow-glow transition hover:scale-[1.01] disabled:opacity-50"
        >
          {saving ? "Đang lưu…" : "Lưu cài đặt"}
        </button>
      </form>
    </motion.div>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="hidden rounded-xl border border-border bg-card px-4 py-2 sm:block">
      <div className="text-[10px] uppercase tracking-wider text-muted-foreground">{label}</div>
      <span className="text-lg font-semibold">{value}</span>
    </div>
  );
}

import { useRef } from "react";
import { toast } from "sonner";

function UploadCard({ onTaskDone }: { onTaskDone: () => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [langIn, setLangIn] = useState("en");
  const [langOut, setLangOut] = useState("vi");
  const [mode, setMode] = useState("both");
  const [progress, setProgress] = useState(0);
  const [stage, setStage] = useState<"idle" | "uploading" | "parsing" | "translating" | "done" | "error">("idle");
  const [taskId, setTaskId] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState("");
  const [outputFiles, setOutputFiles] = useState<{ mono?: string; dual?: string }>({});

  const fileInputRef = useRef<HTMLInputElement>(null);

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    if (e.target.files && e.target.files.length > 0) {
      setFile(e.target.files[0]);
      setStage("idle");
      setProgress(0);
    }
  };

  const handleUpload = async () => {
    if (!file) {
      toast.error("Vui lòng chọn tài liệu trước.");
      return;
    }

    setStage("uploading");
    setProgress(10);

    const formData = new FormData();
    formData.append("file", file);
    formData.append("lang_in", langIn);
    formData.append("lang_out", langOut);
    formData.append("mode", mode);

    try {
      const response = await fetch("/api/translate", {
        method: "POST",
        body: formData,
      });

      if (!response.ok) {
        throw new Error(await response.text() || "Không thể bắt đầu dịch");
      }

      const data = await response.json();
      const newTaskId = data.task_id;
      setTaskId(newTaskId);
      setStage("parsing");
      setProgress(20);
      toast.success("Đã tải tài liệu lên. Đang phân tích bố cục...");

      // Start status polling
      startPolling(newTaskId);
    } catch (err: any) {
      console.error("Upload error", err);
      setStage("error");
      setErrorMessage(err.message || "Không tải được file lên");
      toast.error(err.message || "Không tải được file lên");
    }
  };

  const startPolling = (tid: string) => {
    const interval = setInterval(async () => {
      try {
        const res = await fetch(`/api/tasks/${tid}`);
        if (!res.ok) throw new Error("Không lấy được trạng thái tác vụ");

        const data = await res.json();

        if (data.status === "processing") {
          setStage(data.stage);
          setProgress(data.progress);
        } else if (data.status === "done") {
          setStage("done");
          setProgress(100);
          setOutputFiles(data.output_files || {});
          toast.success("Dịch xong!");
          clearInterval(interval);
          onTaskDone();
        } else if (data.status === "error") {
          setStage("error");
          setErrorMessage(data.error || "Có lỗi xảy ra khi dịch");
          toast.error(data.error || "Dịch thất bại");
          clearInterval(interval);
          onTaskDone();
        }
      } catch (err: any) {
        console.error("Polling error", err);
        setStage("error");
        setErrorMessage("Mất kết nối tới bộ dịch.");
        clearInterval(interval);
      }
    }, 1500);
  };

  const handleReset = () => {
    setFile(null);
    setTaskId(null);
    setProgress(0);
    setStage("idle");
    setOutputFiles({});
    setErrorMessage("");
    if (fileInputRef.current) fileInputRef.current.value = "";
  };

  return (
    <motion.div
      initial={{ opacity: 0, y: 12 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.5 }}
      className="glass shadow-card relative overflow-hidden rounded-3xl p-6 sm:p-8"
    >
      <div className="absolute -top-20 left-1/2 -z-10 h-40 w-[600px] -translate-x-1/2 rounded-full bg-gradient-accent opacity-20 blur-[100px]" />
      <div className="grid gap-6 lg:grid-cols-[1.2fr_0.8fr]">

        {/* Left Side: Upload zone or configuration */}
        {stage === "idle" && !file ? (
          <div
            onClick={() => fileInputRef.current?.click()}
            className="relative flex min-h-[240px] cursor-pointer flex-col items-center justify-center rounded-2xl border-2 border-dashed border-border bg-secondary/30 p-8 transition hover:border-ring/40 hover:bg-secondary/60"
          >
            <input
              type="file"
              ref={fileInputRef}
              onChange={handleFileChange}
              className="hidden"
              accept=".pdf,.docx,.pptx,.epub,.html,.htm"
            />
            <motion.div
              animate={{ y: [0, -6, 0] }}
              transition={{ duration: 3, repeat: Infinity, ease: "easeInOut" }}
              className="mb-4 grid h-14 w-14 place-items-center rounded-2xl bg-gradient-accent shadow-glow"
            >
              <Upload className="h-6 w-6 text-white" />
            </motion.div>
            <p className="text-base font-medium">Kéo thả tài liệu vào đây</p>
            <p className="mt-1 text-xs text-muted-foreground text-center">hoặc nhấn để chọn — PDF, DOCX, PPTX, EPUB, HTML</p>
          </div>
        ) : (
          /* File info & options when file selected but not translating */
          <div className="flex flex-col justify-between space-y-6 rounded-2xl border border-border bg-card/50 p-6">
            <div className="flex items-start justify-between">
              <div className="flex items-center gap-3">
                <div className="grid h-10 w-10 place-items-center rounded-xl bg-secondary">
                  <FileText className="h-5 w-5 text-muted-foreground" />
                </div>
                <div className="min-w-0">
                  <div className="truncate text-sm font-semibold">{file?.name}</div>
                  <div className="text-[11px] text-muted-foreground">{file ? formatSize(file.size) : ""}</div>
                </div>
              </div>
              {stage === "idle" && (
                <button onClick={handleReset} className="text-xs text-muted-foreground hover:text-foreground">
                  Xóa
                </button>
              )}
            </div>

            {/* Translation settings selectors */}
            {stage === "idle" && (
              <div className="grid grid-cols-3 gap-3">
                <div>
                  <label className="text-[10px] uppercase tracking-wider text-muted-foreground">Ngôn ngữ gốc</label>
                  <select
                    value={langIn}
                    onChange={(e) => setLangIn(e.target.value)}
                    className="mt-1 w-full rounded-lg border border-border bg-muted px-2 py-1.5 text-xs text-foreground outline-none"
                  >
                    <option value="en">Tiếng Anh</option>
                    <option value="zh">Tiếng Trung</option>
                    <option value="es">Tiếng Tây Ban Nha</option>
                    <option value="ja">Tiếng Nhật</option>
                    <option value="ko">Tiếng Hàn</option>
                    <option value="fr">Tiếng Pháp</option>
                    <option value="vi">Tiếng Việt</option>
                  </select>
                </div>
                <div>
                  <label className="text-[10px] uppercase tracking-wider text-muted-foreground">Ngôn ngữ đích</label>
                  <select
                    value={langOut}
                    onChange={(e) => setLangOut(e.target.value)}
                    className="mt-1 w-full rounded-lg border border-border bg-muted px-2 py-1.5 text-xs text-foreground outline-none"
                  >
                    <option value="vi">Tiếng Việt</option>
                    <option value="en">Tiếng Anh</option>
                    <option value="zh">Tiếng Trung</option>
                    <option value="ja">Tiếng Nhật</option>
                    <option value="ko">Tiếng Hàn</option>
                    <option value="es">Tiếng Tây Ban Nha</option>
                  </select>
                </div>
                <div>
                  <label className="text-[10px] uppercase tracking-wider text-muted-foreground">Kiểu bố cục</label>
                  <select
                    value={mode}
                    onChange={(e) => setMode(e.target.value)}
                    className="mt-1 w-full rounded-lg border border-border bg-muted px-2 py-1.5 text-xs text-foreground outline-none"
                  >
                    <option value="both">Cả hai (đơn ngữ & song ngữ)</option>
                    <option value="mono">Chỉ đơn ngữ</option>
                    <option value="dual">Chỉ song ngữ</option>
                  </select>
                </div>
              </div>
            )}

            {stage === "idle" && (
              <button
                onClick={handleUpload}
                className="w-full rounded-full bg-gradient-accent py-2.5 text-xs font-semibold text-white shadow-glow transition hover:scale-[1.02]"
              >
                Dịch tài liệu
              </button>
            )}

            {/* Error Message display */}
            {stage === "error" && (
              <div className="rounded-xl border border-red-500/20 bg-red-500/5 p-4 text-xs">
                <div className="font-semibold text-red-600 dark:text-red-400">Dịch thất bại</div>
                <div className="mt-1 text-muted-foreground">{errorMessage}</div>
                <button onClick={handleReset} className="mt-3 rounded-lg bg-secondary px-3 py-1.5 hover:bg-muted">
                  Thử lại
                </button>
              </div>
            )}

            {/* Success Actions */}
            {stage === "done" && (
              <div className="space-y-2">
                <div className="text-xs font-semibold text-emerald-600 dark:text-emerald-400">Dịch xong!</div>
                <div className="grid grid-cols-2 gap-2">
                  {outputFiles.mono && (
                    <a
                      href={`/api/download/${taskId}/mono`}
                      download
                      className="flex items-center justify-center gap-1.5 rounded-lg bg-secondary py-2 text-xs font-medium hover:bg-muted"
                    >
                      Tải bản đơn ngữ
                    </a>
                  )}
                  {outputFiles.dual && (
                    <a
                      href={`/api/download/${taskId}/dual`}
                      download
                      className="flex items-center justify-center gap-1.5 rounded-lg bg-gradient-accent py-2 text-xs font-medium text-white hover:opacity-90"
                    >
                      Tải bản song ngữ
                    </a>
                  )}
                </div>
                <button onClick={handleReset} className="mt-2 w-full text-center text-xs text-muted-foreground hover:text-foreground">
                  Dịch file khác
                </button>
              </div>
            )}
          </div>
        )}

        {/* Right Side: Translation pipeline progress indicator */}
        <div className="flex flex-col justify-between">
          <div>
            <div className="mb-3 flex items-center gap-2">
              <div className="grid h-8 w-8 place-items-center rounded-lg bg-secondary">
                <FileText className="h-4 w-4" />
              </div>
              <div className="min-w-0">
                <div className="truncate text-sm font-medium">{file ? file.name : "Chưa chọn file"}</div>
                <div className="text-[11px] text-muted-foreground">
                  {file ? `${formatSize(file.size)} · ${langIn.toUpperCase()} → ${langOut.toUpperCase()}` : "Vui lòng tải tài liệu lên để bắt đầu"}
                </div>
              </div>
            </div>

            <div className="space-y-2.5">
              <PipelineRow label="Tải lên" done={stage !== "idle" && stage !== "uploading"} active={stage === "uploading"} />
              <PipelineRow label="Phân tích AI" active={stage === "parsing"} done={stage === "translating" || stage === "exporting" || stage === "done"} />
              <PipelineRow label="Dịch" active={stage === "translating"} done={stage === "exporting" || stage === "done"} />
              <PipelineRow label="Xuất & đóng gói" active={stage === "exporting"} done={stage === "done"} />
            </div>
          </div>

          <div className="mt-5">
            <div className="mb-1.5 flex items-center justify-between text-[11px]">
              <span className="text-muted-foreground">
                {stage === "idle" && !file ? "Sẵn sàng" : stage === "idle" ? "Chờ bắt đầu" : stage === "done" ? "Hoàn tất" : stage === "error" ? "Thất bại" : `Đang xử lý… ${Math.round(progress)}%`}
              </span>
              <span className="text-muted-foreground">
                {stage === "done" ? "100%" : `${Math.round(progress)}%`}
              </span>
            </div>
            <div className="h-1.5 overflow-hidden rounded-full bg-secondary">
              <motion.div
                animate={{ width: `${progress}%` }}
                transition={{ ease: "linear" }}
                className="h-full rounded-full bg-gradient-accent"
              />
            </div>
          </div>
        </div>

      </div>
    </motion.div>
  );
}


function PipelineRow({ label, active, done }: { label: string; active?: boolean; done?: boolean }) {
  return (
    <div className="flex items-center gap-2.5 text-xs">
      <div
        className={`grid h-5 w-5 place-items-center rounded-full transition ${
          done ? "bg-emerald-500/15 text-emerald-600 dark:text-emerald-400" : active ? "bg-secondary text-foreground" : "bg-muted text-muted-foreground"
        }`}
      >
        {done ? <Check className="h-3 w-3" strokeWidth={3} /> : active ? <motion.div className="h-1.5 w-1.5 rounded-full bg-gradient-accent" animate={{ opacity: [0.4, 1, 0.4] }} transition={{ duration: 1.2, repeat: Infinity }} /> : <Clock className="h-3 w-3" />}
      </div>
      <span className={done ? "text-foreground" : active ? "text-foreground" : "text-muted-foreground"}>{label}</span>
    </div>
  );
}

function RecentDocs({ tasks }: { tasks: Task[] }) {
  return (
    <motion.div
      initial={{ opacity: 0, y: 12 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ delay: 0.1, duration: 0.5 }}
      className="rounded-3xl border border-border bg-card"
    >
      <div className="flex items-center justify-between border-b border-border px-5 py-4">
        <div className="text-sm font-semibold">Tài liệu gần đây</div>
      </div>
      {tasks.length === 0 ? (
        <div className="px-5 py-10 text-center text-xs text-muted-foreground">Chưa có tài liệu nào được dịch.</div>
      ) : (
        <ul className="divide-y divide-border">
          {tasks.map((d) => (
            <li key={d.id} className="group flex items-center gap-3 px-5 py-3.5 transition hover:bg-secondary/40">
              <div className="grid h-9 w-9 place-items-center rounded-lg bg-secondary">
                <FileText className="h-4 w-4 text-muted-foreground" />
              </div>
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm font-medium">{d.file_name}</div>
                <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
                  <span>{d.lang_in.toUpperCase()} → {d.lang_out.toUpperCase()}</span>
                  <span className="text-muted-foreground/40">·</span>
                  <span>{formatSize(d.size_bytes || 0)}</span>
                  <span className="text-muted-foreground/40">·</span>
                  <span>{timeAgo(d.created_at)}</span>
                </div>
              </div>
              {d.status === "done" && (
                <div className="hidden items-center gap-1.5 rounded-full bg-emerald-500/10 px-2 py-0.5 text-[10px] font-medium text-emerald-600 dark:text-emerald-400 sm:flex">
                  <Check className="h-3 w-3" strokeWidth={3} />
                  Xong
                </div>
              )}
              {d.status === "processing" && (
                <div className="hidden items-center gap-1.5 rounded-full bg-secondary px-2 py-0.5 text-[10px] font-medium text-muted-foreground sm:flex">
                  Đang xử lý
                </div>
              )}
              {d.status === "error" && (
                <div className="hidden items-center gap-1.5 rounded-full bg-red-500/10 px-2 py-0.5 text-[10px] font-medium text-red-600 dark:text-red-400 sm:flex">
                  Lỗi
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </motion.div>
  );
}

function PreviewPanel() {
  return (
    <motion.div
      initial={{ opacity: 0, y: 12 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ delay: 0.15, duration: 0.5 }}
      className="overflow-hidden rounded-3xl border border-border bg-card"
    >
      <div className="flex items-center justify-between border-b border-border px-5 py-4">
        <div className="flex items-center gap-2 text-sm font-semibold">
          <ArrowLeftRight className="h-4 w-4 text-muted-foreground" />
          Xem trước
        </div>
        <div className="flex gap-1 rounded-full bg-muted p-0.5 text-[10px]">
          <button className="rounded-full bg-card px-2.5 py-1 font-medium shadow-sm">Bản gốc</button>
          <button className="rounded-full px-2.5 py-1 text-muted-foreground">Bản dịch</button>
        </div>
      </div>
      <div className="grid grid-cols-2 gap-px bg-border">
        <MiniDoc lang="EN" />
        <MiniDoc lang="VI" accent />
      </div>
    </motion.div>
  );
}

function MiniDoc({ lang, accent }: { lang: string; accent?: boolean }) {
  return (
    <div className="relative bg-card p-5">
      <div className={`mb-3 inline-block rounded-full px-2 py-0.5 text-[10px] font-medium ${accent ? "bg-gradient-accent text-white" : "bg-secondary text-muted-foreground"}`}>
        {lang}
      </div>
      <div className="space-y-2">
        <div className="h-3 w-3/4 rounded bg-muted" />
        <div className="h-2 w-1/2 rounded bg-muted" />
        <div className="mt-4 space-y-1.5">
          <div className="h-2 rounded bg-muted" />
          <div className="h-2 rounded bg-muted" />
          <div className="h-2 w-5/6 rounded bg-muted" />
        </div>
        <div className="mt-4 h-16 rounded-lg bg-secondary">
          <div className="h-full w-full animate-shimmer rounded-lg" />
        </div>
        <div className="mt-2 space-y-1.5">
          <div className="h-2 rounded bg-muted" />
          <div className="h-2 w-4/5 rounded bg-muted" />
        </div>
      </div>
    </div>
  );
}
