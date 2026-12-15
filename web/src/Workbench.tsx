import { useState, useEffect, useRef, useCallback } from "react";
import {
  useLocation,
  useNavigate,
  useSearchParams,
  useBlocker,
} from "react-router-dom";
import { useEditor, EditorContent } from "@tiptap/react";
import StarterKit from "@tiptap/starter-kit";
import { TableKit } from "@tiptap/extension-table";
import { Extension } from "@tiptap/core";
import {
  ArrowDownToLine,
  ArrowRight,
  Bold,
  BookOpen,
  Check,
  ChevronRight,
  CircleAlert,
  ExternalLink,
  FileText,
  History,
  Italic,
  Link2,
  List,
  ListOrdered,
  LoaderCircle,
  PanelRightClose,
  PanelRightOpen,
  PencilLine,
  Quote,
  RefreshCw,
  Save,
  Sparkles,
  X,
  Undo2,
  Redo2,
  Heading2,
} from "lucide-react";
import { api, send, date, active, dailyWritingPhases, safeUrl, ApiError } from "./api";
import type {
  Draft,
  Export,
  Revision,
  Source,
  Job,
  JobMaterials,
  Candidate,
  Platform,
} from "./types";
import {
  Button,
  Empty,
  ErrorLine,
  JobPanel,
  Modal,
  Status,
  useApp,
  tabKeys,
} from "./App";
import {
  ProductBriefSnapshot,
  sourceKind,
} from "./CandidateBrief";
import { ProductInsightView } from "./ProductInsightView";
import { productEditionPath, type ProductEditionRef } from "./productEditorial";
import { ImageNode } from "./ImageNode";
import { ContentQualityView } from "./ContentQualityView";
import { SocialCardPreview } from "./SocialCardPreview";

// Preserve generated section/source anchors through the official editor schema.
// Only a safe id is retained; arbitrary HTML attributes/events are never imported.
const safeDocumentId = (value: unknown) =>
  typeof value === "string" && /^[A-Za-z][A-Za-z0-9_-]{0,199}$/.test(value) ? value : null;
const DocumentAnchors = Extension.create({
  name: "documentAnchors",
  addGlobalAttributes() {
    return [{
      types: ["heading", "paragraph", "listItem", "horizontalRule", "blockquote", "codeBlock", "bulletList", "orderedList", "table", "tableRow", "tableCell", "tableHeader", "image"],
      attributes: {
        id: {
          default: null,
          keepOnSplit: false,
          parseHTML: (element: HTMLElement) => safeDocumentId(element.getAttribute("id")),
          renderHTML: (attributes: Record<string, unknown>) => {
            const id = safeDocumentId(attributes.id);
            return id ? { id } : {};
          },
        },
      },
    }];
  },
});

