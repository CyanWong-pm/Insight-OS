import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { FilePenLine, ScanSearch } from "lucide-react";
import { api, safeUrl, send } from "./api";
import { Button, ErrorLine } from "./App";
import type { Entry, BoardKey } from "./DailyBrief";
import type { BlogWebSearch, ProductWebResearch } from "./types";
import { SearchSupplement } from "./SearchSupplement";
import { DailyCommunity, type Community } from "./DailyCommunity";
import { VisualSource } from "./VisualSource";
import { dailyEntryPath, editorialLabels, editorialActive, type EditorialReview, type ProductEditorial } from "./productEditorial";

type Source = {id: string; title: string; url: string; version?: string; excerpt?: string};
type Insight = {
  status: string; title?: string; summary?: string; updated_at?: string; reading_only?: boolean;
  reused_from?: string;
  sections?: {id?: string; role?: string; heading: string; body: string; source_ids?: string[]}[];
  analyzers?: {role: string; status: string; question?: string; analysis_state?: string;
    citation?: {source_id: string; quote: string}}[];
  sources?: Source[]; limitations?: string[];
  web_research?: ProductWebResearch;
  visual_refresh_available?: boolean;
  visual_tasks?: {purpose: string; page_url?: string; target?: string; reason?: string}[];
  figures?: SourceFigure[];
};
type SourceFigure = {url: string; caption: string; status?: string; source_url?: string;
  section_id?: string; target_label?: string; media_kind?: string; timestamp_seconds?: number; media_url?: string};
type Block = {id: string; kind: string; text: string; zh?: string; level?: number;
  url?: string; alt?: string; rows?: string[][]; links?: {text: string; url: string}[]};
type Blog = {scope: string; status: string; translated: number; total: number; blocks: Block[]; message?: string; web_search?: BlogWebSearch};
type Detail = {insight: Insight | null; insight_ref?: string; blog: Blog | null; requested: boolean; error?: string; editorial?: ProductEditorial;
  community?: Community | null;
  has_legacy_report?: boolean; legacy_insight?: Insight | null;
  legacy_drafts?: Record<string,{draft_id: string; job_id: string}>};
const roleStatus: Record<string, string> = {
  ready:"已完成", completed:"已完成", ok:"已取得", running:"进行中", partial:"部分完成", failed:"未完成",
  empty:"暂无资料", missing:"资料待补", insufficient:"缺少直接证据", pending:"排队中", skipped:"已跳过",
};

function picture(url?: string) {
  return url?.startsWith("/api/assets/") ? url : safeUrl(url);
}

function reviewedFigures(insight?: Insight | null) {
  return (insight?.figures || []).filter(figure => figure.status === "verified" && picture(figure.url));
}

function ArticleBlock({block, language}: {block: Block; language: "zh" | "original" | "both"}) {
  if (block.kind === "code" || block.kind === "formula")
    return <pre className="daily-verbatim"><code>{block.text}</code></pre>;
  if (block.kind === "image") {
    const url = picture(block.url);
    return url ? <figure><img src={url} alt={block.alt || block.text || "原文配图"} loading="lazy" referrerPolicy="no-referrer" /></figure> : null;
  }
  const hasTranslation = Boolean(block.zh);
  const chinese = language !== "original" && hasTranslation;
  const original = language !== "zh" || !hasTranslation;
  const rows = block.rows || [];
  const translatedRows = (block.zh || "").split("\n").map(line => line.split(/\s*\|\s*/));
  if (block.kind === "table" && rows.length)
    return <div className="daily-data-table"><table><tbody>{rows.map((row,i) =>
      <tr key={i}>{row.map((cell,j) => <td key={j}>
        {chinese && translatedRows[i]?.[j]}{chinese && original && <br/>}{(original || !translatedRows[i]?.[j]) && cell}
      </td>)}</tr>)}</tbody></table></div>;
  const Tag = block.kind === "heading" ? (block.level && block.level > 2 ? "h4" : "h3")
    : block.kind === "quote" ? "blockquote" : "p";
  return <div className={`daily-paragraph kind-${block.kind}`}>
    {chinese && <Tag lang="zh-CN">{block.zh}</Tag>}
    {original && <Tag className={chinese ? "daily-paired-original" : undefined}>{block.text}</Tag>}
    {block.links?.filter(link => safeUrl(link.url)).map((link,i) =>
      <a key={i} href={safeUrl(link.url)} target="_blank" rel="noreferrer">{link.text || link.url}</a>)}
  </div>;
}

