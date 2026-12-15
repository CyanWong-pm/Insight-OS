import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link, Navigate, useLocation, useMatch, useNavigate, useSearchParams } from "react-router-dom";
import { ArrowLeft, ArrowRight, BookOpen, Box, Clock3, CodeXml, ExternalLink, GitBranch, GraduationCap, List, Newspaper } from "lucide-react";
import { api, safeUrl } from "./api";
import { Button, Empty, ErrorLine } from "./App";
import { DailyEditorial } from "./DailyEditorial";
import { BookmarkButton, ReadingActions, ReadingProvider, ReadingShelf } from "./DailyReading";
import { dailyEntryPath, editorialLabels, type ProductEditorial } from "./productEditorial";
import { projectLists, type Discovery } from "./dailyDiscovery";
import { displayDate } from "./dailyDate";
import "./daily.css";

const boards = {
  products: { title: "AI 产品榜", icon: Box },
  github: { title: "技术项目榜", icon: CodeXml },
  blogs: { title: "大厂博客榜", icon: Newspaper },
  paper: { title: "技术论文榜", icon: GraduationCap },
};
export type BoardKey = keyof typeof boards;
const boardKeys = Object.keys(boards) as BoardKey[];
const states: Record<string, string> = {
  ok: "已更新", partial: "部分来源可用", failed: "采集失败", empty: "暂无更新", stale: "沿用上期",
  skipped: "已跳过", ready: "已更新",
};

export type Entry = Discovery & {
  id: string; title: string; url: string; summary: string; source: string; published_at?: string;
  content?: string; content_label?: string; content_as_of?: string; language?: string; source_url?: string;
  metric?: string; candidate_id?: string; title_zh?: string; summary_zh?: string;
  product_rank?: number | null;
  rank?: number; change_label?: string; programming_language?: string; archived_product?: boolean; listing_kind?: "discovered" | "trending_supplement";
  editorial?: ProductEditorial; editorial_version?: string | number;
  signals?: {source: string; votes?: number; score?: number; comments?: number; stars?: number; rank?: number; created_at?: string}[];
  discovery_sources?: {title: string; url: string; source_date?: string}[];
};
type Source = { name: string; url?: string; status: string; count?: number; message?: string; latest_published_at?: string };
type Board = { status: string; data_date: string; collected_at?: string; compared_date?: string; method: string; items: Entry[]; related_repositories?: Entry[]; sources: Source[]; message?: string; discovery_window_days?: number; product_day?: string };
type Edition = {
  date: string | null; target_date: string; status: string; release_at: string; collected_at: string | null;
  available_dates: string[]; boards: Partial<Record<BoardKey, Board>>; archived_product?: Entry;
};

function nextReleaseDelay() {
  const now = new Date();
  // Beijing 06:30 is 22:30 UTC on the preceding date.
  const next = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate(), 22, 30);
  return (next <= now.getTime() ? next + 86400000 : next) - now.getTime();
}

function useEdition(day: string, reload: number, productItem?: string | null) {
  const endpoint = (day ? `/daily/${encodeURIComponent(day)}` : "/daily/latest")
    + (productItem ? `?product_item=${encodeURIComponent(productItem)}` : "");
  const [result, setResult] = useState<{ endpoint: string; edition?: Edition; error?: string }>({ endpoint });
  useEffect(() => {
    let stopped = false;
    let loading = false;
    let releaseTimer = 0;
    const controller = new AbortController();
    async function read() {
      if (loading || stopped) return;
      loading = true;
      try {
        const current = await api<Edition>(endpoint, { signal: controller.signal });
        if (!stopped) setResult({ endpoint, edition: current });
      } catch (e) {
        if (!stopped) setResult(previous => ({
          endpoint, edition: previous.endpoint === endpoint ? previous.edition : undefined, error: (e as Error).message,
        }));
      } finally {
        loading = false;
      }
    }
    function checkVisible() {
      if (document.visibilityState === "visible") void read();
    }
    function scheduleRelease() {
      releaseTimer = window.setTimeout(() => { void read(); scheduleRelease(); }, nextReleaseDelay() + 150);
    }
    void read();
    const poll = day ? undefined : window.setInterval(checkVisible, 60000);
    if (!day) {
      scheduleRelease();
      document.addEventListener("visibilitychange", checkVisible);
    }
    return () => {
      stopped = true;
      controller.abort();
      window.clearInterval(poll);
      window.clearTimeout(releaseTimer);
      document.removeEventListener("visibilitychange", checkVisible);
    };
  }, [day, endpoint, reload]);
  return result.endpoint === endpoint ? result : { endpoint };
}

