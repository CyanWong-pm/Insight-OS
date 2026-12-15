import {
  useState,
  useEffect,
  useCallback,
  useRef,
  createContext,
  useContext,
  lazy,
  Suspense,
} from "react";
import type { ReactNode, FormEvent } from "react";
import {
  Link,
  Route,
  Routes,
  useLocation,
  useNavigate,
  useSearchParams,
} from "react-router-dom";
import {
  ArrowLeft,
  ArrowRight,
  BookOpen,
  Check,
  ChevronDown,
  ChevronRight,
  Circle,
  Clock3,
  ExternalLink,
  FileText,
  FolderOpen,
  Inbox,
  LoaderCircle,
  LayoutGrid,
  SquarePen,
  SlidersHorizontal,
  Link2,
  MessageSquare,
  PencilLine,
  RefreshCw,
  Search,
  Settings as SettingsIcon,
  Sparkles,
  X,
  Undo2,
  CircleAlert,
  Bookmark,
  Ban,
  CheckCheck,
} from "lucide-react";
import { api, send, date, active, dailyWritingPhases, jobLabel, safeUrl, sourceDate } from "./api";
import type {
  Bootstrap,
  Candidate,
  Job,
  DraftSummary,
  Settings,
  Platform,
} from "./types";
import {
  SourceCoverage,
  SignalSummary,
  sourceLabel,
  sourceEventLabel,
} from "./CandidateBrief";
import { productReadingCopy } from "./InsightBlocks";
import { ProductInsightView, insightJobText } from "./ProductInsightView";
import { TrendSettings } from "./TrendSettings";
import { dailyEntryPath, editorialLabels, productEditionPath } from "./productEditorial";
const Workbench = lazy(() =>
  import("./Workbench").then((module) => ({ default: module.Workbench })),
);
const XSearch = lazy(() =>
  import("./XSearch").then((module) => ({ default: module.XSearch })),
);
const SocialSearch = lazy(() => import("./SocialSearch"));
const Works = lazy(() => import("./Works"));
const DailyBrief = lazy(() => import("./DailyBrief"));

type Toast = { message: string; undo?: () => void };
type AppContextValue = {
  data: Bootstrap;
  refresh: () => Promise<void>;
  notify: (message: string, undo?: () => void) => void;
  preferences: (patch: Record<string, unknown>) => void;
  startResearch: (
    candidate: Candidate,
    regenerate?: boolean,
    platform?: Platform,
    insightRevisionId?: string | null,
  ) => Promise<void>;
  selectCandidate: (candidate: Candidate) => Promise<boolean>;
  updateCandidate: (
    id: string,
    patch: Partial<Candidate>,
    undo?: boolean,
  ) => Promise<void>;
};
const AppContext = createContext<AppContextValue>(null!);
export const useApp = () => useContext(AppContext);
const initial: Bootstrap = {
  candidates: [],
  jobs: [],
  drafts: [],
  preferences: {},
  source_status: {},
  settings: {},
};
export function tabKeys(event: React.KeyboardEvent<HTMLElement>) {
  const buttons = Array.from(
    event.currentTarget.querySelectorAll<HTMLButtonElement>("button[role=tab]"),
  );
  const index = buttons.indexOf(document.activeElement as HTMLButtonElement);
  const direction =
    event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
  const target =
    event.key === "Home"
      ? 0
      : event.key === "End"
        ? buttons.length - 1
        : direction
          ? (index + direction + buttons.length) % buttons.length
          : -1;
  if (target >= 0 && buttons[target]) {
    event.preventDefault();
    buttons[target].focus();
    buttons[target].click();
  }
}
export function Button({
  children,
  kind = "",
  className = "",
  ...props
}: React.ButtonHTMLAttributes<HTMLButtonElement> & { kind?: string }) {
  return (
    <button className={`button ${kind} ${className}`} {...props}>
      {children}
    </button>
  );
}
export function Empty({
  icon,
  title,
  children,
  action,
}: {
  icon?: ReactNode;
  title: string;
  children?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="empty">
      <div className="empty-icon">{icon || <Inbox size={25} />}</div>
      <h2>{title}</h2>
      {children && <p>{children}</p>}
      {action}
    </div>
  );
}
export function ErrorLine({
  children,
  action,
}: {
  children: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="error-line" role="alert">
      <CircleAlert size={17} />
      <span>{children}</span>
      {action}
    </div>
  );
}
export function Status({
  status,
  children,
}: {
  status?: string;
  children: ReactNode;
}) {
  return <span className={`status ${status || ""}`}>{children}</span>;
}
export function Modal({
  title,
  children,
  onClose,
}: {
  title: string;
  children: ReactNode;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current;
    const before = document.activeElement as HTMLElement;
    dialog?.showModal();
    return () => {
      dialog?.close();
      before?.focus();
    };
  }, []);
  return (
    <dialog
      ref={ref}
      aria-label={title}
      className="dialog"
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
      onClick={(e) => {
        if (e.target === ref.current) onClose();
      }}
    >
      <div className="dialog-head">
        <h2>{title}</h2>
        <Button aria-label="关闭对话框" onClick={onClose}>
          <X size={18} />
        </Button>
      </div>
      {children}
    </dialog>
  );
}
function CreatorHeader({ section }: { section: string }) {
  const { data } = useApp();
  const navigate = useNavigate();
  const location = useLocation();
  const tools = useRef<HTMLDetailsElement>(null);
  const searchInput = useRef<HTMLInputElement>(null);
  const [searchOpen, setSearchOpen] = useState(false);
  const activeDraft =
    typeof data.preferences.active_draft_id === "string"
      ? data.preferences.active_draft_id
      : data.drafts[0]?.id;
  const secondary = [
    {
      to: "/today",
      key: "today",
      icon: <Inbox size={18} />,
      label: "今日产品",
      count: data.candidates.filter(
        (c) =>
          c.product_list_eligible !== false && c.current_batch !== false && !c.read && c.disposition === "inbox",
      ).length,
    },
    {
      to: data.selected_candidate
        ? `/workbench?candidate=${encodeURIComponent(data.selected_candidate.id)}&mode=learn`
        : activeDraft
          ? `/workbench/${activeDraft}`
          : "/workbench",
      key: "workbench",
      icon: <PencilLine size={18} />,
      label: "旧版工作台",
    },
    {
      to: "/library",
      key: "library",
      icon: <FolderOpen size={18} />,
      label: "资料库",
    },
    {
      to: "/x-search",
      key: "x-search",
      icon: <MessageSquare size={18} />,
      label: "X 动态",
    },
    { to: "/social-search", key: "social-search", icon: <Search size={18} />, label: "中文源搜索" },
    { to: "/settings", key: "settings", icon: <SettingsIcon size={18} />, label: "设置" },
  ];
  const current = secondary.find((item) => item.key === section);
  const inStudio = section === "works" || section === "workbench";

  useEffect(() => {
    if (tools.current) tools.current.open = false;
    setSearchOpen(false);
  }, [location]);
  useEffect(() => {
    if (searchOpen) searchInput.current?.focus();
  }, [searchOpen]);
  useEffect(() => {
    function dismiss(event: Event) {
      const menu = tools.current;
      if (menu?.open && !menu.contains(event.target as Node)) menu.open = false;
    }
    function shortcut(event: KeyboardEvent) {
      const menu = tools.current;
      if (event.key === "Escape" && menu?.open) {
        menu.open = false;
        menu.querySelector("summary")?.focus();
      }
      if (
        event.key !== "/" || event.defaultPrevented || event.isComposing ||
        event.ctrlKey || event.metaKey || event.altKey ||
        document.querySelector("dialog[open]") ||
        (event.target as HTMLElement)?.closest?.("input, textarea, select, [contenteditable], [role=textbox]")
      ) return;
      event.preventDefault();
      if (menu) menu.open = false;
      setSearchOpen(true);
    }
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("focusin", dismiss);
    document.addEventListener("keydown", shortcut);
    return () => {
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("focusin", dismiss);
      document.removeEventListener("keydown", shortcut);
    };
  }, []);
  return (
    <header className="creator-header">
      <div className="creator-mast">
        <Link className="brand" to="/daily" aria-label="Insight OS 首页">
          <span className="brand-symbol" aria-hidden="true"><span /><span /><span /></span>
          <span>Insight <strong>OS</strong></span>
        </Link>
        <nav aria-label="主导航" className="creator-primary">
          <Link to="/daily" aria-current={section === "daily" ? "page" : undefined}>
            <LayoutGrid size={18} aria-hidden />每日四榜
          </Link>
          <Link to="/works" aria-current={inStudio ? "page" : undefined}>
            <SquarePen size={18} aria-hidden />创作台
          </Link>
        </nav>
        <div className="creator-tools">
          <button
            className="creator-search"
            aria-label="搜索资料库"
            aria-keyshortcuts="/"
            aria-haspopup="dialog"
            onClick={() => setSearchOpen(true)}
          >
            <Search size={18} aria-hidden /><span>搜索产品、稿件</span><kbd>/</kbd>
          </button>
          <details ref={tools}>
            <summary aria-label="更多工具" title="更多工具" className={current ? "selected" : ""}>
              <SlidersHorizontal size={20} aria-hidden />
            </summary>
            <nav aria-label="更多工具">
              {secondary.map((item) => (
                <Link
                  key={item.key}
                  to={item.to}
                  className="nav-item"
                  aria-current={current === item ? "page" : undefined}
                >
                  {item.icon}
                  <span>{item.label}</span>
                  {!!item.count && <span className="nav-count">{item.count}</span>}
                </Link>
              ))}
            </nav>
          </details>
        </div>
      </div>
      {searchOpen && (
        <Modal title="搜索资料库" onClose={() => setSearchOpen(false)}>
          <form
            className="creator-query"
            onSubmit={(event) => {
              event.preventDefault();
              const query = new FormData(event.currentTarget).get("query");
              navigate(`/library?q=${encodeURIComponent(String(query || "").trim())}`);
            }}
          >
            <input
              ref={searchInput}
              type="search"
              name="query"
              aria-label="搜索产品、稿件或备注"
              placeholder="产品、稿件标题或备注"
              defaultValue={section === "library" ? new URLSearchParams(location.search).get("q") || "" : ""}
            />
            <Button kind="primary" type="submit">搜索</Button>
          </form>
        </Modal>
      )}
    </header>
  );
}