function BlogReading({blog}: {blog: Blog}) {
  const [language, setLanguage] = useState<"zh" | "original" | "both">("zh");
  const full = blog.scope === "full";
  return <section className="daily-full-article">
    <header><h3>{full ? (blog.status === "ready" ? "中文全文" : "文章正文") : "来源节选"}</h3>
      <span>{blog.total > 0 && `已译 ${blog.translated} / ${blog.total} 段`}</span></header>
    <div className="daily-reading-modes" role="group" aria-label="阅读语言">
      {([["zh","中文"], ["original","原文"], ["both","中英对照"]] as const).map(([key,label]) =>
        <button key={key} type="button" aria-pressed={language === key} onClick={() => setLanguage(key)}>{label}</button>)}
    </div>
    {blog.message && <p className="daily-board-note">{blog.message}</p>}
    {blog.blocks.map(block => <ArticleBlock key={block.id} block={block} language={language} />)}
  </section>;
}

function ResearchFigure({figure}: {figure: SourceFigure}) {
  const url = picture(figure.url);
  if (!url) return null;
  return <figure className="daily-insight-figure">
    <a href={url} target="_blank" rel="noreferrer" aria-label={`查看完整图片：${figure.caption}`}>
      <img src={url} alt={figure.caption} loading="lazy" referrerPolicy="no-referrer" />
    </a>
    <figcaption>
      {!figure.section_id && figure.target_label && figure.target_label.length <= 100 && figure.target_label !== figure.caption &&
        <strong className="daily-figure-target">{figure.target_label}</strong>}
      {figure.caption}
      <VisualSource kind={figure.media_kind} page={figure.source_url} video={figure.media_url} seconds={figure.timestamp_seconds} />
    </figcaption>
  </figure>;
}

function ResearchReading({insight, product=false}: {insight: Insight; product?: boolean}) {
  const sources = insight.sources || [];
  const isStructure = (section: {role?: string; heading: string}) =>
    section.heading === "原文结构" || section.role === "正文采集" || section.role === "翻译核对";
  const sections = (insight.sections || []).filter(section => !isStructure(section));
  const structures = insight.sections?.filter(isStructure) || [];
  const summary = insight.summary?.trim();
  const showSummary = summary && !structures.some(section => section.body.startsWith(summary)) &&
    !sections.some(section => section.body.startsWith(summary));
  const figures = reviewedFigures(insight);
  const originals = (insight.figures || []).filter(figure => figure.status !== "verified" && safeUrl(figure.url));
  const sectionIds = new Set(sections.map(section => section.id).filter(Boolean));
  return <section className="daily-research">
    <header><h3>{product ? (insight.title || "产品洞察") : "领域洞察"}</h3>
      <span>{insight.reading_only ? (product ? "阅读版 · 未审稿" : "往期阅读版")
        : product ? "已审稿" : roleStatus[insight.status] || insight.status}</span>
    </header>
    {insight.reused_from && <p className="daily-reused">沿用 <time dateTime={insight.reused_from}>{insight.reused_from}</time> 的洞察</p>}
    {structures.length > 0 && !sections.length && !showSummary && <p className="daily-board-note">已取得来源，内容解读待补充。</p>}
    {showSummary && <p>{summary}</p>}
    {sections.map((section,i) => <section key={section.id || i}><h4>{section.heading}</h4><p>{section.body}</p>
      {section.id && figures.filter(figure => figure.section_id === section.id).map(figure =>
        <ResearchFigure key={figure.url} figure={figure} />)}
      <div className="daily-citations">{(section.source_ids || []).map(id => {
        const source = sources.find(value => value.id === id);
        const href = safeUrl(source?.url);
        return href && <a key={id} href={href} target="_blank" rel="noreferrer">{source?.title || id}</a>;
      })}</div>
    </section>)}
    {figures.filter(figure => !figure.section_id || !sectionIds.has(figure.section_id)).map(figure =>
      <ResearchFigure key={figure.url} figure={figure} />)}
    {originals.length > 0 && <details><summary>原文中的其他插图（{originals.length}）</summary>
      <ul>{originals.map(figure => <li key={figure.url}>
        <a href={safeUrl(figure.url)} target="_blank" rel="noreferrer">{figure.caption || "查看原图"}</a>
      </li>)}</ul>
    </details>}
    {!!insight.limitations?.length && <details open><summary>局限与资料缺口</summary><ul>{insight.limitations.map((text,i) => <li key={i}>{text}</li>)}</ul></details>}
    <details><summary>洞察分工与来源</summary>
      {structures.map((section,i) => <p key={i}><strong>{section.heading}</strong> · {section.body}</p>)}
      {(insight.analyzers || []).map((agent,i) => {
        const status = agent.analysis_state || agent.status;
        const citation = agent.citation;
        const url = citation && safeUrl(sources.find(source => source.id === citation.source_id)?.url);
        return <div key={i}>
          <p><strong>{agent.role}</strong> · {roleStatus[status] || status} {agent.question}</p>
          {citation && url && <blockquote>{citation.quote} <a href={url} target="_blank" rel="noreferrer">查看分析依据</a></blockquote>}
        </div>;
      })}
      {sources.map(source => <p key={source.id}><a href={safeUrl(source.url)} target="_blank" rel="noreferrer">{source.title}</a> {source.version}</p>)}
      {insight.visual_tasks?.map((task,i) => <p key={i}>配图用途：{task.purpose} {task.target} {task.reason}</p>)}
    </details>
  </section>;
}