function dailyPath(day: string, board?: BoardKey, fresh = false, stream = false) {
  const params = new URLSearchParams();
  if (day) params.set("date", day);
  if (board) params.set("board", board);
  if (board === "github" && fresh) params.set("scope", "fresh");
  if (stream) params.set("view", "stream");
  return params.size ? `/daily?${params}` : "/daily";
}
type ListOrigin = {day: string; board?: BoardKey; fresh?: boolean; stream?: boolean};
type Story = {board: BoardKey; entry: Entry; productDay?: string};

function readingQueue(edition: Edition, board?: BoardKey, fresh = false, preview = false): Story[] {
  return (board ? [board] : boardKeys).flatMap(key => {
    const data = edition.boards[key];
    if (!data) return [];
    const projects = key === "github" ? projectLists(data) : null;
    const items = projects ? (preview ? projects.discoveries : fresh ? projects.fresh : projects.all) : data.items;
    return items.map(entry => ({board: key, entry, productDay: data.product_day}));
  });
}
function nameOfSource(value: string) {
  const known: Record<string, string> = { producthunt: "Product Hunt", hackernews: "Hacker News", github: "GitHub", reddit: "Reddit", codex_live: "Codex 实时搜索" };
  return known[value] || value;
}
function readingLanguage(language?: string) {
  if (!language) return "";
  if (language.toLowerCase().startsWith("en")) return "英文";
  if (language.toLowerCase().startsWith("zh")) return "中文";
  try { return new Intl.DisplayNames(["zh-CN"], { type: "language" }).of(language); }
  catch { return language; }
}
function SourceNotes({ board }: { board: Board }) {
  return <details className="daily-sources">
    <summary>来源与采集记录</summary>
    {board.method && <p>{board.method}</p>}
    {board.sources.length > 0 && <ul>{board.sources.map((source, index) => {
      const url = safeUrl(source.url);
      return <li key={`${source.name}-${index}`}>
        <div>
          {url ? <a href={url} target="_blank" rel="noreferrer">{nameOfSource(source.name)} <ExternalLink size={12} /></a> : <strong>{nameOfSource(source.name)}</strong>}
          <span>{states[source.status] || source.status}{source.count !== undefined && ` · ${source.count} 条`}</span>
        </div>
        {source.message && <p>{source.message}</p>}
        {source.latest_published_at && <small>来源最近发布于 {displayDate(source.latest_published_at)}</small>}
      </li>;
    })}</ul>}
  </details>;
}
function ProjectMeta({entry}: {entry: Entry}) {
  const prior = entry.last_seen_date;
  const change = entry.change_label === "新进本次榜单" ? "上次采样未进前十" : entry.change_label;
  return <>
    {entry.listing_kind === "discovered" && <span>同期发现</span>}
    {entry.listing_kind === "trending_supplement" && <span>Trending 补充</span>}
    {entry.rank && <strong>原榜第 {entry.rank} 名</strong>}
    {entry.discovery_label && <span className="daily-discovery" data-state={entry.discovery_state}>{entry.discovery_label}</span>}
    {prior && <span>上次见于 <time dateTime={prior}>{prior}</time></span>}
    {change && entry.discovery_state !== "stale" && <span>{change}</span>}
    {entry.programming_language && <span>{entry.programming_language}</span>}
  </>;
}

