import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  ArrowRight,
  Check,
  CircleAlert,
  Clock3,
  ExternalLink,
  History,
  LoaderCircle,
  RefreshCw,
  Search,
} from "lucide-react";
import { Button, Empty, ErrorLine, Status, useApp } from "./App";
import { active, api, date, safeUrl, send } from "./api";
import type { Job, XPost, XSearchRecord, XSearchSummary } from "./types";

const translationLabel = (status?: string) =>
  ({
    ready: "中文译文已就绪",
    completed: "中文译文已就绪",
    partial: "部分译文未完成",
    failed: "翻译未完成",
    pending: "翻译中",
    skipped: "保留原文",
    not_requested: "未请求翻译",
    none: "保留原文",
  })[status as "ready"] || "译文状态待核对";
const statusLabel = (status: string) =>
  ({
    queued: "等待搜索",
    running: "正在处理",
    completed: "已保存",
    ok: "已保存",
    empty: "无匹配",
    partial: "部分资料",
    failed: "需要处理",
    cancelled: "已取消",
  })[status as "queued"] || "状态待核对";

export function XSearch() {
  const { data, refresh, notify } = useApp();
  const [params, setParams] = useSearchParams();
  const selectedId = params.get("id") || "";
  const jobId = params.get("job") || "";
  const configured = Boolean(data.settings.sources?.x?.configured);
  const prefilledQuery = (params.get("q") || "").slice(0, 480);
  const [query, setQuery] = useState(prefilledQuery);
  const [translate, setTranslate] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState("");
  const [history, setHistory] = useState<XSearchSummary[]>([]);
  const [historyLoading, setHistoryLoading] = useState(true);
  const [historyError, setHistoryError] = useState("");
  const [record, setRecord] = useState<XSearchRecord | null>(null);
  const [recordLoading, setRecordLoading] = useState(false);
  const [recordError, setRecordError] = useState("");
  const [jobSnapshot, setJobSnapshot] = useState<Job | null>(null);
  const [jobError, setJobError] = useState("");
  const alive = useRef(true);
  const sending = useRef(false);
  const queryInput = useRef<HTMLInputElement>(null);
  const uncertainRequest = useRef<{
    query: string;
    translate: boolean;
    key: string;
  } | null>(null);
  const openedResult = useRef("");
  const ongoing = data.jobs.find(
    (item) => item.kind === "x_search" && active(item.status),
  );
  const knownJob = data.jobs.find(
    (item) => item.id === jobId && item.kind === "x_search",
  );
  const localJob = jobSnapshot?.id === jobId ? jobSnapshot : undefined;
  const job =
    localJob && (!knownJob || localJob.updated_at >= knownJob.updated_at)
      ? localJob
      : knownJob;

  const loadHistory = useCallback(async () => {
    setHistoryLoading(true);
    setHistoryError("");
    try {
      const items = await api<XSearchSummary[]>("/x/searches");
      if (alive.current) setHistory(items);
    } catch (error) {
      if (alive.current) setHistoryError((error as Error).message);
    } finally {
      if (alive.current) setHistoryLoading(false);
    }
  }, []);

  useEffect(() => {
    alive.current = true;
    void loadHistory();
    return () => {
      alive.current = false;
    };
  }, [loadHistory]);

  useEffect(() => {
    if (selectedId || jobId || prefilledQuery || historyLoading) return;
    if (ongoing) setParams({ job: ongoing.id }, { replace: true });
    else if (history[0]) setParams({ id: history[0].id }, { replace: true });
  }, [selectedId, jobId, prefilledQuery, historyLoading, history, ongoing?.id, setParams]);

  useEffect(() => {
    let cancelled = false;
    setRecord(null);
    setRecordError("");
    if (!selectedId) {
      setRecordLoading(false);
      return;
    }
    setRecordLoading(true);
    void api<XSearchRecord>(`/x/searches/${encodeURIComponent(selectedId)}`)
      .then((next) => {
        if (!cancelled) {
          setRecord(next);
          setQuery((current) => current || next.query);
        }
      })
      .catch((error) => {
        if (!cancelled) setRecordError(error.message);
      })
      .finally(() => {
        if (!cancelled) setRecordLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedId]);

  useEffect(() => {
    let cancelled = false;
    setJobError("");
    if (!jobId || knownJob) return;
    void api<Job>(`/jobs/${encodeURIComponent(jobId)}`)
      .then((next) => {
        if (!cancelled) {
          if (next.kind !== "x_search")
            setJobError("这个任务不是 X 搜索任务。");
          else setJobSnapshot(next);
        }
      })
      .catch((error) => {
        if (!cancelled) setJobError(error.message);
      });
    return () => {
      cancelled = true;
    };
  }, [jobId, knownJob?.id]);

  useEffect(() => {
    const searchId = job?.result?.search_id;
    if (!job || active(job.status) || !searchId) return;
    const key = `${job.id}:${searchId}:${job.status}:${job.updated_at}`;
    if (openedResult.current === key) return;
    openedResult.current = key;
    setParams({ id: searchId }, { replace: true });
    void loadHistory();
  }, [
    job?.id,
    job?.status,
    job?.updated_at,
    job?.result?.search_id,
    loadHistory,
    setParams,
  ]);

  async function search(event: FormEvent) {
    event.preventDefault();
    if (!configured || sending.current || ongoing) return;
    const value = query.trim();
    if (value.length < 2 || value.length > 480) {
      setSubmitError("查询需为 2–480 个字符。");
      return;
    }
    sending.current = true;
    setSubmitting(true);
    setSubmitError("");
    const previous = uncertainRequest.current;
    const request =
      previous?.query === value && previous.translate === translate
        ? previous
        : { query: value, translate, key: crypto.randomUUID() };
    uncertainRequest.current = request;
    try {
      const next = await send<Job>("/x/searches", "POST", {
        query: value,
        translate,
        request_key: request.key,
      });
      uncertainRequest.current = null;
      setJobSnapshot(next);
      setParams({ job: next.id });
      await refresh();
      notify("X 搜索已排队；只请求本次查询，不会自动再次搜索。");
    } catch (error) {
      setSubmitError((error as Error).message);
    } finally {
      sending.current = false;
      if (alive.current) setSubmitting(false);
    }
  }

  function choose(item: XSearchSummary) {
    setQuery(item.query);
    setParams({ id: item.id });
  }
  const recordJob =
    record &&
    data.jobs.find(
      (item) =>
        item.kind === "x_search" && item.result?.search_id === record.id,
    );

  return (
    <div className="x-search-page">
      <div className="page-heading">
        <div>
          <h1>X 动态</h1>
          <p>按关键词或账号查看近期公开动态，记录与产品候选分开保存。</p>
        </div>
      </div>
      <section className="x-search-form-panel" aria-label="X 付费搜索">
        {!configured && (
          <div className="x-search-setup">
            <CircleAlert size={19} />
            <div>
              <strong>先配置 X 官方 Bearer Token</strong>
              <p>
                未配置时不会发起搜索。xAI / Grok 的 API Key
                不能用于这里；已有搜索记录仍可阅读。
              </p>
              <div className="x-search-links">
                <Link to="/settings">
                  前往设置 <ArrowRight size={14} />
                </Link>
                <a
                  href="https://console.x.com/"
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  X 官方开发者控制台 <ExternalLink size={13} />
                </a>
              </div>
            </div>
          </div>
        )}
        <form onSubmit={(event) => void search(event)}>
          <label htmlFor="x-search-query">搜索查询</label>
          <div className="x-search-input-row">
            <input
              id="x-search-query"
              ref={queryInput}
              value={query}
              minLength={2}
              maxLength={480}
              required
              onChange={(event) => setQuery(event.target.value)}
              placeholder="产品关键词，或 from:elonmusk"
              aria-describedby="x-search-cost"
            />
            <Button
              kind="primary"
              type="submit"
              disabled={
                !configured ||
                submitting ||
                Boolean(ongoing) ||
                query.trim().length < 2
              }
            >
              {submitting ? (
                <LoaderCircle className="spin" size={16} />
              ) : (
                <Search size={16} />
              )}
              付费搜索 X
            </Button>
          </div>
          <div className="x-search-examples" aria-label="查询示例">
            <span>示例，只填入：</span>
            {["AI coding agent", "from:elonmusk"].map((example) => (
              <button
                key={example}
                type="button"
                onClick={() => {
                  setQuery(example);
                  queryInput.current?.focus();
                }}
              >
                {example}
              </button>
            ))}
          </div>
          <label className="x-search-translate">
            <input
              type="checkbox"
              checked={translate}
              onChange={(event) => setTranslate(event.target.checked)}
            />
            生成中文译文
            <span>使用已配置模型，可能产生模型调用费用。</span>
          </label>
          <p id="x-search-cost" className="x-search-cost">
            每次搜索会调用 X 付费 API，固定一页、最多 10
            条。读取作者信息可能额外收费；配置令牌不代表权限或余额可用。页面不会自动再次搜索。
          </p>
          {submitError && <ErrorLine>{submitError}</ErrorLine>}
        </form>
        {ongoing && ongoing.id !== jobId && (
          <Button onClick={() => setParams({ job: ongoing.id })}>
            <LoaderCircle size={15} className="spin" />
            查看正在进行的搜索
          </Button>
        )}
      </section>
      <div className="x-search-layout">
        <aside className="x-search-history" aria-label="已保存的 X 搜索">
          <div className="x-search-history-heading">
            <h2>
              <History size={17} />
              搜索记录
            </h2>
            <Button
              kind="icon"
              aria-label="刷新已保存的搜索记录"
              title="只读取本地记录，不调用 X 搜索"
              disabled={historyLoading}
              onClick={() => void loadHistory()}
            >
              <RefreshCw size={15} className={historyLoading ? "spin" : ""} />
            </Button>
          </div>
          <p>重新打开记录不会再次调用 X API。</p>
          {historyError && <ErrorLine>{historyError}</ErrorLine>}
          {historyLoading && !history.length && (
            <div className="x-search-loading">
              <LoaderCircle size={17} className="spin" />
              读取记录…
            </div>
          )}
          <div className="x-search-history-list">
            {history.map((item) => (
              <button
                key={item.id}
                className={item.id === selectedId ? "selected" : ""}
                onClick={() => choose(item)}
                aria-current={item.id === selectedId ? "true" : undefined}
              >
                <strong>{item.query}</strong>
                <span>
                  创建于 {date(item.created_at)} · {item.post_count} 条 ·{" "}
                  {statusLabel(item.status)}
                </span>
                <small>{translationLabel(item.translation_status)}</small>
              </button>
            ))}
          </div>
          {!historyLoading && !historyError && !history.length && (
            <p className="x-search-no-history">
              还没有搜索记录。明确点击付费搜索后，结果才会保存到这里。
            </p>
          )}
        </aside>
        <section className="x-search-results" aria-label="X 搜索结果">
          {jobError && <ErrorLine>{jobError}</ErrorLine>}
          {jobId && !job && !jobError && (
            <div className="x-search-loading">
              <LoaderCircle size={19} className="spin" />
              正在恢复搜索任务…
            </div>
          )}
          {job && (
            <XSearchTask
              job={job}
              configured={configured}
              onJob={(next) => {
                setJobSnapshot(next);
                setParams({ job: next.id });
                void refresh();
              }}
            />
          )}
          {recordLoading && (
            <div className="x-search-loading">
              <LoaderCircle size={19} className="spin" />
              正在打开已保存结果…
            </div>
          )}
          {recordError && (
            <ErrorLine
              action={<Button onClick={() => setParams({})}>返回记录</Button>}
            >
              {recordError}
            </ErrorLine>
          )}
          {record && (
            <>
              <section className="x-search-result-heading">
                <div className="x-search-result-badges">
                  <Status
                    status={
                      record.status === "partial"
                        ? "amber"
                        : record.status === "failed"
                          ? "red"
                          : "blue"
                    }
                  >
                    {statusLabel(record.status)}
                  </Status>
                  <span>{translationLabel(record.translation_status)}</span>
                </div>
                <h2>{record.query}</h2>
                <div className="x-search-meta">
                  <span>
                    查询窗口 {date(record.window_start, true)} 至{" "}
                    {date(record.window_end, true)}
                  </span>
                  {record.fetched_at && (
                    <span>采样于 {date(record.fetched_at, true)}</span>
                  )}
                  <span>
                    搜索创建于 {date(record.created_at, true)} ·{" "}
                    {record.post_count} 条
                  </span>
                </div>
                {record.has_more && (
                  <p>还有更多匹配，本次只保存一页；未继续请求更多结果。</p>
                )}
              </section>
              {recordJob?.status === "failed" && (
                <XSearchTask
                  job={recordJob}
                  configured={configured}
                  onJob={(next) => {
                    setJobSnapshot(next);
                    setParams({ job: next.id });
                    void refresh();
                  }}
                />
              )}
              <div className="x-post-list">
                {record.posts.map((post) => (
                  <XPostCard key={post.id} post={post} />
                ))}
              </div>
              {!record.posts.length && (
                <Empty title="这一页没有匹配的公开动态">
                  这是本次查询的结果，不代表 X 上没有相关内容。
                </Empty>
              )}
              <section
                className="x-search-limitations"
                aria-label="搜索范围与限制"
              >
                <h3>范围与限制</h3>
                <p>
                  每次最多保存 10
                  条。计数是采样时的公开指标，不代表产品质量；账号身份与使用经历未经独立核验。人物查询只保存在动态记录中，不进入产品候选。
                </p>
                {record.limitations?.length > 0 && (
                  <ul>
                    {record.limitations.map((limitation, index) => (
                      <li key={index}>{limitation}</li>
                    ))}
                  </ul>
                )}
              </section>
            </>
          )}
          {!record && !recordLoading && !recordError && !jobId && (
            <Empty
              icon={<Search size={25} />}
              title="按需搜索，保留自己的阅读记录"
            >
              输入产品关键词或账号查询；示例不会自动发起请求。每次付费搜索都由你明确触发。
            </Empty>
          )}
        </section>
      </div>
    </div>
  );
}

function XSearchTask({
  job,
  configured,
  onJob,
}: {
  job: Job;
  configured: boolean;
  onJob: (job: Job) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function retry() {
    setBusy(true);
    setError("");
    try {
      onJob(await send<Job>(`/jobs/${job.id}/retry`, "POST"));
    } catch (reason) {
      setError((reason as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function cancel() {
    setBusy(true);
    setError("");
    try {
      onJob(await send<Job>(`/jobs/${job.id}/cancel`, "POST"));
    } catch (reason) {
      setError((reason as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section
      className="x-search-task"
      aria-label="X 搜索任务状态"
      aria-live="polite"
    >
      <div className="x-search-task-heading">
        {active(job.status) ? (
          <LoaderCircle size={18} className="spin" />
        ) : job.status === "failed" ? (
          <CircleAlert size={18} />
        ) : (
          <Check size={18} />
        )}
        <strong>X 动态搜索</strong>
        <Status status={job.status === "failed" ? "red" : "blue"}>
          {statusLabel(job.status)}
        </Status>
      </div>
      {job.message && <p>{job.message}</p>}
      {job.error && job.error !== job.message && (
        <ErrorLine>{job.error}</ErrorLine>
      )}
      {error && <ErrorLine>{error}</ErrorLine>}
      <small>这里只检查本地任务状态，不会自动再次搜索 X。</small>
      {active(job.status) && (
        <div className="x-search-retry">
          <Button disabled={busy} onClick={() => void cancel()}>
            取消处理
          </Button>
          <small>已发出的请求可能已计费，已保存的原文会保留。</small>
        </div>
      )}
      {!!job.events?.length && (
        <details>
          <summary>查看处理记录（{job.events.length}）</summary>
          <ol>
            {job.events.map((event, index) => (
              <li key={index}>
                <time>{date(event.at)}</time>
                <p>{event.message}</p>
              </li>
            ))}
          </ol>
        </details>
      )}
      {(job.status === "failed" || job.status === "cancelled") && (
        <div className="x-search-retry">
          <p>
            重试会继续已保存阶段；若搜索结果尚未取得，仍可能调用 X 付费 API。
          </p>
          <Button disabled={!configured || busy} onClick={() => void retry()}>
            {busy ? (
              <LoaderCircle size={15} className="spin" />
            ) : (
              <RefreshCw size={15} />
            )}
            重试未完成阶段
          </Button>
          <Link to="/settings">检查连接设置</Link>
        </div>
      )}
    </section>
  );
}

function XPostCard({ post }: { post: XPost }) {
  const translation =
    post.translation?.status === "ready" && post.translation.text_zh?.trim()
      ? post.translation.text_zh
      : undefined;
  const links = [
    ...new Set(
      (post.links || [])
        .map((link) => safeUrl(link))
        .filter((link): link is string => Boolean(link)),
    ),
  ];
  const metric = (key: "like_count" | "retweet_count" | "reply_count") =>
    post.public_metrics?.[key] === undefined
      ? "未知"
      : post.public_metrics[key];
  return (
    <article className="x-post">
      <header>
        <div>
          <h3>
            {post.author?.name || post.author?.username || "作者信息未取得"}
          </h3>
          {post.author?.username && <span>@{post.author.username}</span>}
          <small>作者 ID {post.author?.id || "未返回"}</small>
        </div>
        {safeUrl(post.url) && (
          <a href={safeUrl(post.url)} target="_blank" rel="noopener noreferrer">
            查看原帖 <ExternalLink size={13} />
          </a>
        )}
      </header>
      <time dateTime={post.created_at} title={post.created_at}>
        <Clock3 size={12} />
        发布于 {date(post.created_at, true)}
      </time>
      <span className="x-post-language">
        {translation
          ? post.translation?.provider === "original"
            ? "中文原文"
            : "中文译文"
          : "原文"}
      </span>
      <blockquote className="x-post-text">
        {translation || post.text}
      </blockquote>
      {translation ? (
        <details className="x-post-original">
          <summary>展开原文</summary>
          <blockquote className="x-post-text">{post.text}</blockquote>
        </details>
      ) : (
        post.translation?.status === "failed" && (
          <p className="x-post-translation-note">
            中文翻译未完成，当前显示原文。
          </p>
        )
      )}
      {!!links.length && (
        <ul className="x-post-links" aria-label="帖子中的公开链接">
          {links.map((link) => (
            <li key={link}>
              <a href={link} target="_blank" rel="noopener noreferrer">
                {link}
                <ExternalLink size={12} />
              </a>
            </li>
          ))}
        </ul>
      )}
      <footer>
        <span>赞 {metric("like_count")}</span>
        <span>转帖 {metric("retweet_count")}</span>
        <span>回复 {metric("reply_count")}</span>
        {post.public_metrics?.quote_count !== undefined && (
          <span>引用 {post.public_metrics.quote_count}</span>
        )}
      </footer>
    </article>
  );
}