export function Workbench() {
  const { data, preferences, refresh } = useApp(),
    location = useLocation(),
    navigate = useNavigate(),
    [params] = useSearchParams();
  const [loadedJob, setLoadedJob] = useState<Job | null>(null);
  const [jobError, setJobError] = useState("");
  const openForWriting = params.get("mode") === "draft";
  const draftId = location.pathname.split("/")[2],
    jobId = params.get("job"),
    bootstrapJob = data.jobs.find((j) => j.id === jobId),
    job =
      loadedJob?.id === jobId &&
      (!bootstrapJob || loadedJob.updated_at >= bootstrapJob.updated_at)
        ? loadedJob
        : bootstrapJob,
    candidate = data.candidates.find((c) => c.id === job?.candidate_id),
    candidateId = params.get("candidate"),
    learningCandidate =
      data.candidates.find((item) => item.id === candidateId) ||
      (candidateId ? null : data.selected_candidate);
  const [draft, setDraft] = useState<Draft | null>(null),
    [loading, setLoading] = useState(false),
    [error, setError] = useState("");
  useEffect(() => {
    if (!jobId) {
      setLoadedJob(null);
      setJobError("");
      return;
    }
    let cancelled = false;
    const loadJob = async () => {
      try {
        const value = await api<Job>(`/jobs/${jobId}`);
        if (!cancelled) {
          setLoadedJob(value);
          setJobError("");
        }
      } catch (error) {
        if (!cancelled) setJobError((error as Error).message);
      }
    };
    void loadJob();
    const interval = setInterval(() => void loadJob(), 2500);
    return () => {
      cancelled = true;
      clearInterval(interval);
    };
  }, [jobId]);
  useEffect(() => {
    if (!draftId) {
      setDraft(null);
      setError("");
      setLoading(false);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError("");
    void api<Draft>(`/drafts/${draftId}`)
      .then((d) => {
        if (!cancelled) {
          setDraft(d);
          preferences({
            active_draft_id: d.id,
            active_candidate_id: d.candidate_id,
          });
        }
      })
      .catch((e) => {
        if (!cancelled) setError(e.message);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [draftId]);
  useEffect(() => {
    if (job?.result?.draft_id && job.status === "completed") {
      if (job.options?.work_id && bootstrapJob?.status !== "completed") void refresh();
      navigate(`/workbench/${job.result.draft_id}?mode=${openForWriting || job.options?.daily_origin ? "draft" : "research"}`, {
        replace: true,
      });
    }
  }, [job?.result?.draft_id, job?.status, job?.options?.daily_origin, job?.options?.work_id,
    bootstrapJob?.status, openForWriting, navigate, refresh]);
  useEffect(() => {
    if (!draftId && !jobId && !candidateId) {
      if (data.selected_candidate) {
        navigate(
          `/workbench?candidate=${data.selected_candidate.id}&mode=learn`,
          { replace: true },
        );
        return;
      }
      const remembered = String(data.preferences.active_draft_id || "");
      const chosen =
        data.drafts.find((d) => d.id === remembered) || data.drafts[0];
      if (chosen) navigate(`/workbench/${chosen.id}`, { replace: true });
      else {
        const ongoing = data.jobs.find(
          (j) => j.kind === "research" && active(j.status),
        );
        if (ongoing)
          navigate(`/workbench?job=${ongoing.id}`, { replace: true });
      }
    }
  }, [
    draftId,
    jobId,
    candidateId,
    data.selected_candidate,
    data.drafts,
    data.jobs,
    navigate,
  ]);
  if (loading)
    return (
      <Empty icon={<LoaderCircle className="spin" />} title="正在打开稿件" />
    );
  if (error)
    return (
      <Empty
        icon={<CircleAlert />}
        title="稿件暂时无法打开"
        action={
          <Button onClick={() => navigate("/library")}>返回资料库</Button>
        }
      >
        {error}
      </Empty>
    );
  if (draft && draft.id === draftId)
    return <DraftWorkspace key={draft.id} initialDraft={draft} />;
  if (!draftId && !jobId && learningCandidate)
    return <LearningWorkspace key={learningCandidate.id} candidate={learningCandidate} />;
  if (jobId && !job && !jobError)
    return (
      <Empty
        icon={<LoaderCircle className="spin" />}
        title="正在恢复研究任务"
      />
    );
  if (jobId && !job && jobError)
    return (
      <Empty
        icon={<CircleAlert />}
        title="无法打开研究任务"
        action={
          <Button onClick={() => navigate("/library")}>返回资料库</Button>
        }
      >
        {jobError}
      </Empty>
    );
  if (job) {
    const dailyOrigin = job.options?.daily_origin;
    const owner = job.options?.work_id;
    const title = dailyOrigin ? "公众号文章" : "研究任务";
    const heading = {
      queued: `${title}等待开始`,
      running: dailyOrigin ? "正在准备公众号文章" : "正在研究产品",
      failed: dailyOrigin ? "公众号文章生成失败" : "研究任务失败",
      cancelled: `${title}已取消`,
      completed: `${title}已完成`,
    }[job.status];
    const previousPhase = job.events?.at(-2)?.phase;
    const stoppedStage = dailyOrigin && previousPhase && dailyWritingPhases[previousPhase];
    const stopped = job.status === "failed" || job.status === "cancelled";
    return (
      <div className="research-page">
        <div className="page-heading">
          <div>
            <div className="eyebrow">
              <span className="product-avatar">
                {candidate?.name.slice(0, 1) || "P"}
              </span>
              {candidate?.name || (dailyOrigin ? "每日洞察" : "产品研究")}
              <ChevronRight size={14} />
              {job.options?.platform === "xiaohongshu" ? "小红书" : "公众号"}
            </div>
            <h1>{heading}</h1>
            {active(job.status) && <p>关闭页面后，任务仍会在本地后台运行。可从{job.options?.work_id ? "创作台" : "资料库"}查看进度。</p>}
            {owner && (
              <Button onClick={() => navigate("/works/" + encodeURIComponent(owner))}>返回作品</Button>
            )}
            {stopped && (
              <p>{stoppedStage && `任务停在「${stoppedStage}」。`}点击下方重试可从已保存阶段继续。</p>
            )}
          </div>
        </div>
        <div className="research-body">
          {jobError && <ErrorLine>{jobError}</ErrorLine>}
          <JobPanel job={job} />
          <PartialMaterials key={job.id} job={job} />
          {!dailyOrigin && active(job.status) && <div className="research-guidance">
            <BookOpen size={21} />
            <div>
              <h2>有依据，才形成观点</h2>
              <p>
                研究会读取可获取的产品材料，记录出处与观察边界；完成后在同一工作台打开研究底稿和可编辑的内容。
              </p>
            </div>
          </div>}
        </div>
      </div>
    );
  }
  return (
    <Empty
      icon={<PencilLine size={28} />}
      title="从一篇洞察开始创作"
      action={
        <Button kind="primary" onClick={() => navigate("/daily")}>
          去每日四榜
          <ArrowRight size={15} />
        </Button>
      }
    >
      阅读产品、技术项目、博客或论文后，在详情页点「开始创作」。
    </Empty>
  );
}

function LearningWorkspace({ candidate }: { candidate: Candidate }) {
  const { data, selectCandidate, startResearch } = useApp();
  const navigate = useNavigate();
  const [displayedInsightId, setDisplayedInsightId] = useState<string | null | undefined>(undefined);
  const [productEdition, setProductEdition] = useState<ProductEditionRef>();
  const [starting, setStarting] = useState<Platform | null>(null);
  const [mode, setMode] = useState<"learn" | "works">("learn");
  const drafts = data.drafts.filter(
    (draft) => draft.candidate_id === candidate.id,
  );
  const jobs = data.jobs.filter(
    (job) => job.candidate_id === candidate.id && job.kind === "research" && active(job.status),
  );
  async function generate(platform: Platform) {
    if (!candidate.selected || starting || displayedInsightId === undefined) return;
    if (platform === "wechat" && productEdition) {
      navigate(productEditionPath(productEdition));
      return;
    }
    setStarting(platform);
    try {
      await startResearch(candidate, false, platform, displayedInsightId);
    } finally {
      setStarting(null);
    }
  }
  return (
    <div className="learning-workspace">
      <div className="workbench-heading">
        <div className="workbench-object">
          <span className={`product-avatar tone-${candidate.name.length % 4}`}>
            {candidate.name.slice(0, 1).toUpperCase()}
          </span>
          <div>
            <strong>{candidate.name}</strong>
            <span>产品学习与创作</span>
          </div>
          <Status status={candidate.selected ? "green" : "amber"}>
            {candidate.selected ? "本人已选题" : "尚未选定"}
          </Status>
        </div>
        <Button onClick={() => navigate(`/today?candidate=${candidate.id}`)}>
          <ArrowRight size={14} />
          返回候选
        </Button>
      </div>
      {!candidate.selected ? (
        <div className="learning-select-first">
          <p>先明确选定这个产品，再选择学习或创作。选题不会创建生成任务。</p>
          <Button
            kind="primary"
            onClick={() => void selectCandidate(candidate)}
          >
            <Check size={15} />
            选这个产品
          </Button>
        </div>
      ) : (
        <div className="format-choices" aria-label="所选产品的下一步">
          <button
            className={mode === "learn" ? "active" : ""}
            onClick={() => setMode("learn")}
          >
            <BookOpen size={19} />
            <span>
              <strong>先学习</strong>
              <small>读懂产品、依据与商业化</small>
            </span>
            <Check size={14} />
          </button>
          <button
            onClick={() => void generate("wechat")}
            disabled={Boolean(starting) || displayedInsightId === undefined}
          >
            {starting === "wechat" ? (
              <LoaderCircle size={19} className="spin" />
            ) : (
              <PencilLine size={19} />
            )}
            <span>
              <strong>{productEdition ? "从产品日报创作" : "生成公众号"}</strong>
              <small>{productEdition ? "查看审稿进度并选择写作角色" : "研究后形成有论证的长文"}</small>
            </span>
            <ChevronRight size={15} />
          </button>
          <button
            onClick={() => void generate("xiaohongshu")}
            disabled={Boolean(starting) || displayedInsightId === undefined}
          >
            {starting === "xiaohongshu" ? (
              <LoaderCircle size={19} className="spin" />
            ) : (
              <FileText size={19} />
            )}
            <span>
              <strong>生成小红书</strong>
              <small>按内容组织逐页图文与短正文</small>
            </span>
            <ChevronRight size={15} />
          </button>
        </div>
      )}
      <div className="learning-tabs tab-bar">
        <button
          className={mode === "learn" ? "active" : ""}
          onClick={() => setMode("learn")}
        >
          产品洞察
        </button>
        <button
          className={mode === "works" ? "active" : ""}
          onClick={() => setMode("works")}
        >
          已有作品 <span>{drafts.length}</span>
        </button>
      </div>
      <div className="learning-scroll">
        {mode === "learn" ? (
          <article className="learning-document">
            <div className="learning-intro">
              <span className="status blue">所选产品</span>
              <h1>{candidate.name}</h1>
              <small>
                阅读当前产品洞察与来源；生成内容时会冻结正在阅读的介绍版本。
              </small>
            </div>
            <ProductInsightView candidateId={candidate.id} onDisplayedRevision={setDisplayedInsightId} onProductEdition={setProductEdition} />
          </article>
        ) : (
          <div className="learning-works">
            {jobs.map((job) => (
              <button
                className="library-row"
                key={job.id}
                onClick={() => navigate(`/workbench?job=${job.id}`)}
              >
                <LoaderCircle size={18} className="spin" />
                <div>
                  <strong>
                    {job.options?.platform === "xiaohongshu"
                      ? "小红书图文"
                      : "公众号"}{" "}
                    · 正在进行
                  </strong>
                  <p>{job.message}</p>
                </div>
                <ChevronRight size={16} />
              </button>
            ))}
            {drafts.map((draft) => (
              <button
                className="library-row"
                key={draft.id}
                onClick={() => navigate(`/workbench/${draft.id}`)}
              >
                <FileText size={19} />
                <div>
                  <strong>{draft.title}</strong>
                  <p>
                    {draft.platform === "xiaohongshu" ? "小红书图文" : "公众号"}{" "}
                    · v{draft.current_revision} · {date(draft.updated_at)}
                  </p>
                </div>
                <ChevronRight size={16} />
              </button>
            ))}
            {!drafts.length && !jobs.length && (
              <Empty icon={<FileText />} title="这个产品还没有作品">
                可以继续学习，或明确选择一种格式开始生成。
              </Empty>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

function PartialMaterials({ job }: { job: Job }) {
  const [materials, setMaterials] = useState<JobMaterials | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    setLoading(true);
    setError("");
    void api<JobMaterials>(`/jobs/${job.id}/materials`, {
      signal: controller.signal,
    })
      .then((value) => {
        if (!cancelled) setMaterials(value);
      })
      .catch((reason) => {
        if (!cancelled) setError((reason as Error).message);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [job.id, job.updated_at, retry]);
  const sources = materials?.sources || [];
  return (
    <section className="partial-materials" aria-label="已读取的公开资料">
      <div className="partial-materials-heading">
        <div>
          <h2>
            <BookOpen size={17} />
            已读取的公开资料 <span>{sources.length}</span>
          </h2>
          {job.options?.daily_origin?.approved_revision_id && (
            <p>本次写作采用已通过审稿的产品洞察。</p>
          )}
        </div>
        {loading && (
          <span className="materials-loading" role="status">
            <LoaderCircle size={13} className="spin" />
            更新中
          </span>
        )}
      </div>
      {error && (
        <ErrorLine
          action={
            <Button onClick={() => setRetry((value) => value + 1)}>
              重试读取材料
            </Button>
          }
        >
          {error}
        </ErrorLine>
      )}
      {sources.map((source, index) => (
        <div className="partial-source" key={source.id || source.url || index}>
          <div className="partial-source-heading">
            <span className="source-number">
              {source.id || `S${index + 1}`}
            </span>
            <div>
              <h3>{source.title || "来源页面"}</h3>
              <div className="partial-source-meta">
                <Status>{sourceKind(source.kind)}</Status>
                <time>{date(source.fetched_at, true)}</time>
              </div>
            </div>
            {safeUrl(source.url) && (
              <a
                href={safeUrl(source.url)}
                target="_blank"
                rel="noopener noreferrer"
              >
                原文
                <ExternalLink size={12} />
              </a>
            )}
          </div>
          <details className="partial-source-excerpt">
            <summary>展开已读取摘录</summary>
            <blockquote>
              {source.excerpt || "这条来源没有可展示的摘录，请打开原文核对。"}
            </blockquote>
          </details>
        </div>
      ))}
      {!sources.length && !error && (
        <p className="materials-empty">
          {loading
            ? "正在检查任务已保存的资料…"
            : active(job.status)
              ? "还没有已保存的可读资料。读取完成后会显示在这里。"
              : "这个任务尚未保存可读资料。"}
        </p>
      )}
      {Boolean(materials?.limitations?.length) && (
        <details className="partial-limitations">
          <summary>
            材料的观察范围与限制 <span>{materials!.limitations.length} 条</span>
          </summary>
          <ul>
            {materials!.limitations.map((limitation, index) => (
              <li key={index}>{limitation}</li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}

type SaveState = "saved" | "unsaved" | "saving" | "failed" | "conflict";
type LocalContent = { title: string; html: string };
function DraftWorkspace({ initialDraft }: { initialDraft: Draft }) {
  const navigate = useNavigate();
  const workId = initialDraft.research?.work_id;
  const { data, refresh, notify, preferences, startResearch } = useApp(),
    [params, setParams] = useSearchParams();
  const [draft, setDraft] = useState(initialDraft),
    [title, setTitle] = useState(initialDraft.title),
    [html, setHtml] = useState(initialDraft.body_html),
    [dirty, setDirty] = useState(false),
    [saveState, setSaveState] = useState<SaveState>("saved"),
    [saveError, setSaveError] = useState(""),
    [savedAt, setSavedAt] = useState(initialDraft.updated_at);
  const [drawer, setDrawer] = useState<
      "sources" | "versions" | "exports" | null
    >(null),
    [selectedSource, setSelectedSource] = useState(
      String(data.preferences.selected_source_id || ""),
    ),
    [previewRevision, setPreviewRevision] = useState(
      initialDraft.current_revision,
    ),
    [restoreRevision, setRestoreRevision] = useState<Revision | null>(null),
    [restoring, setRestoring] = useState(false),
    [regenerate, setRegenerate] = useState(false),
    [exporting, setExporting] = useState(false),
    [exportError, setExportError] = useState(""),
    [exports, setExports] = useState<Export[]>(initialDraft.exports || []);
  const requestedMode =
      params.get("mode") || String(data.preferences.editor_tab || "draft"),
    mode = [
      "research",
      "draft",
      "preview",
      "quality",
      ...(draft.content_plan ? ["plan"] : []),
    ].includes(requestedMode)
      ? requestedMode
      : "draft",
    revisionRef = useRef(initialDraft.current_revision),
    localRef = useRef<LocalContent>({
      title: initialDraft.title,
      html: initialDraft.body_html,
    }),
    savedRef = useRef<LocalContent>({ ...localRef.current }),
    dirtyRef = useRef(false),
    savingRef = useRef<Promise<boolean> | null>(null),
    timerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined),
    saveRef = useRef<(reviewed?: boolean) => Promise<boolean>>(
      async () => false,
    );
  const titleRef = useRef<HTMLTextAreaElement>(null);
  const drawerRef = useRef<HTMLElement>(null);
  const drawerOpener = useRef<HTMLElement | null>(null);
  const isXhs = draft.platform === "xiaohongshu";
  const candidate = data.candidates.find((c) => c.id === draft.candidate_id),
    displayedRevision = mode === "quality" || mode === "preview" ? previewRevision : draft.current_revision,
    version = draft.revisions.find((item) => item.revision === displayedRevision),
    historical = displayedRevision !== draft.current_revision,
    research = !version || version.research_unavailable ? undefined : version.research ?? draft.research,
    sources = research?.sources || [],
    reviewed = version?.review_status === "reviewed" && (historical || !dirty);
  const markChanged = useCallback((next: LocalContent) => {
    localRef.current = next;
    const changed =
      next.title !== savedRef.current.title ||
      next.html !== savedRef.current.html ||
      savingRef.current !== null;
    dirtyRef.current = changed;
    setDirty(changed);
    setSaveState(changed ? "unsaved" : "saved");
    setSaveError("");
  }, []);
  const editor = useEditor({
    extensions: [
      ImageNode,
      TableKit.configure({ table: { renderWrapper: true } }),
      DocumentAnchors,
      StarterKit.configure({
        link: {
          openOnClick: false,
          HTMLAttributes: { rel: "noopener noreferrer", target: "_blank" },
        },
      }),
    ],
    content: initialDraft.body_html,
    editorProps: {
      attributes: {
        "aria-label": isXhs ? "小红书图文正文" : "公众号稿件正文",
        class: "article-editor",
      },
      handleDOMEvents: {
        click: (_view, event) => {
          const a = (event.target as HTMLElement).closest("a");
          if (a) {
            event.preventDefault();
            setDrawer("sources");
            const href = a.getAttribute("href") || "";
            const id = href.startsWith("#")
              ? href.replace(/^#(?:source-)?/, "")
              : sources.find((s) => s.url === href)?.id;
            if (id) setSelectedSource(id);
            return true;
          }
          return false;
        },
      },
    },
    onUpdate: ({ editor: ed }) => {
      const next = ed.getHTML();
      setHtml(next);
      markChanged({ ...localRef.current, html: next });
    },
  });
  const setMode = (value: string) => {
    setParams({ mode: value });
    preferences({ editor_tab: value });
  };
  const replaceWithServer = useCallback(
    (next: Draft, savedFrom?: number) => {
      revisionRef.current = next.current_revision;
      localRef.current = { title: next.title, html: next.body_html };
      savedRef.current = { ...localRef.current };
      dirtyRef.current = false;
      setDirty(false);
      setDraft(next);
      setTitle(next.title);
      setHtml(next.body_html);
      setPreviewRevision((previous) => savedFrom === undefined || previous === savedFrom ? next.current_revision : previous);
      setSaveState("saved");
      setSaveError("");
      setSavedAt(next.updated_at);
      setExports(next.exports || []);
      editor?.commands.setContent(next.body_html, { emitUpdate: false });
    },
    [editor],
  );
  const save = useCallback(
    async (reviewed = false): Promise<boolean> => {
      if (reviewed && (historical || dirtyRef.current || savingRef.current || !draft.review_hash)) return false;
      if (savingRef.current) {
        const success = await savingRef.current;
        return success && (dirtyRef.current || reviewed)
          ? saveRef.current(reviewed)
          : success;
      }
      if (!dirtyRef.current && !reviewed) return true;
      if (timerRef.current) clearTimeout(timerRef.current);
      const snapshot = { ...localRef.current };
      const baseRevision = revisionRef.current;
      setSaveState("saving");
      setSaveError("");
      const promise = (async () => {
        try {
          const next = await send<Draft>(`/drafts/${initialDraft.id}`, "PUT", {
            base_revision: baseRevision,
            title: snapshot.title,
            body_html: snapshot.html,
            review_status: reviewed ? "reviewed" : "needs_review",
            review_hash: reviewed ? draft.review_hash : undefined,
          });
          if (
            localRef.current.title === snapshot.title &&
            localRef.current.html === snapshot.html
          ) {
            replaceWithServer(next, baseRevision);
          } else {
            revisionRef.current = next.current_revision;
            savedRef.current = { title: snapshot.title, html: snapshot.html };
            setDraft(next);
            setSavedAt(next.updated_at);
            setPreviewRevision((previous) => previous === baseRevision ? next.current_revision : previous);
            dirtyRef.current = true;
            setDirty(true);
            setSaveState("unsaved");
            timerRef.current = setTimeout(() => void saveRef.current(), 700);
          }
          void refresh();
          return true;
        } catch (e) {
          const err = e as ApiError;
          setSaveState(err.status === 409 ? "conflict" : "failed");
          setSaveError(err.message);
          setDirty(true);
          dirtyRef.current = true;
          return false;
        } finally {
          savingRef.current = null;
        }
      })();
      savingRef.current = promise;
      return promise;
    },
    [initialDraft.id, replaceWithServer, refresh, historical, draft.review_hash],
  );
  saveRef.current = save;
  useEffect(() => {
    if (!dirtyRef.current) return;
    if (timerRef.current) clearTimeout(timerRef.current);
    timerRef.current = setTimeout(() => void saveRef.current(), 1100);
    return () => {
      if (timerRef.current) clearTimeout(timerRef.current);
    };
  }, [title, html]);
  useEffect(() => {
    const warn = (event: BeforeUnloadEvent) => {
      if (dirtyRef.current) {
        event.preventDefault();
        event.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, []);
  useEffect(() => {
    function shortcut(e: KeyboardEvent) {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        void saveRef.current();
      }
    }
    window.addEventListener("keydown", shortcut);
    return () => window.removeEventListener("keydown", shortcut);
  }, []);
  const blocker = useBlocker(
    ({ currentLocation, nextLocation }) =>
      dirtyRef.current && currentLocation.pathname !== nextLocation.pathname,
  );
  useEffect(() => {
    const element = titleRef.current;
    if (element) {
      element.style.height = "auto";
      element.style.height = `${element.scrollHeight}px`;
    }
  }, [title, mode]);
  useEffect(() => {
    if (drawer) {
      drawerOpener.current = document.activeElement as HTMLElement;
      drawerRef.current?.focus();
    } else {
      drawerOpener.current?.focus();
      drawerOpener.current = null;
    }
  }, [Boolean(drawer)]);
  useEffect(() => {
    if (selectedSource) preferences({ selected_source_id: selectedSource });
  }, [selectedSource]);
  const wordCount = html
    .replace(/<[^>]*>/g, "")
    .replace(/&[^;]+;/g, " ")
    .replace(/\s/g, "").length;
  async function resolveConflict(keepMine: boolean) {
    try {
      const latest = await api<Draft>(`/drafts/${draft.id}`);
      if (keepMine) {
        revisionRef.current = latest.current_revision;
        setDraft(latest);
        setSaveError("");
        if (await save()) notify("已基于服务器最新版本保存你的修改");
      } else {
        replaceWithServer(latest);
        notify("已载入服务器版本");
      }
    } catch (e) {
      setSaveError((e as Error).message);
    }
  }
  async function restore() {
    if (!restoreRevision) return;
    setRestoring(true);
    try {
      if (dirtyRef.current && !(await save())) return;
      const next = await send<Draft>(`/drafts/${draft.id}/restore`, "POST", {
        revision: restoreRevision.revision,
        base_revision: revisionRef.current,
      });
      replaceWithServer(next);
      setRestoreRevision(null);
      notify(
        `已从 v${restoreRevision.revision} 恢复，保存为 v${next.current_revision}`,
      );
      await refresh();
    } catch (e) {
      notify((e as Error).message);
    } finally {
      setRestoring(false);
    }
  }
  async function exportDraft() {
    setExporting(true);
    setExportError("");
    try {
      if (!historical && dirtyRef.current && !(await save())) return;
      const version =
        historical ? previewRevision : revisionRef.current;
      const result = await send<Export>(`/drafts/${draft.id}/export`, "POST", {
        revision: version,
      });
      setExports((list) => [result, ...list.filter((e) => e.id !== result.id)]);
      setDrawer("exports");
      notify(`v${result.revision} 导出包已生成`);
    } catch (e) {
      setExportError((e as Error).message);
    } finally {
      setExporting(false);
    }
  }
  async function generateNew() {
    if (!candidate) return;
    if (dirtyRef.current && !(await save())) return;
    setRegenerate(false);
    await startResearch(candidate, true, draft.platform || "wechat",
      draft.research.product_insight_revision_id || draft.research.product_insight_snapshot?.id);
  }
  const saveText =
    saveState === "saved"
      ? `已保存 ${date(savedAt)}`
      : saveState === "saving"
        ? "正在保存…"
        : saveState === "failed"
          ? "保存失败，修改仍在当前页面"
          : saveState === "conflict"
            ? "版本冲突，修改已保留"
            : "有未保存修改";
  return (
    <div className={`workbench ${drawer ? "drawer-open" : ""}`}>
      <div className="workbench-heading">
        <div className="workbench-object">
          <span
            className={`product-avatar tone-${draft.product_name.length % 4}`}
          >
            {draft.product_name.slice(0, 1).toUpperCase()}
          </span>
          <div>
            <strong>{draft.product_name}</strong>
            <span>{isXhs ? "小红书图文稿" : "公众号稿件"}</span>
          </div>
          <ChevronRight size={15} />
          <Status status={reviewed ? "green" : "amber"}>
            {historical && `v${displayedRevision} · `}{reviewed ? "已审阅" : "待核对"}
          </Status>
        </div>
        <div className="workbench-actions">
          {workId ? (
            <Button onClick={() => navigate("/works/" + encodeURIComponent(workId))}>返回作品</Button>
          ) : <Button onClick={() => setRegenerate(true)} disabled={!candidate || historical}>
            <RefreshCw size={15} />
            <span>生成另一稿</span>
          </Button>}
          <Button
            kind="primary"
            onClick={() => void exportDraft()}
            disabled={exporting || saveState === "saving" || !research}
          >
            {exporting ? (
              <LoaderCircle size={15} className="spin" />
            ) : (
              <ArrowDownToLine size={15} />
            )}
            导出
          </Button>
        </div>
      </div>
      <div className="workbench-modebar">
        <div
          className="tab-bar"
          role="tablist"
          aria-label="工作模式"
          onKeyDown={tabKeys}
        >
          {[
            ["research", "研究", <BookOpen size={15} />],
            ...(draft.content_plan
              ? [["plan", "内容策划", <Sparkles size={15} />]]
              : []),
            ["draft", "稿件", <PencilLine size={15} />],
            ["quality", "内容核查", <Check size={15} />],
            [
              "preview",
              isXhs ? "图文预览" : "公众号预览",
              <FileText size={15} />,
            ],
          ].map(([value, label, icon]) => (
            <button
              key={String(value)}
              role="tab"
              aria-selected={mode === value}
              className={mode === value ? "active" : ""}
              onClick={() => setMode(String(value))}
            >
              {icon}
              {label}
            </button>
          ))}
        </div>
        <div className="modebar-right">
          <span className={`save-status ${saveState}`} aria-live="polite">
            {saveState === "saving" ? (
              <LoaderCircle size={13} className="spin" />
            ) : saveState === "saved" ? (
              <Check size={13} />
            ) : (
              <CircleAlert size={13} />
            )}
            <span>{saveText}</span>
          </span>
          <Button
            kind={drawer ? "soft" : ""}
            title="来源和版本"
            aria-label="打开来源和版本面板"
            onClick={() => setDrawer(drawer ? null : "sources")}
          >
            {drawer ? (
              <PanelRightClose size={17} />
            ) : (
              <PanelRightOpen size={17} />
            )}
          </Button>
        </div>
      </div>
      {(saveState === "failed" || saveState === "conflict") && (
        <div className="save-error">
          <ErrorLine
            action={
              <Button
                onClick={() => void save()}
                disabled={saveState === "conflict"}
              >
                重试保存
              </Button>
            }
          >
            {saveError}
          </ErrorLine>
          {saveState === "conflict" && (
            <div className="conflict-actions">
              <span>服务器已有更新，选择如何继续：</span>
              <Button onClick={() => void resolveConflict(true)}>
                保留我的修改，基于新版重试
              </Button>
              <Button
                onClick={() => {
                  if (
                    window.confirm(
                      "载入服务器版本会放弃当前未保存的修改，是否继续？",
                    )
                  )
                    void resolveConflict(false);
                }}
              >
                载入服务器版本
              </Button>
            </div>
          )}
        </div>
      )}
      {exportError && (
        <ErrorLine
          action={<Button onClick={() => void exportDraft()}>重试导出</Button>}
        >
          {exportError}
        </ErrorLine>
      )}
      <div className="workbench-body">
        <div className="document-area">
          {mode === "draft" ? (
            <>
              <div className="editor-toolbar" aria-label="正文格式工具">
                <Tool
                  label="撤销"
                  onClick={() => editor?.chain().focus().undo().run()}
                  disabled={!editor?.can().undo()}
                >
                  <Undo2 size={16} />
                </Tool>
                <Tool
                  label="重做"
                  onClick={() => editor?.chain().focus().redo().run()}
                  disabled={!editor?.can().redo()}
                >
                  <Redo2 size={16} />
                </Tool>
                <span className="tool-divider" />
                <Tool
                  label="二级标题"
                  pressed={editor?.isActive("heading", { level: 2 })}
                  onClick={() =>
                    editor?.chain().focus().toggleHeading({ level: 2 }).run()
                  }
                >
                  <Heading2 size={18} />
                </Tool>
                <Tool
                  label="粗体"
                  pressed={editor?.isActive("bold")}
                  onClick={() => editor?.chain().focus().toggleBold().run()}
                >
                  <Bold size={16} />
                </Tool>
                <Tool
                  label="斜体"
                  pressed={editor?.isActive("italic")}
                  onClick={() => editor?.chain().focus().toggleItalic().run()}
                >
                  <Italic size={16} />
                </Tool>
                <Tool
                  label="引用"
                  pressed={editor?.isActive("blockquote")}
                  onClick={() =>
                    editor?.chain().focus().toggleBlockquote().run()
                  }
                >
                  <Quote size={16} />
                </Tool>
                <span className="tool-divider" />
                <Tool
                  label="无序列表"
                  pressed={editor?.isActive("bulletList")}
                  onClick={() =>
                    editor?.chain().focus().toggleBulletList().run()
                  }
                >
                  <List size={17} />
                </Tool>
                <Tool
                  label="有序列表"
                  pressed={editor?.isActive("orderedList")}
                  onClick={() =>
                    editor?.chain().focus().toggleOrderedList().run()
                  }
                >
                  <ListOrdered size={17} />
                </Tool>
                <Tool label="查看引用来源" onClick={() => setDrawer("sources")}>
                  <Link2 size={16} />
                </Tool>
                <div className="toolbar-spacer" />
                <Button
                  onClick={() => void save()}
                  disabled={!dirty || saveState === "saving"}
                  title="保存稿件（⌘/Ctrl+S）"
                >
                  <Save size={14} />
                  <span>保存</span>
                </Button>
              </div>
              {isXhs && (
                <XhsOutline
                  html={html}
                  onPage={(index) => {
                    const headings = editor?.view.dom.querySelectorAll("h2");
                    headings?.[index]?.scrollIntoView({
                      block: "start",
                      behavior: "smooth",
                    });
                  }}
                />
              )}
              <div className="document-scroll">
                <div className="document-paper">
                  <div className="document-kicker">
                    <span>{isXhs ? "小红书逐页图文草稿" : "公众号草稿"}</span>
                    <span>v{draft.current_revision}</span>
                  </div>
                  <textarea
                    className="title-editor"
                    ref={titleRef}
                    rows={2}
                    aria-label="稿件标题"
                    value={title}
                    onChange={(e) => {
                      setTitle(e.target.value);
                      markChanged({
                        ...localRef.current,
                        title: e.target.value,
                      });
                    }}
                  />
                  <div className="document-byline">
                    {draft.product_name}
                    <span className="meta-separator" />
                    {isXhs
                      ? "按二级标题分隔页面；文字修改、恢复与导出始终对应同一版本"
                      : "修改后请核对事实与引用"}
                  </div>
                  <EditorContent editor={editor} />
                  <div className="document-end">稿件结束</div>
                </div>
              </div>
            </>
          ) : mode === "research" ? (
            <div className="document-scroll">
              <article className="research-document">
                <div className="document-kicker">
                  <span>研究底稿</span>
                  <span>{draft.research.sources?.length || 0} 个来源</span>
                </div>
                <h1>{draft.product_name}：研究与判断</h1>
                {draft.research.summary && (
                  <p className="research-summary">{draft.research.summary}</p>
                )}
                {draft.research.angle && (
                  <section className="research-angle">
                    <Sparkles size={17} />
                    <div>
                      <strong>写作角度</strong>
                      <p>{draft.research.angle}</p>
                    </div>
                  </section>
                )}
                {draft.research.product_brief && (
                  <ProductBriefSnapshot brief={draft.research.product_brief} />
                )}
                <Markdown
                  text={draft.research.report_md}
                  onSource={(id) => {
                    setSelectedSource(id);
                    setDrawer("sources");
                  }}
                />
                {draft.research.limitations?.length > 0 && (
                  <section className="limitations">
                    <h2>
                      <CircleAlert size={18} />
                      依据与边界
                    </h2>
                    <ul>
                      {draft.research.limitations.map((l, i) => (
                        <li key={i}>{l}</li>
                      ))}
                    </ul>
                  </section>
                )}
                <div className="research-bottom">
                  <span>原始材料与出处已保留。</span>
                  <Button onClick={() => setMode("draft")}>
                    进入稿件
                    <PencilLine size={15} />
                  </Button>
                </div>
              </article>
            </div>
          ) : mode === "plan" ? (
            <ContentPlanView plan={draft.content_plan} />
          ) : mode === "quality" ? (
            <ContentQualityView key={displayedRevision} draft={draft} revision={previewRevision} dirty={dirty} sources={sources}
              onRevisionChange={setPreviewRevision} onSource={(id) => { setSelectedSource(id); setDrawer("sources"); }} />
          ) : (
            <div className="preview-area">
              <div className="preview-toolbar">
                <span>{isXhs ? "小红书图文预览" : "公众号排版预览"}</span>
                <label>
                  版本
                  <select
                    value={previewRevision}
                    onChange={(e) => setPreviewRevision(Number(e.target.value))}
                  >
                    {draft.revisions.map((r) => (
                      <option key={r.revision} value={r.revision}>
                        v{r.revision}
                        {r.revision === draft.current_revision ? " · 当前" : ""}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              {isXhs ? <SocialCardPreview
                title={`小红书图文预览 v${previewRevision}`}
                src={`/api/drafts/${draft.id}/preview?revision=${previewRevision}`}
              /> : <iframe
                title={`${isXhs ? "小红书图文" : "公众号"}预览 v${previewRevision}`}
                className={`article-preview ${isXhs ? "xhs-preview" : ""}`}
                sandbox=""
                src={`/api/drafts/${draft.id}/preview?revision=${previewRevision}`}
              />}
              <p className="preview-note">
                预览和导出均对应 v{previewRevision}。
                {dirty
                  ? "当前编辑尚未保存，预览仍显示服务器版本。"
                  : "导出后可继续到发布平台核对与排版。"}
              </p>
            </div>
          )}
        </div>
        {drawer && (
          <aside
            ref={drawerRef}
            tabIndex={-1}
            onKeyDown={(event) => {
              if (event.key === "Escape") setDrawer(null);
            }}
            className="reference-drawer"
            aria-label="来源和版本面板"
          >
            <div className="drawer-heading">
              <div className="tab-bar">
                <button
                  className={drawer === "sources" ? "active" : ""}
                  onClick={() => setDrawer("sources")}
                >
                  来源 <span>{sources.length}</span>
                </button>
                <button
                  className={drawer === "versions" ? "active" : ""}
                  onClick={() => setDrawer("versions")}
                >
                  版本
                </button>
                <button
                  className={drawer === "exports" ? "active" : ""}
                  onClick={() => setDrawer("exports")}
                >
                  导出
                </button>
              </div>
              <Button aria-label="关闭面板" onClick={() => setDrawer(null)}>
                <X size={17} />
              </Button>
            </div>
            <div className="drawer-content">
              {drawer === "sources" ? (
                <>
                  <div className="drawer-intro">
                    <h2>v{displayedRevision} 引用来源</h2>
                    <p>
                      来源原文、页面观察和推断需分别核对。点击稿件中的引用可在这里查阅。
                    </p>
                  </div>
                  {research?.approved_product && <details className="material-details">
                    <summary>写作采用的已审产品报告</summary>
                    <h3>{research.approved_product.title}</h3>
                    <p>冻结版本 <code>{research.approved_product.revision_id}</code></p>
                    {research.approved_product.sections.map((section,i) => <section key={i}>
                      <h4>{section.heading}</h4><p>{section.body}</p>
                    </section>)}
                    {research.approved_product.figures.map(figure => figure.url?.startsWith("/api/assets/") &&
                      <figure key={figure.url}><img src={figure.url} alt={figure.caption} loading="lazy" style={{maxWidth:"100%"}} /><figcaption>{figure.caption}</figcaption></figure>)}
                  </details>}
                  {sources.map((s, i) => (
                    <SourceItem
                      key={`${displayedRevision}:${s.id || i}`}
                      source={s}
                      index={i}
                      selected={
                        selectedSource === (s.id || `S${i + 1}`) ||
                        (!s.id && selectedSource === String(i + 1))
                      }
                      onClick={() => setSelectedSource(s.id)}
                    />
                  ))}
                  {!sources.length && (
                    <p className="section-empty">
                      {research ? "研究未返回可展示的来源，请检查研究底稿里的限制。" : "这版缺少可确认的历史资料，仍可预览正文。"}
                    </p>
                  )}
                  <div className="review-box">
                    <h3>
                      <Check size={16} />
                      交付前核对
                    </h3>
                    <p>
                      {historical ? "历史版本只读，切回当前版本再审阅。" : dirty ? "请等待保存完成，再核对这版内容。" : "请确认核心事实、来源日期、推断措辞和实际观察范围。"}
                    </p>
                    <Button
                      kind={reviewed ? "" : "primary"}
                      disabled={historical || dirty || !research || !draft.review_hash || saveState === "saving" || reviewed}
                      onClick={() => void save(true)}
                    >
                      {reviewed
                        ? "已标记审阅"
                        : "保存并标记已审阅"}
                    </Button>
                  </div>
                </>
              ) : drawer === "versions" ? (
                <>
                  <div className="drawer-intro">
                    <h2>每一次保存，都可回看</h2>
                    <p>恢复会另存一个新版本，之后的历史仍会保留。</p>
                  </div>
                  {[...draft.revisions]
                    .sort((a, b) => b.revision - a.revision)
                    .map((r) => (
                      <div className="version-item" key={r.revision}>
                        <div>
                          <strong>版本 {r.revision}</strong>
                          {r.revision === draft.current_revision && (
                            <Status status="blue">当前</Status>
                          )}
                          <time>{date(r.created_at)}</time>
                        </div>
                        <h3>{r.title}</h3>
                        <p>
                          {/^restored:\d+$/.test(r.reason)
                            ? `从 v${r.reason.split(":")[1]} 恢复`
                            : r.reason === "restore"
                            ? "从历史内容恢复"
                            : r.reason === "scientific_review"
                              ? "依论文原文和图表完成事实复核"
                            : r.review_status === "reviewed"
                              ? "已核对事实与引用"
                              : "保存稿件，待核对"}
                        </p>
                        <div>
                          <Button
                            onClick={() => {
                              setPreviewRevision(r.revision);
                              setMode("preview");
                            }}
                          >
                            查看此版
                          </Button>
                          {r.revision !== draft.current_revision && !r.research_unavailable && (
                            <Button onClick={() => setRestoreRevision(r)}>
                              恢复为新版本
                            </Button>
                          )}
                        </div>
                      </div>
                    ))}
                </>
              ) : (
                <>
                  <div className="drawer-intro">
                    <h2>导出记录</h2>
                    <p>文件对应明确的保存版本，导出不会公开发布。</p>
                  </div>
                  {exports.map((e) => (
                    <div className="export-item" key={e.id}>
                      <div>
                        <strong>v{e.revision} 发布包</strong>
                        <span>{date(e.created_at)}</span>
                      </div>
                      <ul>
                        {e.files.map((f) => (
                          <li key={f.url}>
                            <a href={f.url} download>
                              <FileText size={14} />
                              {f.name}
                              <ArrowDownToLine size={14} />
                            </a>
                          </li>
                        ))}
                      </ul>
                      <small>{e.path}</small>
                    </div>
                  ))}
                  {!exports.length && (
                    <p className="section-empty">
                      点击顶部导出，生成指定版本的文字、图文素材、研究材料与
                      ZIP。
                    </p>
                  )}
                </>
              )}
            </div>
          </aside>
        )}
      </div>
      <footer className="editor-footer">
        <span>
          {mode === "draft"
            ? `${wordCount.toLocaleString()} 字`
            : "研究与稿件保持同一产品对象"}
          <span className="meta-separator" />
          当前版本 v{draft.current_revision}
        </span>
        <button
          className="text-link"
          onClick={() => setDrawer(drawer === "versions" ? null : "versions")}
        >
          <History size={13} />
          查看版本历史
        </button>
      </footer>
      {blocker.state === "blocked" && (
        <Modal title="稿件还有未保存的修改" onClose={() => blocker.reset()}>
          <p>
            当前编辑仍保留在页面中。收到服务器保存确认后，才能在重新打开时恢复。
          </p>
          <div className="dialog-actions vertical">
            <Button
              kind="primary"
              disabled={saveState === "saving"}
              onClick={async () => {
                if (await save()) blocker.proceed();
              }}
            >
              <Save size={15} />
              重试保存后离开
            </Button>
            <Button onClick={() => blocker.reset()}>留在这里继续编辑</Button>
            <Button
              kind="danger"
              onClick={() => {
                dirtyRef.current = false;
                blocker.proceed();
              }}
            >
              放弃未保存修改并离开
            </Button>
          </div>
        </Modal>
      )}
      {restoreRevision && (
        <Modal
          title={`恢复版本 ${restoreRevision.revision}`}
          onClose={() => setRestoreRevision(null)}
        >
          <p>
            当前修改会先保存，再将这个版本的内容另存为一个新版本。历史版本不会被删除。
          </p>
          <div className="dialog-actions">
            <Button onClick={() => setRestoreRevision(null)}>取消</Button>
            <Button
              kind="primary"
              disabled={restoring}
              onClick={() => void restore()}
            >
              {restoring ? "正在恢复…" : "恢复为新版本"}
            </Button>
          </div>
        </Modal>
      )}
      {regenerate && (
        <Modal
          title="为这个产品生成另一稿"
          onClose={() => setRegenerate(false)}
        >
          <p>
            当前修改会先保存。新的研究任务会创建独立稿件，你可以从资料库继续打开原稿。
          </p>
          <div className="dialog-actions">
            <Button onClick={() => setRegenerate(false)}>取消</Button>
            <Button kind="primary" onClick={() => void generateNew()}>
              <Sparkles size={15} />
              保存并生成另一稿
            </Button>
          </div>
        </Modal>
      )}
    </div>
  );
}
function Tool({
  label,
  pressed,
  onClick,
  children,
  disabled,
}: {
  label: string;
  pressed?: boolean;
  onClick: () => void;
  children: React.ReactNode;
  disabled?: boolean;
}) {
  return (
    <button
      className={`tool ${pressed ? "active" : ""}`}
      title={label}
      aria-label={label}
      aria-pressed={pressed}
      disabled={disabled}
      onClick={onClick}
    >
      {children}
    </button>
  );
}
function ContentPlanView({ plan }: { plan?: Record<string, unknown> }) {
  const record = (value: unknown): Record<string, unknown> =>
    value && typeof value === "object" && !Array.isArray(value)
      ? (value as Record<string, unknown>)
      : {};
  const records = (value: unknown) =>
    Array.isArray(value) ? value.map(record) : [];
  const narrative = record(plan?.narrative);
  const alternatives = records(narrative.alternatives);
  const chosen = alternatives.find(
    (item) => item.id === narrative.chosen_angle_id,
  );
  const visuals = [
    ...records(plan?.visuals),
    ...(plan?.cover ? [record(plan.cover)] : []),
  ];
  const status: Record<string, string> = {
    planned: "仅有制作方案",
    pending_review: "待核对",
    ready: "素材就绪",
    omitted: "已省略",
    deferred: "待补素材",
    rendered: "图像已生成",
    failed: "制作失败",
  };
  const text = (value: unknown) => (typeof value === "string" ? value : "");
  return (
    <div className="document-scroll">
      <article className="research-document content-plan">
        <div className="document-kicker">
          <span>内容与视觉安排</span>
          <span>方案不等于素材已完成</span>
        </div>
        <h1>这一稿怎样讲清楚</h1>
        <p className="plan-scope">
          这里展示生成时保存的策划方案，后续改稿可能已改变结构。新增图片是否完成，以正文中实际存在的图像和导出资源为准。
        </p>
        {chosen && (
          <section className="research-angle">
            <Sparkles size={17} />
            <div>
              <strong>选择的叙事角度</strong>
              <p>{text(chosen.angle)}</p>
            </div>
          </section>
        )}
        {text(narrative.reason) && <p>{text(narrative.reason)}</p>}
        {Array.isArray(plan?.roles) && (
          <section>
            <h2>写作分工</h2>
            {text(plan?.author_role) && <p>本稿作者 · {text(plan?.author_role)}</p>}
            <p>{plan.roles.filter(role => typeof role === "string").join(" → ")}</p>
          </section>
        )}
        <section>
          <h2>文章结构</h2>
          {records(plan?.sections).map((section, index) => (
            <div className="plan-section" key={text(section.id) || index}>
              <h3>{text(section.title)}</h3>
              <p>{text(section.reader_question)}</p>
              {text(section.role) && <small>{text(section.role)}</small>}
            </div>
          ))}
        </section>
        {visuals.length > 0 && (
          <section>
            <h2>视觉决策</h2>
            {visuals.map((visual, index) => (
              <details key={text(visual.id) || index} className="plan-visual">
                <summary>
                  <span>
                    {visual.id === "cover"
                      ? "独立封面"
                      : text(visual.purpose) || "正文视觉"}
                  </span>
                  <Status
                    status={
                      visual.status === "ready" || visual.status === "rendered"
                        ? "green"
                        : "amber"
                    }
                  >
                    {status[text(visual.status)] || "待确认"}
                  </Status>
                </summary>
                <p>
                  {text(visual.source_brief) ||
                    text(visual.generation_brief) ||
                    "方案未保存具体制作说明。"}
                </p>
                {text(visual.fallback) && (
                  <p>备用处理：{text(visual.fallback)}</p>
                )}
              </details>
            ))}
          </section>
        )}
        {text(plan?.writer_brief) && (
          <section>
            <h2>写作提示</h2>
            <p>{text(plan?.writer_brief)}</p>
          </section>
        )}
        {Array.isArray(plan?.research_gaps) &&
          plan.research_gaps.length > 0 && (
            <section className="limitations">
              <h2>仍需补充的研究</h2>
              <ul>
                {records(plan.research_gaps).map((gap, index) => (
                  <li key={index}>
                    {text(gap.question)}
                    {text(gap.why_it_matters) &&
                      `：${text(gap.why_it_matters)}`}
                  </li>
                ))}
              </ul>
            </section>
          )}
      </article>
    </div>
  );
}

function XhsOutline({
  html,
  onPage,
}: {
  html: string;
  onPage: (index: number) => void;
}) {
  const parsed = new DOMParser().parseFromString(html, "text/html");
  const headings = Array.from(parsed.querySelectorAll("h2"));
  return (
    <nav className="xhs-page-outline" aria-label="图文页面">
      <span>逐页编辑</span>
      {headings.map((heading, index) => (
        <button
          key={index}
          onClick={() => onPage(index)}
          title={heading.textContent || undefined}
        >
          {index + 1}
          <span>{heading.textContent}</span>
        </button>
      ))}
      {!headings.length && (
        <small>用二级标题分隔图文页面。页面数量由内容决定。</small>
      )}
    </nav>
  );
}

function SourceItem({
  source,
  index,
  selected,
  onClick,
}: {
  source: Source;
  index: number;
  selected: boolean;
  onClick: () => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (selected)
      ref.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [selected]);
  const kind = sourceKind(source.kind);
  return (
    <div ref={ref} className={`source-item ${selected ? "selected" : ""}`}>
      <button className="source-title" onClick={onClick}>
        <span className="source-number">{source.id || `S${index + 1}`}</span>
        <strong>{source.title || "来源页面"}</strong>
      </button>
      <div className="source-kind">
        <Status>{kind}</Status>
        <time>{date(source.fetched_at)}</time>
      </div>
      <blockquote>{source.excerpt || "暂无摘录，请打开原文核对。"}</blockquote>
      {safeUrl(source.url) && (
        <a href={safeUrl(source.url)} target="_blank" rel="noopener noreferrer">
          查看原文
          <ExternalLink size={12} />
        </a>
      )}
    </div>
  );
}
function Markdown({
  text,
  onSource,
}: {
  text: string;
  onSource: (id: string) => void;
}) {
  const inline = (line: string) =>
    line
      .split(/(\[S?\d+\]|\*\*[^*]+\*\*|\[[^\]]+\]\(https?:\/\/[^)]+\))/g)
      .map((part, i) =>
        /^\[S?\d+\]$/.test(part) ? (
          <button
            key={i}
            className="citation"
            onClick={() => onSource(part.slice(1, -1))}
          >
            {part}
          </button>
        ) : part.startsWith("**") ? (
          <strong key={i}>{part.slice(2, -2)}</strong>
        ) : /^\[.+\]\(https?:/.test(part) ? (
          <a
            key={i}
            href={safeUrl(part.slice(part.indexOf("](") + 2, -1))}
            target="_blank"
            rel="noopener noreferrer"
          >
            {part.slice(1, part.indexOf("]("))}
            <ExternalLink size={11} />
          </a>
        ) : (
          part
        ),
      );
  return (
    <div className="markdown">
      {(text || "研究底稿暂无正文。请查看来源和依据边界。")
        .split(/\n\s*\n/)
        .map((block, i) => {
          if (/^#{1,4} /.test(block)) {
            const content = block.replace(/^#{1,4} /, "");
            return block.startsWith("# ") ? (
              <h2 key={i}>{inline(content)}</h2>
            ) : (
              <h3 key={i}>{inline(content)}</h3>
            );
          }
          if (block.split("\n").every((l) => /^[-*] /.test(l)))
            return (
              <ul key={i}>
                {block.split("\n").map((l, j) => (
                  <li key={j}>{inline(l.slice(2))}</li>
                ))}
              </ul>
            );
          if (block.startsWith("> "))
            return (
              <blockquote key={i}>
                {inline(block.replace(/^> /gm, ""))}
              </blockquote>
            );
          return <p key={i}>{inline(block)}</p>;
        })}
    </div>
  );
}