function ProductDay({day}: {day: string}) {
  // A Product Hunt day is a calendar date in Pacific time, never a timestamp to convert.
  return <span>Product Hunt 日榜 · <time dateTime={day}>{day}</time>（太平洋时间）</span>;
}

function BoardView({ boardKey, board, expanded, day, editionDate, fresh }: {
  boardKey: BoardKey; board?: Board; expanded: boolean; day: string; editionDate: string; fresh: boolean;
}) {
  const { title, icon: Icon } = boards[boardKey];
  const projects = boardKey === "github" ? projectLists<Entry>(board) : null;
  const entries = board?.items || [];
  const count = projects ? projects.all.length : entries.length;
  const primary = projects && fresh ? projects.freshPrimary : entries;
  const related = projects ? (fresh ? projects.freshRelated : projects.related) : [];
  const shown = expanded ? primary : (projects?.discoveries ?? entries).slice(0, 3);
  const recent = board?.discovery_window_days;
  const filtered = projects && (expanded ? fresh : true);
  const origin: ListOrigin = {day, board: expanded ? boardKey : undefined, fresh: Boolean(filtered)};
  function entryNumber(entry: Entry, index: number) {
    if (projects) return entry.rank ? String(entry.rank).padStart(2, "0") : <GitBranch size={16}/>;
    if (board?.product_day) return entry.product_rank ? String(entry.product_rank).padStart(2, "0") : <Box size={16}/>;
    return String(index + 1).padStart(2, "0");
  }
  const renderEntry = (entry: Entry, index: number) => <li key={entry.id}>
    <span className="daily-number" aria-hidden>{entryNumber(entry, index)}</span>
    <div>
      <h3><Link className="daily-entry-title" to={dailyEntryPath(editionDate, boardKey, entry.id)}
        state={{dailyList: origin, fromList: true}}>
        <span lang={entry.language}>{entry.title || entry.title_zh || "原题待补"}</span>
        {entry.title && entry.title_zh && entry.title_zh !== entry.title && <span className="daily-translated-title">{entry.title_zh}</span>}
      </Link></h3>
      <div className="daily-entry-meta"><span>{nameOfSource(entry.source)}</span>
        {!!entry.product_rank && <strong>原榜第 {entry.product_rank} 名</strong>}
        {projects && <ProjectMeta entry={entry} />}
        {entry.published_at && <time dateTime={entry.published_at}>{board?.product_day && "北京时间 "}{displayDate(entry.published_at)}</time>}
        {entry.metric && <span>{entry.discovery_state === "stale" ? entry.metric.replace("今日新增", "当时新增") : entry.metric}</span>}
        {boardKey === "products" && entry.editorial && entry.editorial.state !== "candidate" &&
          <strong>{editorialLabels[entry.editorial.state] || entry.editorial.state}</strong>}
      </div>
      {(entry.summary_zh || entry.summary) && <p className="daily-entry-summary">{entry.summary_zh || entry.summary}</p>}
    </div>
    <BookmarkButton story={{board: boardKey, entry}} compact />
  </li>;
  return <section className={`daily-board daily-board-${boardKey}`} aria-label={title}>
    {!expanded && <header className="daily-board-heading">
      <h2><Icon size={20} aria-hidden />{title}<span>{count} {projects ? "项" : "篇"}</span></h2>
      <Link className="daily-board-link" to={dailyPath(day, boardKey)} aria-label={`查看更多${title}`}>查看更多 <ArrowRight size={14} /></Link>
    </header>}
    {expanded && boardKey === "products" && !board?.product_day && <Link className="daily-board-link" to="/today">打开今日产品工作区 <ArrowRight size={14} /></Link>}
    {board && <div className="daily-board-meta">
      {board.product_day && <ProductDay day={board.product_day} />}
      {projects && projects.previous > 0 && <span>
        {!expanded && projects.fresh.length > 0
          ? <Link className="daily-fresh-link" to={dailyPath(day, "github", true)}>新增与回归 {projects.fresh.length} 项</Link>
          : <>新增与回归 {projects.fresh.length} 项</>} · 已见或旧榜 {projects.previous} 项
      </span>}
      {board.collected_at && board.status !== "stale" && <span>采集于 {displayDate(board.collected_at, true)}</span>}
      {expanded && board.compared_date && <span>排名对比 {board.compared_date} 成功样本</span>}
      {board.status !== "ok" && <span className="daily-state">{projects && board.status === "stale" ? "主榜" : ""}{states[board.status] || board.status}{board.status === "stale" && ` · ${board.data_date}`}</span>}
    </div>}
    {projects && expanded && count > 0 && <>
      <nav className="daily-filter" aria-label="项目范围">
        <Link to={dailyPath(day, "github")} aria-current={!fresh ? "page" : undefined}>全部项目 {count}</Link>
        <Link to={dailyPath(day, "github", true)} aria-current={fresh ? "page" : undefined}>新增与回归 {projects.fresh.length}</Link>
      </nav>
      {recent && <p className="daily-filter-note">“新增与回归”隐藏近 {recent} 天已见的项目和旧榜，保留原始名次。</p>}
    </>}
    {!!board?.message && (expanded || board.status !== "ok") && <p className="daily-board-note">{board.message}</p>}
    {shown.length > 0 && <ol className="daily-entries daily-numbered">{shown.map(renderEntry)}</ol>}
    {expanded && related.length > 0 && <>
      <h3 className="daily-related-heading">同期发现的仓库</h3>
      <ul className="daily-entries daily-numbered">{related.map(renderEntry)}</ul>
    </>}
    {!shown.length && (!expanded || !related.length) && <p className="daily-board-empty">
      {filtered && count ? <>本期暂无新增或回归项目。<Link to={dailyPath(day, "github")}>查看全部 {count} 项</Link></>
        : board?.status === "failed" ? "本期没有取得可展示的条目。"
        : board?.status === "empty" ? "本次采集窗口内没有新条目。" : "本期暂无条目。"}
    </p>}
    {board && <SourceNotes board={board} />}
  </section>;
}