function ReviewNotes({review}: {review: EditorialReview}) {
  return <>{review.reason && <p>{review.reason}</p>}{review.issues?.map((issue,i) =>
    <p key={i}>{[issue.location,issue.problem,issue.requirement].filter(Boolean).join(" · ")}</p>)}</>;
}

function LegacyProductReport({path}: {path: string}) {
  const [open,setOpen] = useState(false);
  const [report,setReport] = useState<Insight | null>(null);
  const [error,setError] = useState("");
  useEffect(() => {
    if (!open || report) return;
    const controller = new AbortController();
    setError("");
    void api<Detail>(path + "&legacy=true", {signal:controller.signal}).then(result => {
      if (!controller.signal.aborted) {
        setReport(result.legacy_insight || null);
        if (!result.legacy_insight) setError("历史正文尚未取得。");
      }
    }).catch(err => {if (!controller.signal.aborted) setError(err.message);});
    return () => controller.abort();
  }, [open, path, report]);
  return <details className="daily-source-excerpt" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>历史洞察（旧流程）</summary>
    {open && (report ? <ResearchReading insight={report} /> : error ? <ErrorLine>{error}</ErrorLine> : <p role="status">正在读取历史版本…</p>)}
  </details>;
}

export function DailyEditorial({entry,board,day,stream=false}: {entry: Entry; board: BoardKey; day: string; stream?: boolean}) {
  const navigate = useNavigate();
  const [detail, setDetail] = useState<Detail>();
  const [busy,setBusy] = useState<"research" | "work" | null>(null);
  const [error,setError] = useState("");
  const [loadError,setLoadError] = useState("");
  const [refresh,setRefresh] = useState(0);
  const reading = useRef<HTMLDivElement>(null);
  const opening = useRef(false);
  const workRequest = useRef<{ref: string; key: string} | null>(null);
  const mounted = useRef(true);
  const path = `/daily/${encodeURIComponent(day)}/insight/${board}?item_id=${encodeURIComponent(entry.id)}`;
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  useEffect(() => {
    let stopped = false;
    let timer = 0;
    const controller = new AbortController();
    async function load() {
      let delay = 25000;
      try {
        const result = await api<Detail>(path, {signal: controller.signal});
        if (!stopped) {setDetail(result); setLoadError("");}
        if (result.requested || result.insight?.status === "running" || editorialActive(result.editorial?.state)) delay = 3000;
      } catch (e) { if (!stopped) setLoadError((e as Error).message); }
      if (!stopped && !stream && !entry.archived_product) timer = window.setTimeout(load, delay);
    }
    void load();
    return () => {stopped = true; controller.abort(); clearTimeout(timer);};
  }, [path, refresh, entry.archived_product, stream]);
  async function research() {
    setError(""); setBusy("research");
    try {
      await send(editorial?.approved_revision_id ? path + "&refresh=true" : path, "POST");
      if (mounted.current) {
        setDetail(prev => ({...prev, insight:prev?.insight || null, blog:prev?.blog || null, requested:true}));
        setRefresh(n => n + 1);
      }
    } catch (e) {if (mounted.current) setError((e as Error).message);}
    finally {if (mounted.current) setBusy(null);}
  }
  async function openWork() {
    const ref = detail?.insight_ref;
    if (opening.current || !ref) return;
    opening.current = true; setError(""); setBusy("work");
    try {
      // Reuse the same key if the request was sent but its response was lost.
      if (workRequest.current?.ref !== ref) workRequest.current = {ref, key: crypto.randomUUID()};
      const work = await send<{id: string}>("/works", "POST", {
        edition_date: day, board, item_id: entry.id, insight_ref: ref, request_key: workRequest.current.key,
      });
      if (mounted.current) navigate(`/works/${encodeURIComponent(work.id)}`);
    } catch (e) {if (mounted.current) setError((e as Error).message);}
    finally {opening.current = false; if (mounted.current) setBusy(null);}
  }
  const editorial = detail?.editorial || entry.editorial;
  const returnedReviews = editorial?.review_history?.filter(review => review.decision === "revise") || [];
  const managed = board === "products" && Boolean(editorial || entry.editorial_version);
  const readable = detail?.insight && (!managed || detail.insight.reading_only || detail.editorial?.approved_revision_id);
  const priorDay = detail?.insight?.reading_only && detail.insight.reused_from;
  const building = detail?.requested || detail?.insight?.status === "running" || editorialActive(editorial?.state);
  const figureCount = reviewedFigures(detail?.insight).length;
  const supplemented = detail?.blog?.web_search?.status === "verified" || !!detail?.insight?.web_research?.results?.length;
  const addedPassage = detail?.blog?.web_search?.status === "verified" ? detail.blog.blocks.find(
    block => block.kind === "paragraph" && block.text.length >= 180 && !entry.content?.includes(block.text)
  ) : undefined;
  const findings = new Map<string, string>();
  for (const result of detail?.insight?.web_research?.results || []) {
    const source = detail?.insight?.sources?.find(s => s.url === result.url);
    const section = source && detail?.insight?.sections?.find(s => s.source_ids?.length === 1 && s.source_ids[0] === source.id && /[\u3400-\u9fff]/.test(s.body));
    const paragraph = section?.body.split(/\n\s*\n/)[0].trim();
    if (paragraph && paragraph.length <= 280) findings.set(result.url, paragraph);
  }
  return <>
    {entry.archived_product && <p className="daily-board-note">这是原产品榜的历史记录。仓库项目现归入 GitHub 热门项目。</p>}
    {!detail && !loadError && <p className="daily-board-empty" role="status">正在读取洞察…</p>}
    {readable && detail?.insight && <div ref={reading}><ResearchReading insight={detail.insight} product={managed} /></div>}
    {priorDay && <p className="daily-board-note">
      本期沿用旧榜，可<Link to={dailyEntryPath(priorDay, board, entry.id)}>查看 {priorDay} 原期详情</Link>，也可以先在创作台整理材料。
    </p>}
    {!readable && (entry.summary_zh || entry.summary) &&
      <section className="daily-reader-guide"><h3>{entry.summary_zh ? "中文导读" : "来源简介"}</h3><p>{entry.summary_zh || entry.summary}</p></section>}
    {detail && !readable && !detail.error && <p className="daily-board-note">{building
      ? "正在准备完整洞察，当前仅展示来源材料。" : "本条的完整洞察尚未就绪。"}</p>}
    {(error || loadError || detail?.error) && <ErrorLine>{error || loadError || detail?.error}</ErrorLine>}
    {!stream && <>
    {detail?.community && <DailyCommunity community={detail.community} />}
    {editorial && <section className="daily-product-editorial">
      <header><h3>产品深读</h3><strong role="status">{entry.archived_product ? "历史记录" :
        editorial.state === "candidate" && readable ? "尚未指定深读" : editorialLabels[editorial.state] || editorial.state}</strong></header>
      {editorial.commission?.question && <p className="daily-research-question">{editorial.commission.question}</p>}
      {editorial.commission?.reason && <p>{editorial.commission.reason}</p>}
      {editorial.state !== "approved" && editorial.approved_revision_id && <p>上方为上一版已通过的报告。</p>}
      {detail?.insight?.reading_only && <p>可先在创作台整理材料。产品深读通过独立审稿后即可生成公众号稿。</p>}
      {Boolean(editorial.progress?.length || editorial.review?.issues?.length || editorial.review?.reason || returnedReviews.length) &&
        <details><summary>研究与审稿记录</summary>
          {!!editorial.progress?.length && <ol>{editorial.progress.map((step,i) => <li key={i}>{step}</li>)}</ol>}
          {returnedReviews.map((review,i) => <details key={i}>
            <summary>第 {i+1} 次退回{review.revision ? ` · 稿件 v${review.revision}` : ""}</summary><ReviewNotes review={review}/>
          </details>)}
          {editorial.review && !(editorial.review.decision === "revise" && returnedReviews.length > 0) &&
            <ReviewNotes review={editorial.review}/>}
        </details>}
    </section>}
    {board === "products" && detail && !managed && !entry.archived_product && <p className="daily-board-note">{detail.insight ? "历史洞察 · " : ""}此条目可指定深读，报告通过独立审稿后即可生成新稿。</p>}
    {Object.entries(detail?.legacy_drafts || {}).map(([role,draft]) => <p key={role}>
      <Link to={`/workbench/${encodeURIComponent(draft.draft_id)}?mode=draft`}>打开已有公众号稿 · {{domain_editor:"领域编辑",practitioner:"实践向作者",technical:"技术解读作者"}[role] || role}</Link>
    </p>)}
    <SearchSupplement blog={detail?.blog?.web_search} passage={addedPassage} product={detail?.insight?.web_research} findings={findings} />
    {readable && entry.summary_zh && <details className="daily-source-excerpt">
      <summary>{supplemented ? "查看采集时的中文导读" : "中文导读"}</summary><p>{entry.summary_zh}</p>
    </details>}
    {!entry.archived_product && <>
    {(loadError || (detail && !detail.insight_ref)) && <p className="daily-board-note" role="status">
      未取得洞察版本。<button className="button" onClick={() => setRefresh(n => n + 1)}>重新读取</button>
    </p>}
    <div className="daily-editorial-actions">
      <Button kind="primary" onClick={() => void openWork()} disabled={busy !== null || !detail?.insight_ref || !!loadError}>
        <FilePenLine size={16}/>{busy === "work" ? "正在打开创作台…" : "开始创作"}
      </Button>
      {(board === "products" || priorDay || detail?.insight?.status !== "ready" || detail?.insight?.visual_refresh_available) && <Button onClick={() => void research()} disabled={!!busy || building}>
        <ScanSearch size={16}/>{board === "products" ? (building ? "正在准备产品深读" : editorial?.approved_revision_id ? "更新洞察" : editorial?.state === "needs_materials" || editorial?.state === "retry" ? "继续深读" : "指定深读") : building ? "正在准备洞察" : priorDay ? "补查本期资料" : detail?.insight?.visual_refresh_available ? "补充官方配图" : detail?.insight ? "补充洞察" : "准备领域洞察"}
      </Button>}
      {figureCount > 0 && <Button onClick={() => reading.current?.querySelector<HTMLElement>(".daily-insight-figure a")?.focus()}>
        查看洞察配图（{figureCount}）
      </Button>}
    </div>
    </>}
    {detail?.blog && <BlogReading blog={detail.blog} />}
    {managed && detail?.has_legacy_report && <LegacyProductReport key={path} path={path} />}
    </>}
  </>;
}