export function App() {
  const [data, setData] = useState<Bootstrap>(initial),
    [loaded, setLoaded] = useState(false),
    [error, setError] = useState(""),
    [toast, setToast] = useState<Toast | null>(null);
  const location = useLocation(),
    navigate = useNavigate(),
    [collecting, setCollecting] = useState(false);
  const refresh = useCallback(async () => {
    try {
      const next = await api<Bootstrap>("/bootstrap");
      setData(next);
      setLoaded(true);
      setError("");
    } catch (e) {
      setError((e as Error).message);
      setLoaded(true);
    }
  }, []);
  useEffect(() => {
    void refresh();
  }, [refresh]);
  useEffect(() => {
    const id = window.setInterval(
      () => void refresh(),
      data.jobs.some((j) => active(j.status)) ? 2500 : 20000,
    );
    return () => clearInterval(id);
  }, [refresh, data.jobs]);
  useEffect(() => {
    if (!toast) return;
    const id = setTimeout(() => setToast(null), toast.undo ? 12000 : 6000);
    return () => clearTimeout(id);
  }, [toast]);
  const notify = useCallback(
    (message: string, undo?: () => void) => setToast({ message, undo }),
    [],
  );
  const preferences = useCallback(
    (patch: Record<string, unknown>) => {
      setData((d) => ({ ...d, preferences: { ...d.preferences, ...patch } }));
      void send<Record<string, unknown>>("/preferences", "PATCH", patch).catch(
        (e) => notify(`界面偏好未保存：${e.message}`),
      );
    },
    [notify],
  );
  const updateCandidate = useCallback(
    async (id: string, patch: Partial<Candidate>, withUndo = false) => {
      const before = data.candidates.find((c) => c.id === id);
      try {
        const updated = await send<Candidate>(
          `/candidates/${id}`,
          "PATCH",
          patch,
        );
        setData((d) => ({
          ...d,
          candidates: d.candidates.map((c) => (c.id === id ? updated : c)),
        }));
        if (withUndo && before) {
          const old = Object.fromEntries(
            Object.keys(patch).map((key) => [
              key,
              before[key as keyof Candidate],
            ]),
          );
          notify(
            patch.disposition === "later"
              ? "已放入稍后再看"
              : patch.disposition === "ignored"
                ? "已忽略这个产品"
                : patch.note !== undefined
                  ? "备注已保存"
                  : patch.read !== undefined
                    ? patch.read
                      ? "已标为已读"
                      : "已标为未读"
                    : "已更新",
            () => void updateCandidate(id, old),
          );
        }
      } catch (e) {
        notify((e as Error).message);
        throw e;
      }
    },
    [data.candidates, notify],
  );
  const selectCandidate = useCallback(
    async (candidate: Candidate) => {
      try {
        const selected = await send<Candidate>(
          `/candidates/${candidate.id}/select`,
          "POST",
        );
        setData((current) => ({
          ...current,
          selected_candidate: selected,
          candidates: current.candidates.map((item) =>
            item.id === selected.id ? selected : { ...item, selected: false },
          ),
        }));
        await refresh();
        preferences({ active_candidate_id: selected.id });
        const currentParams = new URLSearchParams(location.search);
        const insightId = currentParams.get("candidate") === selected.id ? currentParams.get("insight") : null;
        navigate(`/workbench?candidate=${selected.id}&mode=learn${insightId ? `&insight=${encodeURIComponent(insightId)}` : ""}`);
        return true;
      } catch (error) {
        notify((error as Error).message);
        return false;
      }
    },
    [refresh, preferences, navigate, notify, location.search],
  );
  const starting = useRef(new Set<string>());
  const startResearch = useCallback(
    async (
      candidate: Candidate,
      regenerate = false,
      platform: Platform = "wechat",
      insightRevisionId?: string | null,
    ) => {
      const key = `${candidate.id}:${platform}`;
      if (starting.current.has(key)) return;
      starting.current.add(key);
      try {
        const job = await send<Job>(
          `/candidates/${candidate.id}/research`,
          "POST",
          { regenerate, platform, insight_revision_id: insightRevisionId, request_key: crypto.randomUUID() },
        );
        await refresh();
        preferences({
          active_candidate_id: candidate.id,
          active_job_id: job.id,
        });
        navigate(
          job.result?.draft_id
            ? `/workbench/${job.result.draft_id}?mode=research`
            : `/workbench?job=${job.id}`,
        );
      } catch (e) {
        notify((e as Error).message);
      } finally {
        starting.current.delete(key);
      }
    },
    [refresh, preferences, navigate, notify],
  );
  async function collect() {
    setCollecting(true);
    try {
      await send<Job>("/collect", "POST", { days: 2 });
      await refresh();
      notify("采集已开始，现有候选会继续保留。");
    } catch (e) {
      notify((e as Error).message);
    } finally {
      setCollecting(false);
    }
  }
  const collectingJob = data.jobs.find((job) => job.kind === "collect" && active(job.status));
  const route = location.pathname.split("/")[1];
  const section = ["works", "workbench", "today", "library", "x-search", "social-search", "settings"].includes(route)
    ? route : "daily";
  return (
    <AppContext.Provider
      value={{
        data,
        refresh,
        notify,
        preferences,
        startResearch,
        selectCandidate,
        updateCandidate,
      }}
    >
      <div className="app-shell">
        <CreatorHeader section={section} />
        <main className="main-shell">
          {error && (
            <div className="connection-banner">
              <ErrorLine
                action={
                  <Button onClick={() => void refresh()}>重新连接</Button>
                }
              >
                {error}
              </ErrorLine>
            </div>
          )}
          {section === "daily" ? (
            <Suspense fallback={<Empty title="正在打开日报" />}><DailyBrief /></Suspense>
          ) : !loaded ? (
            <Empty
              icon={<LoaderCircle className="spin" />}
              title="正在打开工作空间"
            />
          ) : section === "works" ? (
            <Suspense fallback={<Empty title="正在打开创作台" />}>
              <Routes>
                <Route path="/works" element={<Works />} />
                <Route path="/works/:workId" element={<Works />} />
                <Route path="*" element={<Empty title="找不到指定作品" />} />
              </Routes>
            </Suspense>
          ) : section === "today" ? (
            <Today
              collecting={collecting || !!collectingJob}
              onCollect={() => void collect()}
            />
          ) : section === "workbench" ? (
            <Suspense
              fallback={
                <Empty
                  icon={<LoaderCircle className="spin" />}
                  title="正在打开创作工作台"
                />
              }
            >
              <Workbench />
            </Suspense>
          ) : section === "library" ? (
            <Library />
          ) : section === "social-search" ? (
            <Suspense fallback={<Empty title="正在打开中文源搜索" />}><SocialSearch /></Suspense>
          ) : section === "x-search" ? (
            <Suspense fallback={<Empty title="正在打开 X 动态" />}>
              <XSearch />
            </Suspense>
          ) : (
            <SettingsPage />
          )}
        </main>
        {toast && (
          <div className="toast" role="status">
            <Check size={16} />
            <span>{toast.message}</span>
            {toast.undo && (
              <button
                onClick={() => {
                  toast.undo?.();
                  setToast(null);
                }}
              >
                <Undo2 size={14} />
                撤销
              </button>
            )}
            <button
              className="toast-close"
              aria-label="关闭提示"
              onClick={() => setToast(null)}
            >
              <X size={15} />
            </button>
          </div>
        )}
      </div>
    </AppContext.Provider>
  );
}