function Reader({ entry, board, day, stream, productDay }: { entry: Entry; board: BoardKey; day: string; stream?: ListOrigin; productDay?: string }) {
  const heading = useRef<HTMLHeadingElement>(null);
  const title = entry.title || entry.title_zh || "原题待补";
  useEffect(() => {
    if (stream) return;
    const previous = document.title;
    document.title = `${title} · Insight OS`;
    heading.current?.focus({preventScroll: true});
    return () => { document.title = previous; };
  }, [title, stream]);
  const url = safeUrl(entry.url);
  const discussion = entry.source === "Hugging Face Daily Papers" && safeUrl(entry.source_url);
  const discovery = entry.listing_kind === "discovered" && safeUrl(entry.source_url);
  const content = entry.content?.trim() || entry.summary?.trim();
  const language = readingLanguage(entry.language);
  return <article className="daily-reader" data-story={`${board}/${entry.id}`}>
      <header className="daily-reader-heading">
        <p>{boards[board].title} · {displayDate(day)}期</p>
        {stream
          ? <h2><Link to={dailyEntryPath(day,board,entry.id)} state={{dailyList: stream, fromList: true}} lang={entry.language}>{title}</Link></h2>
          : <h1 tabIndex={-1} ref={heading} lang={entry.language}>{title}</h1>}
        {entry.title_zh && entry.title_zh !== title && <p className="daily-original-title" lang="zh-CN">{entry.title_zh}</p>}
      </header>
      <div className="daily-reader-meta">
        {productDay ? <ProductDay day={productDay} /> : <strong>{nameOfSource(entry.source)}</strong>}
        {!!entry.product_rank && <strong>原榜第 {entry.product_rank} 名</strong>}
        {board === "github" && <ProjectMeta entry={entry} />}
        {entry.published_at && <time dateTime={entry.published_at}>{productDay && "北京时间 "}{displayDate(entry.published_at)}</time>}
        {language && <span>{language}</span>}
        {entry.content_as_of && <span>正文取自 {displayDate(entry.content_as_of, true)} 的采集记录</span>}
      </div>
      <div className="daily-reader-links">
        {url && <a href={url} target="_blank" rel="noreferrer">打开原文 <ExternalLink size={15} /></a>}
        {discussion && discussion !== url && <a href={discussion} target="_blank" rel="noreferrer">查看论文讨论 <ExternalLink size={15} /></a>}
        {discovery && discovery !== url && <a href={discovery} target="_blank" rel="noreferrer">查看发现来源 <ExternalLink size={15} /></a>}
        {stream ? <Link to={dailyEntryPath(day,board,entry.id)} state={{dailyList: stream, fromList: true}}>打开详情 <ArrowRight size={15} /></Link>
          : board === "products" && !productDay && !entry.archived_product && entry.candidate_id && <Link to={`/today?candidate=${encodeURIComponent(entry.candidate_id)}`}>打开产品工作区 <ArrowRight size={15} /></Link>}
      </div>
      <ReadingActions story={{board, entry}} stream={Boolean(stream)} />
      <DailyEditorial entry={entry} board={board} day={day} stream={Boolean(stream)} />
      {!stream && board === "products" && Boolean(entry.signals?.length || entry.discovery_sources?.length) &&
        <details className="daily-source-excerpt"><summary>入榜依据</summary>
          {entry.signals?.map((signal,i) => <p key={i}>{[
            nameOfSource(signal.source), displayDate(signal.created_at),
            typeof signal.votes === "number" && `${signal.votes} 票`,
            typeof signal.score === "number" && `帖子得分 ${signal.score}`,
            typeof signal.comments === "number" && `${signal.comments} 条评论`,
            typeof signal.stars === "number" && `累计 ${signal.stars} Stars`,
            typeof signal.rank === "number" && `日榜第 ${signal.rank} 名`,
          ].filter(Boolean).join(" · ")}</p>)}
          {entry.discovery_sources?.map((source,i) => safeUrl(source.url) && <p key={i}>
            <a href={safeUrl(source.url)} target="_blank" rel="noreferrer">{source.title || nameOfSource(entry.source)}</a> {displayDate(source.source_date)}
          </p>)}
        </details>}
      {content && <details className="daily-source-excerpt" open={!stream && board === "paper"}><summary>{entry.content_label || "采集时的来源摘要"}</summary><div className="daily-reader-body" lang={entry.language}>{content}</div></details>}
    </article>;
}

