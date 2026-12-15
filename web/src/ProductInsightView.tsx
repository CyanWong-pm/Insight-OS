import { useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { editorialLabels, productEditionPath, type ProductEditionRef } from './productEditorial';
import { Button, Empty, ErrorLine, Modal, Status, useApp } from './App';
import { CandidateBreakdown } from './CandidateBrief';
import { SearchSupplement } from './SearchSupplement';
import { InsightBlocks, normalizeInsightRevision, displayRecords, displayStrings, displayText, productIntro } from './InsightBlocks';
import type { InsightSourceSelection } from './InsightBlocks';
import { active, api, date, send, safeUrl } from './api';
import type { Job, MaterialSnapshot, ProductInsightData, ProductInsightRevision, InsightRevisionSummary, SnapshotSource } from './types';

export function insightJobText(job?: Job) {
  if (!job) return '正在整理公开资料';
  if (job.status === 'cancelled') return '已取消准备';
  if (job.status === 'failed') return '准备受阻';
  if (job.status === 'completed') return job.result?.reason_code === 'budget_exhausted' ? '本轮预算已用尽' : '本轮准备结束';
  if (job.status === 'queued') return '排队准备';
  return job.message || ({ collection: '读取基础资料', planning: '组织洞察', followup: '补查关键问题', writing: '组织产品介绍', media: '核查图片' }[job.phase] || '正在准备产品介绍');
}
export function ProductInsightView({ candidateId, onDisplayedRevision, onProductEdition }: { candidateId: string; onDisplayedRevision?: (id: string | null | undefined) => void; onProductEdition?: (ref: ProductEditionRef | undefined) => void }) {
  const { data, refresh } = useApp();
  const candidate = data.candidates.find(c => c.id === candidateId);
  const [params, setParams] = useSearchParams();
  const historyId = params.get('insight');
  const [view, setView] = useState<ProductInsightData | null>(null);
  const [revision, setRevision] = useState<ProductInsightRevision | null>(null);
  const [loadedFor, setLoadedFor] = useState('');
  const [error, setError] = useState('');
  const [reload, setReload] = useState(0);
  const [busy, setBusy] = useState(false);
  const lock = useRef(false);
  const lastRound = useRef('');
  const [angle, setAngle] = useState('');
  const [urls, setUrls] = useState('');
  const [visuals, setVisuals] = useState(false);
  const [source, setSource] = useState<InsightSourceSelection | null>(null);
  const [material, setMaterial] = useState<MaterialSnapshot | null>(null);
  const [materialError, setMaterialError] = useState('');
  const job = data.jobs.filter(j => j.candidate_id === candidateId && j.kind === 'product_insight').sort((a, b) => b.created_at.localeCompare(a.created_at))[0];
  const pointer = `${candidate?.latest_insight_revision_id || ''}:${candidate?.pinned_insight_revision_id || ''}:${candidate?.insight_pin_version || 0}`;
  const loadKey = `${candidateId}:${historyId || ''}`;
  const displayed = loadedFor === loadKey ? revision : null;
  const edition = data.product_editions?.[candidateId] || view?.daily_editorial;
  useEffect(() => {
    let cancelled = false;
    setError('');
    void (async () => {
      try {
        const next = await api<ProductInsightData>(`/candidates/${encodeURIComponent(candidateId)}/insight`);
        const selected = historyId ? await api<ProductInsightRevision>(`/candidates/${encodeURIComponent(candidateId)}/insight/revisions/${encodeURIComponent(historyId)}`) : next.current;
        if (!cancelled) { setView({ ...next, available: displayRecords<InsightRevisionSummary>(next.available).filter(item => displayText(item.id)).map(item => ({ ...item, id: displayText(item.id), title: displayText(item.title), created_at: displayText(item.created_at) })) }); setRevision(selected ? normalizeInsightRevision(selected) : null); setLoadedFor(loadKey); }
      } catch (e) { if (!cancelled) setError((e as Error).message); }
    })();
    return () => { cancelled = true; };
  }, [candidateId, historyId, pointer, reload]);
  useEffect(() => { onDisplayedRevision?.(loadedFor === loadKey && !error ? revision?.id || null : undefined); }, [displayed?.id, loadedFor, loadKey, error, onDisplayedRevision]);
  useEffect(() => { onProductEdition?.(loadedFor === loadKey ? edition : undefined); }, [edition, loadedFor, loadKey, onProductEdition]);
  useEffect(() => { setAngle(''); setUrls(''); setSource(null); }, [candidateId]);
  const snapshotToRead = source?.material_snapshot_id || displayed?.material_snapshot_id;
  useEffect(() => {
    if (!snapshotToRead) return;
    let cancelled = false;
    setMaterial(null); setMaterialError('');
    void api<MaterialSnapshot>(`/material-snapshots/${encodeURIComponent(snapshotToRead)}`).then(value => { if (!cancelled) setMaterial({ ...value, limitations: displayStrings(value.limitations), sources: displayRecords<SnapshotSource>(value.sources).filter(item => displayText(item.id)).map(item => ({ ...item,
      id: displayText(item.id), title: displayText(item.title), url: displayText(item.url), excerpt: displayText(item.excerpt),
      source_date: displayText(item.source_date), fetched_at: displayText(item.fetched_at), attribution: displayText(item.attribution),
      passages: displayRecords<{ id: string; text: string }>(item.passages).filter(item => displayText(item.id)).map(p => ({ id: displayText(p.id), text: displayText(p.text) })),
    })) }); }).catch(e => { if (!cancelled) setMaterialError(e.message); });
    return () => { cancelled = true; };
  }, [snapshotToRead]);
  async function mutate(action: () => Promise<unknown>) {
    if (lock.current) return;
    lock.current = true; setBusy(true); setError('');
    try { await action(); await refresh(); setReload(value => value + 1); }
    catch (e) { setError((e as Error).message); }
    finally { lock.current = false; setBusy(false); }
  }
  function requestRound() {
    const sourceUrls = urls.split(/\n/).map(value => value.trim()).filter(Boolean);
    if (sourceUrls.length > 5 || sourceUrls.some(url => !safeUrl(url))) { setError('请提供最多五条有效的公开 HTTP(S) 链接。'); return; }
    const signature = JSON.stringify([candidateId, job?.id, angle.trim(), sourceUrls, visuals]);
    if (lock.current || lastRound.current === signature) return;
    lastRound.current = signature;
    void mutate(async () => {
      try { return await send(`/candidates/${encodeURIComponent(candidateId)}/insight`, 'POST', { angle: angle.trim() || null, source_urls: sourceUrls, requested_visuals: visuals, request_key: crypto.randomUUID() }); }
      catch (error) { lastRound.current = ''; throw error; }
    });
  }
  function showRevision(id: string | null) {
    const next = new URLSearchParams(params);
    if (id) next.set('insight', id); else next.delete('insight');
    setParams(next);
  }
  const exhausted = displayed?.gaps.some(g => g.reason_code === 'budget_exhausted') || job?.result?.reason_code === 'budget_exhausted';
  const checkpointBudget = job?.checkpoint.budget_used as { page_requests?: number; model_calls?: number } | undefined;
  const budgetLeft = Boolean(job?.options?.budget && checkpointBudget && (checkpointBudget.page_requests || 0) < job.options.budget.max_page_requests && (checkpointBudget.model_calls || 0) < job.options.budget.max_model_calls);
  const networkFailure = /network|timeout|http|connect|网络|超时|连接/i.test(job?.error || '');
  const selectedSource = material?.sources.find(item => item.id === source?.source_id);
  const selectedPassages = new Set(source?.passage_ids || (source?.passage_id ? [source.passage_id] : []));
  const labels: Record<string, string> = {};
  material?.sources.forEach(item => {
    labels[`${material.id}:${item.id}`] = ({ homepage: '官网首页', docs: '官方文档', pricing: '定价说明', about: '官方介绍', community_post: '社区讨论', community_comment: '社区讨论', maker_statement: '制作者说明', repository: '代码仓库', launch_record: '发布记录' })[item.kind] || item.title || '公开来源';
  });
  return <div className="product-insight-view">
    {edition && <section className="daily-product-editorial">
      <header><h3>本期产品深读</h3><strong>{editorialLabels[edition.state] || edition.state}</strong></header>
      <p><Link to={productEditionPath(edition)}>打开本期洞察与审稿记录</Link></p>
      {displayed && (historyId ? <p>下方为产品工作区保存的历史资料版本。</p> :
        <Button onClick={() => showRevision(displayed.id)}>阅读工作区历史资料 v{displayed.revision}</Button>)}
    </section>}
    {error && <ErrorLine action={<Button disabled={busy} onClick={() => setReload(value => value + 1)}>重新读取</Button>}>{error}</ErrorLine>}
    {(!edition || historyId) && job && (job.status !== 'completed' || exhausted || job.error) && <div className="insight-job" aria-live="polite"><Status status={job.status === 'failed' ? 'amber' : ''}>{insightJobText(job)}</Status>
      {active(job.status) && <Button disabled={busy} onClick={() => void mutate(() => send(`/jobs/${job.id}/cancel`, 'POST'))}>取消本产品准备</Button>}
      {job.status === 'failed' && !exhausted && (job.retryable ?? (budgetLeft && networkFailure)) && <Button disabled={busy} onClick={() => void mutate(() => send(`/jobs/${job.id}/retry`, 'POST'))}>重试本轮读取</Button>}
      {job.error && <p>{job.error}</p>}
    </div>}
    {loadedFor !== loadKey ? (!error && <p role="status">正在读取产品介绍…</p>) : edition && !historyId ? null : displayed ? <>
      <header className="insight-heading"><div className="insight-meta"><span>介绍 v{displayed.revision}</span><time>{date(displayed.created_at)}</time><Status>{displayed.reading_status === 'ready' ? '文字可读' : displayed.reading_status === 'partial' ? '可阅读，资料有缺口' : '关键材料待补'}</Status><Status>{displayed.adopted_asset_ids.length > 0 ? `已采用 ${displayed.adopted_asset_ids.length} 张配图` : ({ not_needed: '无需配图', pending: '图片准备中', ready: '图片已核对采用', partial: '部分图片待补', unavailable: '暂无可采用图片' })[displayed.media_status]}</Status></div>
        <h2>{displayed.title}</h2>{productIntro(displayed) && <p className="insight-summary">{productIntro(displayed)}</p>}
      </header>
      {(historyId || view?.pinned_revision_id) && candidate?.latest_insight_revision_id !== displayed.id && <p className="insight-gap">当前保留此版本，有新版可读。<Button onClick={() => showRevision(candidate?.latest_insight_revision_id || null)}>查看新版</Button></p>}
      {material?.id === displayed.material_snapshot_id && <SearchSupplement product={material.web_research} />}
      <InsightBlocks revision={displayed} onSource={setSource} sourceLabels={labels} />
      {!!displayed.gaps.length && <section className="insight-gaps"><h2>仍需确认的边界</h2>{displayed.gaps.map(gap => <div key={gap.id}><strong>{gap.question}</strong><p>{gap.reason}</p></div>)}</section>}
      <details className="material-details"><summary>这份介绍怎样组织</summary><p>阅读目标：{displayed.plan.reader_promise}</p><p>阅读角度：{displayed.plan.angle}</p><p>面向读者：{displayed.plan.reader}</p><ul>{displayed.plan.questions.map((q, i) => <li key={i}>{q}</li>)}</ul>
        {displayed.plan.preliminary_claims.map(claim => <p key={claim.id}>{claim.kind === 'inference' ? '编辑判断' : '资料所述'}：{claim.text}</p>)}
        {displayed.plan.block_plan.map(block => <p key={block.id}><strong>{block.title}</strong>：{block.core_content}</p>)}
        {displayed.plan.followup_tasks.map(task => <p key={task.id}>补查：{task.question} · {({ planned: '待执行', completed: '已完成', failed: '未完成', omitted: '已省略' })[task.status] || '待确认'}。{task.reason}</p>)}
        {displayed.plan.visual_tasks.map(task => <p key={task.id}>图片任务：{task.purpose} · {({ planned: '待准备', ready: '已就绪', missing: '缺少素材', omitted: '已省略' })[task.status] || '待确认'}。{task.reason} {task.fallback && `替代说明：${task.fallback}`}</p>)}
        {displayed.plan.omissions.map((item, i) => <p key={i}>省略 {item.topic}：{item.reason}</p>)}
      </details>
      <details className="material-details"><summary>原始资料与洞察版本</summary><Button onClick={() => setSource({ material_snapshot_id: displayed.material_snapshot_id, source_id: '', passage_id: null })}>查看这版冻结资料</Button>
        {view?.available.map(item => <div className="insight-version" key={item.id}><span>v{item.revision} · {date(item.created_at)} · {item.title}</span><Button disabled={item.id === displayed.id} onClick={() => showRevision(item.id)}>阅读此版</Button></div>)}
        <Button disabled={busy || view?.pinned_revision_id === displayed.id} onClick={() => void mutate(() => send(`/candidates/${candidateId}/insight/pin`, 'PUT', { revision_id: displayed.id }))}>固定此版为默认</Button>
        {view?.pinned_revision_id && <Button disabled={busy} onClick={() => void mutate(async () => { await send(`/candidates/${candidateId}/insight/pin`, 'PUT', { revision_id: null }); showRevision(null); })}>跟随最新版本</Button>}
      </details>
    </> : candidate && !historyId ? <><p className="insight-gap">尚未发布 V3 洞察。以下为已保存的采集阶段资料。</p><CandidateBreakdown candidate={candidate} /></> : <Empty title="这版介绍暂不可读" />}
    {!edition && <details className="material-details"><summary>{exhausted ? '缩小角度 / 新一轮研究' : '调整介绍角度或补充链接'}</summary>
      <p>{exhausted ? '本轮预算已用尽。缩小问题或补充公开资料后，可以开始有独立预算的新一轮。' : '提交后为当前产品启动一轮准备，保留已有介绍和文章。'}</p>
      <form onSubmit={event => { event.preventDefault(); requestRound(); }}>
        <label>希望重点讲清的问题<textarea maxLength={1000} rows={3} value={angle} onChange={event => setAngle(event.target.value)} placeholder="例如：一次真实任务的输入、操作与审批边界" /></label>
        <label>补充公开来源（每行一条，最多五条）<textarea rows={3} value={urls} onChange={event => setUrls(event.target.value)} placeholder="https://…/docs" /></label>
        <label className="insight-check"><input type="checkbox" checked={visuals} onChange={event => setVisuals(event.target.checked)} />优先补找能解释操作或结果的画面</label>
        <Button type="submit" kind="primary" disabled={busy || Boolean(job && active(job.status))}>{busy ? '正在提交…' : exhausted ? '开始新一轮研究' : '提交新一轮准备'}</Button>
      </form>
    </details>}
    {source && <Modal title="这版介绍的原始资料" onClose={() => setSource(null)}><div className="insight-source-drawer">
      {materialError && <ErrorLine>{materialError}</ErrorLine>}{!material && !materialError && <p>正在读取冻结资料…</p>}
      {material && <><p className="insight-meta">资料取得于 {date(material.created_at)} · 仅代表公开材料，非亲测</p>
        {source.source_id && !selectedSource && <ErrorLine>这条引用在冻结资料中不存在，无法提供依据。</ErrorLine>}
        {(source.source_id ? selectedSource ? [selectedSource] : [] : material.sources).map(item => <section key={item.id} className="source-item"><h3>{item.title}</h3><p className="insight-meta">{({ official_statement: '官方说明', maker_statement: '制作者陈述', community_sample: '社区样本', repository_record: '仓库记录', unknown: '身份未知' })[item.attribution] || '身份未知'} · 采集 {date(item.fetched_at)} · 来源日期 {item.source_date || '未知'}{item.truncated && ' · 原文已截断'}</p>
          {selectedPassages.size ? [...selectedPassages].every(id => item.passages.some(p => p.id === id)) ? item.passages.filter(p => selectedPassages.has(p.id)).map(p => <blockquote key={p.id}>{p.text}</blockquote>) : <ErrorLine>该片段不存在，不能将其他原文作为替代依据。</ErrorLine> : <><blockquote>{item.excerpt}</blockquote><details><summary>已保存原文片段</summary>{item.passages.map(p => <blockquote key={p.id}>{p.text}</blockquote>)}</details></>}
          {safeUrl(item.url) && <a href={safeUrl(item.url)} target="_blank" rel="noopener noreferrer">打开原始页面</a>}
        </section>)}{material.limitations.map((text, i) => <p className="insight-gap" key={i}>{text}</p>)}</>}
    </div></Modal>}
  </div>;
}