function Today({
  collecting,
  onCollect,
}: {
  collecting: boolean;
  onCollect: () => void;
}) {
  const { data, preferences, updateCandidate, selectCandidate, notify } =
      useApp(),
    navigate = useNavigate(),
    [params, setParams] = useSearchParams();
  const [query, setQuery] = useState(""),
    [filter, setFilter] = useState(
      String(data.preferences.candidate_filter || "inbox"),
    ),
    [note, setNote] = useState(""),
    [noteBusy, setNoteBusy] = useState(false),
    [noteError, setNoteError] = useState(""),
    [website, setWebsite] = useState(""),
    [sourceUrls, setSourceUrls] = useState(""),
    [sourceBusy, setSourceBusy] = useState(false),
    [sourceError, setSourceError] = useState(""),
    [selecting, setSelecting] = useState(false);
  const products = data.candidates.filter(c => c.product_list_eligible !== false);
  const requestedId = params.get("candidate"),
    requested = data.candidates.find((item) => item.id === requestedId),
    candidate = requestedId !== null
      ? products.find((item) => item.id === requestedId)
      : products.find((item) => item.id === data.preferences.active_candidate_id) ||
        products.find((item) => item.current_batch !== false && recommended(item)) ||
        products.find((item) => item.current_batch !== false),
    [mobileDetail, setMobileDetail] = useState(requestedId !== null);
  useEffect(() => setMobileDetail(requestedId !== null), [requestedId]);
  const listRef = useRef<HTMLDivElement>(null);
  const scrollRef = useRef(Number(data.preferences.candidate_scroll || 0));
  const scrollTimer = useRef<ReturnType<typeof setTimeout> | undefined>(
    undefined,
  );
  function recommended(c: Candidate) {
    return data.product_editions?.[c.id]?.leader_selected ?? c.recommended;
  }
  useEffect(() => {
    if (data.preferences.candidate_scroll_filter === filter && listRef.current)
      listRef.current.scrollTop = scrollRef.current;
    return () => {
      if (scrollTimer.current) clearTimeout(scrollTimer.current);
    };
  }, []);
  function rememberScroll() {
    scrollRef.current = listRef.current?.scrollTop || 0;
    if (scrollTimer.current) clearTimeout(scrollTimer.current);
    scrollTimer.current = setTimeout(
      () =>
        preferences({
          candidate_scroll: Math.round(scrollRef.current),
          candidate_scroll_filter: filter,
        }),
      400,
    );
  }
  function returnToList() {
    setMobileDetail(false);
    requestAnimationFrame(() =>
      listRef.current
        ?.querySelector<HTMLButtonElement>(".candidate-row.active")
        ?.focus(),
    );
  }
  const candidates = products.filter(
    (c) =>
      (!["inbox", "recommended", "unread"].includes(filter) ||
        c.current_batch !== false) &&
      (filter === "all" ||
        (filter === "recommended" && recommended(c)) ||
        (filter === "unread" && !c.read && c.disposition === "inbox") ||
        c.disposition === filter) &&
      (c.name + " " + c.tagline).toLowerCase().includes(query.toLowerCase()),
  );
  async function saveSources() {
    if (!candidate) return;
    setSourceBusy(true);
    setSourceError("");
    try {
      await updateCandidate(candidate.id, {
        website,
        source_urls: sourceUrls
          .split(/\n/)
          .map((s) => s.trim())
          .filter(Boolean),
      });
      notify("产品材料已更新，可返回研究任务重试");
    } catch (e) {
      setSourceError((e as Error).message);
    } finally {
      setSourceBusy(false);
    }
  }
  const collectJob = data.jobs.find((j) => j.kind === "collect"),
    lastSuccess = products.reduce(
      (latest, c) => (c.collected_at > latest ? c.collected_at : latest),
      "",
    );
  useEffect(() => {
    setNote(candidate?.note || "");
    setNoteError("");
    setWebsite(candidate?.website || "");
    setSourceUrls((candidate?.source_urls || []).join("\n"));
    setSourceError("");
  }, [
    candidate?.id,
    candidate?.note,
    candidate?.website,
    candidate?.source_urls?.join(","),
  ]);
  function choose(c: Candidate) {
    if (
      candidate &&
      note !== candidate.note &&
      !window.confirm("备注尚未保存。放弃备注并切换产品？")
    )
      return;
    preferences({ active_candidate_id: c.id });
    if (!c.read) void updateCandidate(c.id, { read: true }).catch(() => {});
    const edition = data.product_editions?.[c.id];
    if (edition) navigate(productEditionPath(edition));
    else {
      setParams({ candidate: c.id });
      setMobileDetail(true);
    }
  }
  function setView(value: string) {
    setFilter(value);
    preferences({ candidate_filter: value });
  }
  async function selectProduct() {
    if (!candidate) return;
    setSelecting(true);
    try {
      if (note !== candidate.note)
        await updateCandidate(candidate.id, { note }, true);
      await selectCandidate(candidate);
    } catch (error) {
      setNoteError((error as Error).message);
    } finally {
      setSelecting(false);
    }
  }
  async function saveNote() {
    if (!candidate || note === candidate.note) return;
    setNoteBusy(true);
    try {
      await updateCandidate(candidate.id, { note }, true);
      setNoteError("");
    } catch (e) {
      setNoteError((e as Error).message);
    } finally {
      setNoteBusy(false);
    }
  }
  return (
    <div
      className={`today-layout ${mobileDetail && (candidate || requestedId !== null) ? "mobile-detail" : ""}`}
    >
      <section className="candidate-pane" aria-label="产品候选列表">
        <div className="pane-heading">
          <div>
            <h1>
              今日产品
              <span>
                {
                  products.filter((c) => c.current_batch !== false)
                    .length
                }
              </span>
            </h1>
            <p>
              {lastSuccess
                ? `最近更新 ${date(lastSuccess)}`
                : "从真实来源开始今天的观察"}
            </p>
          </div>
          <Button
            kind="icon"
            title="采集最新产品"
            aria-label="采集最新产品"
            disabled={collecting}
            onClick={onCollect}
          >
            <RefreshCw size={17} className={collecting ? "spin" : ""} />
          </Button>
        </div>
        <SourceCoverage status={data.source_status} />
        <div className="filter-row">
          <label className="select-wrap">
            <span className="sr-only">候选筛选</span>
            <select value={filter} onChange={(e) => setView(e.target.value)}>
              <option value="inbox">待处理</option>
              <option value="recommended">系统推荐</option>
              <option value="unread">未读</option>
              <option value="later">稍后再看</option>
              <option value="ignored">已忽略</option>
              <option value="all">全部产品</option>
            </select>
            <ChevronDown size={13} />
          </label>
          <span>{candidates.length} 个候选</span>
        </div>
        <label className="list-search">
          <Search size={15} />
          <input
            placeholder="在候选中查找"
            aria-label="在候选中查找"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </label>
        <div className="candidate-list" ref={listRef} onScroll={rememberScroll}>
          {candidates.map((c) => {
            const edition = data.product_editions?.[c.id];
            return (
            <button
              key={c.id}
              className={`candidate-row ${candidate?.id === c.id ? "active" : ""}`}
              onClick={() => choose(c)}
            >
              <div className="candidate-title">
                <span className={`product-avatar tone-${c.name.length % 4}`}>
                  {c.name.slice(0, 1).toUpperCase()}
                </span>
                <strong>{c.name}</strong>
                {!c.read && <span className="unread-dot" title="未读" />}
              </div>
              <p>{edition ? (edition.intro || c.tagline || c.description) : (productReadingCopy(c.insight_summary?.summary_zh) || productReadingCopy(c.insight_summary?.summary)) || (c.latest_insight_revision_id ? c.insight_summary?.title || "介绍已准备，可打开阅读" : "正在整理公开资料")}</p>
              <div className="candidate-insight-state">{edition ? (editorialLabels[edition.state] || edition.state) : c.insight_summary ? (c.insight_summary.reading_status === "ready" ? c.insight_summary.media_status === "pending" ? "介绍可读，图片准备中" : "介绍可阅读" : "可阅读，资料有缺口") : insightJobText(data.jobs.find(j => j.kind === "product_insight" && j.candidate_id === c.id))} · 采集 {date(c.collected_at)}</div>
              <SignalSummary candidate={c} compact />
              <div className="candidate-meta">
                <span>{sourceLabel(c.source)}</span>
                {(c.source === "hackernews" || c.source === "github") && (
                  <span>{sourceEventLabel(c.source_event_type)}</span>
                )}
                <span>{c.source_date?.slice(5, 10)}</span>
                {c.selected ? (
                  <span className="chosen-label">
                    <Check size={11} />
                    本人选题
                  </span>
                ) : recommended(c) ? (
                  <span className="recommend-label">
                    <Sparkles size={11} />
                    {edition ? "追加调研" : "系统推荐"}
                  </span>
                ) : c.disposition === "later" ? (
                  <span>稍后再看</span>
                ) : null}
              </div>
            </button>
          );})}
          {!candidates.length && (
            <div className="small-empty">
              <Inbox size={22} />
              <p>
                {query
                  ? "没有匹配的候选"
                  : products.length
                    ? "这个视图里还没有产品"
                    : "尚未采集产品"}
              </p>
              {!products.length && (
                <Button
                  kind="primary"
                  disabled={collecting}
                  onClick={onCollect}
                >
                  {collecting ? "正在采集…" : "采集最新产品"}
                </Button>
              )}
            </div>
          )}
        </div>
        <div className="list-footer">
          <span
            className={`connection-dot ${collectJob?.status === "failed" ? "bad" : ""}`}
          />
          {collecting
            ? "正在更新，现有内容保留"
            : collectJob?.status === "failed"
              ? "上次采集失败，可重试"
              : "以来源原文为研究起点"}
        </div>
      </section>
      <section className="candidate-detail">
        {requestedId !== null && !candidate ? (
          <Empty
            icon={<BookOpen size={28} />}
            title={requested ? requested.name : "找不到指定条目"}
            action={<Button onClick={() => navigate("/library")}>返回资料库</Button>}
          >
            {requested ? <>
              <span>已归档 · 只读</span><br />
              {requested.tagline || requested.description}<br />
              {requested.note && <>{requested.note}<br /></>}
              {safeUrl(requested.url || requested.website) && (
                <a href={safeUrl(requested.url || requested.website)} target="_blank" rel="noopener noreferrer">
                  查看原始来源
                </a>
              )}
            </> : "这条资料可能已移除。请返回资料库选择其他条目。"}
          </Empty>
        ) : candidate ? (
          <>
            <div className="detail-toolbar">
              <Button className="mobile-back" onClick={returnToList}>
                <ArrowLeft size={16} />
                候选列表
              </Button>
              <span className="detail-position">
                {sourceLabel(candidate.source)}
                {(candidate.source === "hackernews" ||
                  candidate.source === "github") && (
                  <> · {sourceEventLabel(candidate.source_event_type)}</>
                )}
                <span> / </span>
                {sourceDate(candidate.source_date)}
              </span>
              <div className="toolbar-right">
                <Button
                  kind="primary"
                  disabled={selecting}
                  onClick={() => void selectProduct()}
                >
                  {selecting ? (
                    <LoaderCircle size={14} className="spin" />
                  ) : (
                    <Check size={14} />
                  )}{" "}
                  {candidate.selected ? "进入产品工作台" : "选这个产品"}
                </Button>
                <Button
                  title={candidate.read ? "标为未读" : "标为已读"}
                  onClick={() =>
                    void updateCandidate(
                      candidate.id,
                      {
                        read: !candidate.read,
                      },
                      true,
                    ).catch(() => {})
                  }
                >
                  {candidate.read ? (
                    <CheckCheck size={16} />
                  ) : (
                    <Circle size={16} />
                  )}
                  <span>{candidate.read ? "已读" : "未读"}</span>
                </Button>
                <Button
                  kind={candidate.disposition === "later" ? "soft" : ""}
                  title="稍后再看"
                  onClick={() =>
                    void updateCandidate(
                      candidate.id,
                      {
                        disposition:
                          candidate.disposition === "later" ? "inbox" : "later",
                      },
                      true,
                    ).catch(() => {})
                  }
                >
                  <Bookmark size={16} />
                  <span>稍后</span>
                </Button>
                <Button
                  title="忽略产品"
                  onClick={() =>
                    void updateCandidate(
                      candidate.id,
                      {
                        disposition:
                          candidate.disposition === "ignored"
                            ? "inbox"
                            : "ignored",
                      },
                      true,
                    ).catch(() => {})
                  }
                >
                  <Ban size={16} />
                  <span>
                    {candidate.disposition === "ignored" ? "恢复" : "忽略"}
                  </span>
                </Button>
              </div>
            </div>
            <article className="product-reading">
              <div className="product-identity">
                <span
                  className={`product-avatar large tone-${candidate.name.length % 4}`}
                >
                  {candidate.name.slice(0, 1).toUpperCase()}
                </span>
                <div>
                  <div className="identity-badges">
                    {candidate.current_batch === false && (
                      <Status status="amber">
                        {candidate.stale ? "上次成功资料" : "历史候选"}
                      </Status>
                    )}
                    {recommended(candidate) && (
                      <Status status="blue">
                        <Sparkles size={12} />
                        {data.product_editions?.[candidate.id] ? "追加调研" : "系统推荐"}
                      </Status>
                    )}
                    {candidate.selected && (
                      <Status status="green">
                        <Check size={12} />
                        本人已选题
                      </Status>
                    )}
                  </div>
                  <h1>{candidate.name}</h1>
                </div>
              </div>
              <div className="product-links">
                {safeUrl(candidate.website) && (
                  <a
                    href={safeUrl(candidate.website)}
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    访问产品官网
                    <ExternalLink size={13} />
                  </a>
                )}
                {safeUrl(candidate.url) && (
                  <a
                    href={safeUrl(candidate.url)}
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    查看来源
                    <ExternalLink size={13} />
                  </a>
                )}
              </div>
              <div className="reading-rule" />
              <ProductInsightView key={candidate.id} candidateId={candidate.id} />
              <details className="material-details">
                <summary>
                  <Link2 size={14} />
                  修正官网或补充研究材料
                </summary>
                <p>
                  官网跳转不可读时，可填写准确官网，以及公开的文档、定价页或产品介绍；保存后重试研究。
                </p>
                <label>
                  产品官网
                  <input
                    type="url"
                    value={website}
                    onChange={(e) => setWebsite(e.target.value)}
                    placeholder="https://…"
                  />
                </label>
                <label>
                  补充来源（最多 5 条，每行一条）
                  <textarea
                    rows={3}
                    value={sourceUrls}
                    onChange={(e) => setSourceUrls(e.target.value)}
                    placeholder="https://…/docs"
                  />
                </label>
                {sourceError && <ErrorLine>{sourceError}</ErrorLine>}
                <Button
                  kind="soft"
                  disabled={sourceBusy}
                  onClick={() => void saveSources()}
                >
                  {sourceBusy ? "保存中…" : "保存研究材料"}
                </Button>
              </details>
              <section className="note-section">
                <label htmlFor="candidate-note">
                  <PencilLine size={15} />
                  我的选题备注
                </label>
                <textarea
                  id="candidate-note"
                  value={note}
                  placeholder="记下你想追问的问题、读者和写作角度…"
                  rows={3}
                  onChange={(e) => setNote(e.target.value)}
                />
                <div className="note-footer">
                  <span>
                    {noteBusy
                      ? "保存中…"
                      : note === candidate.note
                        ? "备注与产品一起保留"
                        : "有未保存的备注"}
                  </span>
                  <Button
                    disabled={noteBusy || note === candidate.note}
                    onClick={() => void saveNote()}
                  >
                    保存备注
                  </Button>
                </div>
                {noteError && <ErrorLine>{noteError}</ErrorLine>}
              </section>
              <div className="research-cta selection-cta">
                <div>
                  <strong>
                    {candidate.selected
                      ? "已选定这个产品"
                      : "先选定今天想深入的产品"}
                  </strong>
                  <p>选定只保存你的决定，接着选择先学习、公众号或小红书。</p>
                </div>
                <Button
                  kind="primary"
                  disabled={selecting}
                  onClick={() => void selectProduct()}
                >
                  {selecting ? (
                    <LoaderCircle size={16} className="spin" />
                  ) : (
                    <Check size={16} />
                  )}{" "}
                  {candidate.selected ? "进入所选产品" : "确认选题，选择下一步"}
                  <ArrowRight size={15} />
                </Button>
              </div>
            </article>
          </>
        ) : (
          <Empty
            icon={<BookOpen size={28} />}
            title={
              products.length
                ? "选一个产品，开始今天的观察"
                : "今天的观察从这里开始"
            }
            action={
              !products.length ? (
                <Button
                  kind="primary"
                  onClick={onCollect}
                  disabled={collecting}
                >
                  <RefreshCw size={16} className={collecting ? "spin" : ""} />
                  {collecting ? "采集中…" : "采集最新产品"}
                </Button>
              ) : undefined
            }
          >
            比较候选、记录问题，再明确选择一个值得研究的题。
          </Empty>
        )}
        {collectJob &&
          (active(collectJob.status) || collectJob.status === "failed") && (
            <div className="collect-status">
              <JobPanel job={collectJob} compact />
            </div>
          )}
      </section>
    </div>
  );
}