function Stream({stories, day, origin, initialCount, onCount}: {
  stories: Story[]; day: string; origin: ListOrigin; initialCount: number; onCount: (n: number) => void;
}) {
  const [count, setCount] = useState(initialCount);
  const more = useRef<HTMLButtonElement>(null);
  const hasMore = count < stories.length;
  useEffect(() => {
    onCount(count);
  }, [count, onCount]);
  useEffect(() => {
    if (!hasMore || !more.current || !("IntersectionObserver" in window)) return;
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) setCount(value => value + 2);
    }, {root: more.current.closest(".daily-scroll"), rootMargin: "0px 0px 350px"});
    observer.observe(more.current);
    return () => observer.disconnect();
  }, [count, hasMore]);
  return <div className="daily-stream">
    {stories.slice(0, count).map(({entry, board, productDay}) =>
      <Reader key={`${day}/${board}/${entry.id}`} entry={entry} board={board} day={day} stream={origin} productDay={productDay}/>)}
    {hasMore ? <button className="button" ref={more} onClick={() => setCount(n => n + 2)}>继续阅读</button>
      : <p className="daily-board-empty">已读到末篇 · 共 {stories.length} 篇</p>}
  </div>;
}

export default function DailyBrief() {
  const [params, setParams] = useSearchParams();
  const match = useMatch("/daily/:edition/:board/:itemId");
  const location = useLocation();
  const navigate = useNavigate();
  const day = match?.params.edition || params.get("date") || "";
  const key = boardKeys.find(value => value === params.get("board"));
  const stream = params.get("view") === "stream";
  const fresh = key === "github" && params.get("scope") === "fresh";
  const [reload, setReload] = useState(0);
  const itemId = match?.params.itemId ?? params.get("item");
  const { edition, error } = useEdition(day, reload, (!match || match.params.board === "products") ? itemId : null);
  const list = useRef<HTMLDivElement>(null);
  const offsets = useRef(new Map<string, number>());
  const streamCounts = useRef(new Map<string, number>());
  useLayoutEffect(() => {
    if (!itemId && edition?.date && list.current) list.current.scrollTop = offsets.current.get(location.key) ?? 0;
  }, [location.key, itemId, edition?.date]);
  if (itemId) {
    const findEntry = (key: BoardKey) => edition?.boards[key]?.items.find(entry => entry.id === itemId)
      || (key === "github" ? edition?.boards.github?.related_repositories?.find(entry => entry.id === itemId) : undefined)
      || (key === "products" && edition?.archived_product?.id === itemId ? edition.archived_product : undefined);
    const board = match ? boardKeys.find(k => k === match.params.board) : boardKeys.find(k => findEntry(k));
    const entry = board && findEntry(board);
    if (!match && entry && board && edition?.date) {
      return <Navigate replace to={dailyEntryPath(edition.date, board, entry.id)} state={{dailyList: {day, board: key}}} />;
    }
    const origin: ListOrigin | undefined = location.state?.dailyList;
    const returnBoard = origin ? boardKeys.find(k => k === origin.board) : (board || key);
    const returnDay = origin?.day ?? day;
    const fromPreview = Boolean(origin?.fresh && !origin.board && !origin.stream);
    const stories = edition && board ? readingQueue(edition, origin?.stream ? returnBoard : board, origin?.fresh, fromPreview) : [];
    const position = stories.findIndex(s => s.board === board && s.entry.id === itemId);
    const neighbor = (offset: number) => {
      const story = stories[position + offset];
      return story && <Link to={dailyEntryPath(day, story.board, story.entry.id)} state={location.state} replace
        title={story.entry.title}>{offset < 0 ? <><ArrowLeft size={15}/>上一篇</> : <>下一篇<ArrowRight size={15}/></>}</Link>;
    };
    return <div className="daily-scroll" key={`reader-${day}-${board}-${itemId}`}>
      <div className="daily-page daily-detail-page">
        <div className="daily-detail-toolbar">
          <Link className="daily-back" to={dailyPath(returnDay, returnBoard, origin?.fresh, origin?.stream)} replace onClick={event => {
            if (location.state?.fromList && event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) {
              event.preventDefault();
              navigate(-1);
            }
          }}><ArrowLeft size={15} /> 返回{origin?.stream ? "连续阅读" : returnBoard ? boards[returnBoard].title : "四榜总览"}</Link>
          {position >= 0 && <nav aria-label="相邻洞察" className="daily-neighbors">
            {neighbor(-1)}
            <span>{position + 1} / {stories.length}</span>
            {neighbor(1)}
          </nav>}
        </div>
        {error && <ErrorLine action={<Button onClick={() => setReload(i => i + 1)}>重试</Button>}>{error}</ErrorLine>}
        {entry && board && edition?.date ? <ReadingProvider day={edition.date}>
          <Reader day={edition.date} board={board} entry={entry}
            productDay={!entry.archived_product ? edition.boards[board]?.product_day : undefined} />
        </ReadingProvider>
          : !error && <Empty title={edition ? "本期未找到这个条目" : "正在读取条目"} />}
      </div>
    </div>;
  }
  const selectedDate = edition?.date || edition?.target_date;
  const stories = edition ? readingQueue(edition, key, fresh) : [];
  return <div className="daily-scroll" ref={list} key={`${day}-${key || "all"}-${fresh}-${stream}`}
    onScroll={event => { if (edition?.date) offsets.current.set(location.key, event.currentTarget.scrollTop); }}>
    <div className={`daily-page${key || stream ? " daily-page-single" : ""}`}>
      {key && <Link className="daily-back" to={dailyPath(day)}><ArrowLeft size={15} /> 四榜总览</Link>}
      <header className="daily-heading">
        <div>
          <h1>{key ? boards[key].title : "每日四榜"}{stream && " · 连续阅读"}</h1>
          <p><Clock3 size={15} aria-hidden /> 北京时间 06:30 发布{fresh && " · 新增与回归"}</p>
        </div>
        <div className="daily-heading-tools">
        <div className="daily-date">
          <label htmlFor="daily-edition">日报日期</label>
          <select id="daily-edition" value={day} onChange={e => {
            const next = new URLSearchParams(params);
            next.delete("item");
            if (e.target.value) next.set("date", e.target.value); else next.delete("date");
            setParams(next);
          }}>
            <option value="">{!day && selectedDate ? `最新 · ${selectedDate}` : "最新一期"}</option>
            {Array.from(new Set([...(day ? [day] : []), ...(edition?.available_dates || [])])).map(date =>
              <option key={date} value={date}>{date}</option>)}
          </select>
        </div>
        {(stream || stories.length > 0) && <Link className="daily-view-toggle"
          to={dailyPath(stream ? day : edition?.date || day, key, fresh, !stream)}>
          {stream ? <><List size={16}/>返回列表</> : <><BookOpen size={16}/>连续阅读</>}
        </Link>}
        </div>
      </header>
      {error && <ErrorLine action={<Button onClick={() => setReload(i => i + 1)}>重试</Button>}>{error}</ErrorLine>}
      {!edition ? (!error && <Empty title="正在读取日报" />) : !edition.date ?
        <Empty icon={<Newspaper size={24} />} title="本期日报尚未就绪">首次使用请先配置数据来源，再用 ./scripts/start_app.sh --schedule-daily 启动每日采集。准备完成后，这里会显示已发布的榜单。</Empty> :
        <ReadingProvider key={edition.date} day={edition.date}>
          {edition.status === "stale" && <p className="daily-delay" role="status">{edition.target_date} 的日报尚未就绪，当前显示 {edition.date} 期。</p>}
          <div className="daily-edition-line">
            <strong>{displayDate(edition.date)}</strong>
            <span>{fresh ? "新增与回归" : "共"} {stories.length} {key === "github" ? "项" : "篇"}</span>
            {edition.collected_at && <span>数据截至 {displayDate(edition.collected_at, true)}（北京时间）</span>}
          </div>
          {!stream && <ReadingShelf stories={fresh ? readingQueue(edition, key) : stories} day={edition.date} list={{day, board: key}} />}
          {stream ? <Stream stories={stories} day={edition.date} origin={{day, board: key, fresh, stream}}
            initialCount={streamCounts.current.get(location.key) ?? 2}
            onCount={count => streamCounts.current.set(location.key, count)} /> : <>
            <div className="daily-grid">
              {(key ? [key] : boardKeys).map(k => <BoardView key={k} boardKey={k} expanded={Boolean(key)}
                day={day} editionDate={edition.date!} board={edition.boards[k]} fresh={fresh} />)}
            </div>
          </>}
        </ReadingProvider>}
    </div>
  </div>;
}