export function JobPanel({
  job,
  compact = false,
}: {
  job: Job;
  compact?: boolean;
}) {
  const { refresh, notify } = useApp(),
    [busy, setBusy] = useState(false),
    navigate = useNavigate();
  const origin = job.options?.daily_origin;
  async function action(name: string) {
    setBusy(true);
    try {
      await send<Job>(`/jobs/${job.id}/${name}`, "POST");
      await refresh();
    } catch (e) {
      notify((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className={`job-panel ${compact ? "compact" : ""}`}>
      <div className="job-heading">
        {active(job.status) ? (
          <LoaderCircle size={18} className="spin" />
        ) : job.status === "failed" ? (
          <CircleAlert size={18} />
        ) : job.status === "cancelled" ? (
          <Ban size={18} />
        ) : (
          <Check size={18} />
        )}
        <strong>
          {job.kind === "collect"
            ? "产品采集"
            : job.kind === "translate_feedback"
              ? "评论翻译"
              : job.kind === "x_search"
                ? "X 动态搜索"
                : origin ? "公众号写作" : "产品研究"}
        </strong>
        <Status
          status={
            job.status === "failed"
              ? "red"
              : active(job.status)
                ? "blue"
                : job.status === "cancelled" ? undefined : "green"
          }
        >
          {job.kind === "collect" && active(job.status)
            ? "正在采集"
            : job.kind === "x_search" && active(job.status)
              ? "正在搜索"
              : origin && job.status === "running"
                ? "进行中"
                : jobLabel(job.status)}
        </Status>
      </div>
      {job.message && job.message.trim() !== job.error?.trim() && (
        <p>{job.message}</p>
      )}
      {job.error && <ErrorLine>{job.error}</ErrorLine>}
      {!compact && (
        <details className="job-events">
          <summary>
            {job.kind === "x_search" ? "查看搜索过程" : origin ? "查看写作过程" : "查看研究过程"}{" "}
            <span>{job.events?.length || 0} 条记录</span>
          </summary>
          <ol>
            {job.events?.map((event, i) => (
              <li key={i}>
                <time>{date(event.at)}</time>
                <div>
                  <strong>{origin ? dailyWritingPhases[event.phase] || event.phase : event.phase}</strong>
                  <p>{event.message}</p>
                </div>
              </li>
            ))}
          </ol>
        </details>
      )}
      <div className="job-actions">
        {active(job.status) && (
          <Button disabled={busy} onClick={() => void action("cancel")}>
            取消任务
          </Button>
        )}
        {job.status === "failed" && (
          <Button onClick={() => navigate("/settings")}>检查连接设置</Button>
        )}
        {job.status === "failed" && origin && (
          <Button onClick={() => navigate(dailyEntryPath(origin.edition_date, origin.board, origin.item_id))}>
            查看日报条目
          </Button>
        )}
        {job.status === "failed" && !origin && job.candidate_id && (
          <Button
            onClick={() => navigate(`/today?candidate=${job.candidate_id}`)}
          >
            补充产品材料
          </Button>
        )}
        {(job.status === "failed" || job.status === "cancelled") &&
          job.kind !== "x_search" && (
            <Button
              kind="primary"
              disabled={busy}
              onClick={() => void action("retry")}
            >
              <RefreshCw size={14} />
              从已保存阶段重试
            </Button>
          )}
        {job.kind === "x_search" && (
          <Button
            onClick={() =>
              navigate(
                job.result?.search_id
                  ? `/x-search?id=${job.result.search_id}`
                  : `/x-search?job=${job.id}`,
              )
            }
          >
            打开 X 动态
            <ArrowRight size={14} />
          </Button>
        )}
        {job.result?.draft_id && (
          <Button
            kind="primary"
            onClick={() => navigate(`/workbench/${job.result!.draft_id}`)}
          >
            打开稿件
            <ArrowRight size={14} />
          </Button>
        )}
      </div>
    </div>
  );
}

function Library() {
  const { data, preferences } = useApp(),
    navigate = useNavigate(),
    [params, setParams] = useSearchParams(),
    [scope, setScope] = useState(
      String(data.preferences.library_filter || "all"),
    );
  const query = params.get("q") || "",
    matches = (s: string) => s.toLowerCase().includes(query.toLowerCase());
  const drafts = data.drafts.filter((d) =>
      matches(`${d.title} ${d.product_name}`),
    ),
    candidates = data.candidates.filter((c) =>
      matches(`${c.name} ${c.tagline} ${c.note}`),
    ),
    jobs = data.jobs.filter(
      (j) =>
        j.kind === "research" &&
        j.status !== "completed" &&
        matches(
          `${j.message} ${data.candidates.find((c) => c.id === j.candidate_id)?.name || ""}`,
        ),
    );
  return (
    <div className="library-page">
      <div className="page-heading">
        <div>
          <h1>资料库</h1>
          <p>找回研究、稿件，以及还想继续的问题。</p>
        </div>
      </div>
      <label className="library-search">
        <Search size={19} />
        <input
          aria-label="搜索资料库内容"
          value={query}
          onChange={(e) =>
            setParams(e.target.value ? { q: e.target.value } : {})
          }
          placeholder="搜索产品、稿件标题或备注"
        />
      </label>
      <div className="tab-bar library-tabs">
        {[
          ["all", "全部"],
          ["drafts", "稿件"],
          ["later", "稍后再看"],
          ["jobs", "未完成研究"],
        ].map(([v, l]) => (
          <button
            key={v}
            className={scope === v ? "active" : ""}
            onClick={() => {
              setScope(v);
              preferences({ library_filter: v });
            }}
          >
            {l}
          </button>
        ))}
      </div>
      <div className="library-content">
        {(scope === "all" || scope === "jobs") && jobs.length > 0 && (
          <section>
            <h2>
              继续未完成 <span>{jobs.length}</span>
            </h2>
            {jobs.map((j) => (
              <button
                className="library-row"
                key={j.id}
                onClick={() => navigate(`/workbench?job=${j.id}`)}
              >
                <div className="row-icon">
                  <Clock3 size={19} />
                </div>
                <div>
                  <strong>
                    {data.candidates.find((c) => c.id === j.candidate_id)
                      ?.name || "产品研究"}
                  </strong>
                  <p>{j.error || j.message}</p>
                </div>
                <Status status={j.status === "failed" ? "red" : "blue"}>
                  {jobLabel(j.status)}
                </Status>
                <ChevronRight size={16} />
              </button>
            ))}
          </section>
        )}
        {(scope === "all" || scope === "drafts") && (
          <section>
            <h2>
              我的稿件 <span>{drafts.length}</span>
            </h2>
            {drafts.map((d) => (
              <DraftRow
                key={d.id}
                draft={d}
                onClick={() => navigate(`/workbench/${d.id}`)}
              />
            ))}
            {!drafts.length && (
              <p className="section-empty">
                {query
                  ? "没有找到匹配稿件"
                  : "选一个产品完成研究后，稿件会保存在这里。"}
              </p>
            )}
          </section>
        )}
        {(scope === "all" || scope === "later") && (
          <section>
            <h2>
              {scope === "later" ? "稍后再看" : "产品线索"}
              <span>
                {
                  candidates.filter(
                    (c) => scope !== "later" || c.disposition === "later",
                  ).length
                }
              </span>
            </h2>
            {candidates
              .filter((c) => scope !== "later" || c.disposition === "later")
              .map((c) => (
                <button
                  className="library-row"
                  key={c.id}
                  onClick={() => navigate(`/today?candidate=${encodeURIComponent(c.id)}`)}
                >
                  <span className={`product-avatar tone-${c.name.length % 4}`}>
                    {c.name.slice(0, 1).toUpperCase()}
                  </span>
                  <div>
                    <strong>{c.name}</strong>
                    <p>{c.note || c.tagline}</p>
                  </div>
                  {c.disposition === "later" && <Status>稍后再看</Status>}
                  <ChevronRight size={16} />
                </button>
              ))}
            {!candidates.length && (
              <p className="section-empty">没有匹配的产品线索。</p>
            )}
          </section>
        )}
        {scope === "jobs" && !jobs.length && (
          <Empty icon={<CheckCheck />} title="没有未完成的研究">
            新的研究会从这里继续。
          </Empty>
        )}
      </div>
    </div>
  );
}
function DraftRow({
  draft,
  onClick,
}: {
  draft: DraftSummary;
  onClick: () => void;
}) {
  return (
    <button className="library-row" onClick={onClick}>
      <div className="row-icon">
        <FileText size={19} />
      </div>
      <div>
        <strong>{draft.title}</strong>
        <p>
          {draft.product_name} ·{" "}
          {draft.platform === "xiaohongshu" ? "小红书图文" : "公众号"}
          <span className="meta-separator" />
          更新于 {date(draft.updated_at)}
        </p>
      </div>
      <Status status={draft.review_status === "reviewed" ? "green" : "amber"}>
        {draft.review_status === "reviewed" ? "已审阅" : "待核对"}
      </Status>
      <span className="revision-label">v{draft.current_revision}</span>
      <ChevronRight size={16} />
    </button>
  );
}

function SettingsPage() {
  const { data, refresh, notify } = useApp(),
    [settings, setSettings] = useState<Settings>(data.settings),
    [form, setForm] = useState({
      producthunt_token: "",
      reddit_api_key: "",
      x_bearer_token: "",
      provider: data.settings.model?.provider || "minimax",
      model: data.settings.model?.model || "",
      api_key: "",
      reader: data.settings.reader || "",
      days: 2,
      direct: data.settings.direct ?? true,
    }),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  useEffect(() => {
    void api<Settings>("/settings")
      .then((s) => {
        setSettings(s);
        setForm((f) => ({
          ...f,
          provider: s.model?.provider || "minimax",
          model: s.model?.model || "",
          reader: s.reader || "",
          days: s.days || 2,
          direct: s.direct ?? true,
        }));
      })
      .catch((e) => setError(e.message));
  }, []);
  async function save(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const result = await send<Settings>("/settings", "PUT", form);
      setSettings(result);
      setForm((f) => ({
        ...f,
        producthunt_token: "",
        reddit_api_key: "",
        x_bearer_token: "",
        api_key: "",
      }));
      await refresh();
      notify("连接与偏好已保存");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="settings-page">
      <div className="page-heading">
        <div>
          <h1>设置</h1>
          <p>连接真实来源，为你的读者研究和写作。</p>
        </div>
      </div>
      <TrendSettings settings={settings} onSave={setSettings} />
      <form onSubmit={(e) => void save(e)}>
        <section className="settings-section">
          <div>
            <h2>产品来源</h2>
            <p>
              从 Product Hunt、Reddit、Hacker News 与 GitHub
              发现产品线索，分别保留覆盖情况、失败原因和采样时间。
            </p>
          </div>
          <div className="setting-fields">
            <div className="connection-card">
              <span className="producthunt-logo">P</span>
              <div>
                <strong>Product Hunt</strong>
                <p>
                  {settings.source?.configured
                    ? "凭据已配置"
                    : "尚未配置来源凭据"}
                </p>
              </div>
              <Status status={settings.source?.configured ? "green" : "amber"}>
                {settings.source?.configured ? "已配置" : "未配置"}
              </Status>
            </div>
            <label>
              Product Hunt Token
              <input
                type="password"
                autoComplete="new-password"
                value={form.producthunt_token}
                placeholder={
                  settings.source?.configured
                    ? "已配置，留空保留现有凭据"
                    : "输入 Product Hunt API Token"
                }
                onChange={(e) =>
                  setForm({ ...form, producthunt_token: e.target.value })
                }
              />
              <small>密钥只写入项目内配置，不在界面回显。</small>
            </label>
            <div className="connection-card">
              <MessageSquare size={22} />
              <div>
                <strong>Reddit</strong>
                <p>
                  {settings.sources?.reddit?.configured
                    ? "ScrapeCreators 凭据已配置，尚不代表连接成功"
                    : "未配置第三方服务；公开访问可能被拒绝"}
                </p>
              </div>
              <Status
                status={
                  settings.sources?.reddit?.configured ? "green" : "amber"
                }
              >
                {settings.sources?.reddit?.configured ? "已配置" : "未配置"}
              </Status>
            </div>
            <label>
              ScrapeCreators API Key（Reddit 数据服务，可选）
              <input
                type="password"
                autoComplete="new-password"
                value={form.reddit_api_key}
                placeholder={
                  settings.sources?.reddit?.configured
                    ? "已配置，留空保留现有密钥"
                    : "可选：输入 ScrapeCreators API Key"
                }
                onChange={(event) =>
                  setForm({ ...form, reddit_api_key: event.target.value })
                }
              />
              <small>
                这是第三方 ScrapeCreators 的密钥，不是 Reddit 官方 OAuth client
                ID 或 client secret。留空保留现有值；配置与实际连通分别判断。
              </small>
            </label>
            <p>
              Reddit 官方 Data API 需先申请并获批；当前应用尚未接入官方
              OAuth。公开接口的 403 不等于缺少第三方密钥。{" "}
              <a
                href="https://support.reddithelp.com/hc/en-us/articles/42728983564564-Responsible-Builder-Policy"
                target="_blank"
                rel="noopener noreferrer"
              >
                查看官方接入要求
              </a>
              {" · "}
              <a
                href="https://support.reddithelp.com/hc/en-us/requests/new?tf_42139884615700=api_request_type_developer_clone&ticket_form_id=14868593862164"
                target="_blank"
                rel="noopener noreferrer"
              >
                官方申请入口
              </a>
            </p>
            <div className="connection-card">
              <MessageSquare size={22} />
              <div>
                <strong>Hacker News</strong>
                <p>
                  通过公开接口读取近期 Show HN
                  帖子及可获取的讨论；无需在这里填写密钥。
                </p>
              </div>
              <Status status="blue">公开接口 · 免凭据</Status>
            </div>
            <div className="connection-card">
              <BookOpen size={22} />
              <div>
                <strong>GitHub</strong>
                <p>
                  通过公开接口读取近期仓库创建或版本发布；累计 Stars 和 Forks
                  不代表最近 48 小时增长。
                </p>
              </div>
              <Status status="blue">公开接口 · 免凭据</Status>
            </div>
            <p>
              公开接口也可能限流或失败。各来源是否取得资料，以下方最近一次采集记录为准。
            </p>
            <div className="source-window-setting">
              <span>早间候选窗口</span>
              <strong>最近 48 小时</strong>
              <small>
                今日产品采集固定使用这个窗口，来源失败与无结果分别记录。
              </small>
            </div>
            <SourceCoverage status={data.source_status} />
          </div>
        </section>
        <section className="settings-section">
          <div>
            <h2>X 动态搜索</h2>
            <p>独立按需搜索公开动态，不会把人物查询自动加入产品候选。</p>
          </div>
          <div className="setting-fields">
            <div className="connection-card">
              <MessageSquare size={22} />
              <div>
                <strong>X 官方 API</strong>
                <p>
                  {settings.sources?.x?.configured
                    ? "Bearer Token 已配置；额度、权限和实际可用性以搜索任务为准。"
                    : "尚未配置 Bearer Token，搜索保持关闭。"}
                </p>
              </div>
              <Status
                status={settings.sources?.x?.configured ? "blue" : "amber"}
              >
                {settings.sources?.x?.configured ? "已配置" : "未配置"}
              </Status>
            </div>
            <label>
              X 官方 API Bearer Token
              <input
                type="password"
                autoComplete="new-password"
                value={form.x_bearer_token}
                placeholder={
                  settings.sources?.x?.configured
                    ? "已配置，留空保留现有令牌"
                    : "输入 X 开发者应用的 Bearer Token"
                }
                onChange={(event) =>
                  setForm({ ...form, x_bearer_token: event.target.value })
                }
              />
              <small>
                不是 xAI / Grok API
                Key。令牌只写入项目配置，不回显；留空保留现有值。配置不代表权限、余额或连通性已验证。
              </small>
            </label>
            <p>
              每次手动搜索会调用 X 付费
              API，读取作者信息可能产生额外费用；中文翻译还可能产生模型调用费用。请先在{" "}
              <a
                href="https://console.x.com/"
                target="_blank"
                rel="noopener noreferrer"
              >
                X 官方开发者控制台
              </a>{" "}
              核对权限与余额。
            </p>
          </div>
        </section>
        <section className="settings-section">
          <div>
            <h2>研究模型</h2>
            <p>
              研究和生成使用当前配置的模型。已配置表示存在凭据；余额、权限与服务可用性以实际任务结果为准。
            </p>
          </div>
          <div className="setting-fields">
            <div className="connection-card">
              <Sparkles size={22} />
              <div>
                <strong>{settings.model?.provider === "local" ? "工作台模型" : settings.model?.provider || "研究模型"}</strong>
                <p>{settings.model?.provider === "local" ? "保留已保存的资料和服务密钥" : settings.model?.model || "尚未选择模型"}</p>
              </div>
              <Status status={settings.model?.configured ? "green" : "amber"}>
                {settings.model?.provider === "local" ? "已关闭" : settings.model?.configured ? "已配置" : "未配置"}
              </Status>
            </div>
            <label>
              模型服务
              <select
                value={form.provider}
                onChange={(e) =>
                  setForm({
                    ...form,
                    provider: e.target.value,
                    model: (
                      {
                        local: "",
                        minimax: "MiniMax-M3",
                        deepseek: "deepseek-flash",
                        openai: "gpt-5.4-nano",
                        gemini: "gemini-3.1-flash-lite",
                        xai: "grok-4-1-fast",
                        openrouter: "google/gemini-3.1-flash-lite-preview",
                      } as Record<string, string>
                    )[e.target.value],
                    api_key: "",
                  })
                }
              >
                <option value="minimax">MiniMax</option>
                <option value="deepseek">DeepSeek</option>
                <option value="openai">OpenAI</option>
                <option value="gemini">Google Gemini</option>
                <option value="xai">xAI</option>
                <option value="openrouter">OpenRouter</option>
                <option value="local">关闭远端模型</option>
              </select>
            </label>
            {form.provider === "local" && <p>保存后新任务将停用工作台模型与模型辅助搜索。公开来源采集仍会继续，独立 CLI 使用自己的配置。</p>}
            <label>
              模型名称
              <input
                value={form.model}
                disabled={form.provider === "local"}
                onChange={(e) => setForm({ ...form, model: e.target.value })}
                placeholder="输入已连接服务支持的模型"
              />
            </label>
            <label>
              API Key
              <input
                type="password"
                autoComplete="new-password"
                value={form.api_key}
                disabled={form.provider === "local"}
                placeholder={
                  settings.model?.configured
                    ? "已配置，留空保留现有密钥"
                    : "输入模型服务 API Key"
                }
                onChange={(e) => setForm({ ...form, api_key: e.target.value })}
              />
            </label>
          </div>
        </section>
        <section className="settings-section">
          <div>
            <h2>表达与工作空间</h2>
            <p>让每次研究都面向明确的读者。</p>
          </div>
          <div className="setting-fields">
            <label>
              默认读者
              <textarea
                rows={3}
                value={form.reader}
                onChange={(e) => setForm({ ...form, reader: e.target.value })}
                placeholder="AI 产品人、创业者和业务负责人"
              />
            </label>
            <label className="checkbox-label">
              <input
                type="checkbox"
                checked={form.direct}
                onChange={(e) => setForm({ ...form, direct: e.target.checked })}
              />
              当前应用直连网络
            </label>
            <div className="storage-note">
              <FolderOpen size={17} />
              <div>
                <strong>资料保存位置</strong>
                <p>{settings.data_dir || "当前项目 .insight/app"}</p>
                <small>
                  当前为本地工作台。手机远程访问需另行配置访问入口。
                </small>
              </div>
            </div>
          </div>
        </section>
        {error && <ErrorLine>{error}</ErrorLine>}
        <div className="settings-actions">
          <Button kind="primary" disabled={busy} type="submit">
            {busy ? (
              <LoaderCircle size={15} className="spin" />
            ) : (
              <Check size={15} />
            )}
            保存设置
          </Button>
        </div>
      </form>
    </div>
  );
}
