import { useState } from 'react';
import { safeUrl } from './api';
import { VisualSource } from './VisualSource';
import { Button } from './App';
import type { ProductInsightRevision, SourceRef, ReadingBlock, InsightAsset, InsightGap, InsightPlan } from './types';

// Compatibility is confined to presentation copies; persisted revisions stay immutable.
export const displayText = (value: unknown): string => typeof value === 'string' ? value : '';
export const displayStrings = (value: unknown): string[] =>
  typeof value === 'string' ? (value.trim() ? [value] : []) : Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : [];
export const displayRecords = <T,>(value: unknown): T[] =>
  Array.isArray(value) ? value.filter(item => item !== null && typeof item === 'object' && !Array.isArray(item)) as T[] : [];
const refs = (value: unknown): SourceRef[] => displayRecords<SourceRef>(value).filter(ref =>
  typeof ref.material_snapshot_id === 'string' && typeof ref.source_id === 'string' &&
  (ref.passage_id == null || typeof ref.passage_id === 'string'));
export type InsightSourceSelection = SourceRef & { passage_ids?: string[] };
export function cleanReadingCitations(value: string): string {
  const code = /^(?:S\d+(?:-Q\d+)?|D\d+)$/;
  return value
    .replace(/\[(?:S\d+(?:-Q\d+)?|D\d+)\]\(#[^)]+\)/g, '')
    .replace(/[（(]([^()（）]*)[）)]/g, (whole, inside: string) => {
      const parts = inside.split(/[，,、;；]/).map(part => part.trim());
      if (!parts.some(part => code.test(part))) return whole;
      const kept = parts.filter(part => !code.test(part)).join('，');
      return kept ? `${whole[0]}${kept}${whole[whole.length - 1]}` : '';
    })
    .replace(/[\[【](?:S\d+(?:-Q\d+)?|D\d+)[\]】]/g, '')
    .replace(/`S\d+-Q\d+`/g, '')
    .replace(/(^|[^A-Za-z0-9])S\d+-Q\d+(?=$|[^A-Za-z0-9])/g, '$1')
    .replace(/[ \t]+([，。；、])/g, '$1');
}

export function productReadingCopy(value: unknown): string {
  const text = displayText(value).trim();
  return /读完.{0,12}(判断|理解|知道|了解)|阅读承诺|阅读目标|本文将|本节将/.test(text) ? '' : cleanReadingCitations(text);
}
export function productIntro(revision: ProductInsightRevision): string {
  const summary = productReadingCopy(revision.summary_zh);
  if (summary) return cleanReadingCitations(summary);
  const first = revision.blocks.find(block => displayText(block.body_md).trim());
  const paragraph = displayText(first?.body_md).split(/\n\s*\n/).find(part => part.trim() && !/^\s*(#|\|)/.test(part)) || '';
  const excerpt = paragraph.replace(/!\[[^\]]*\]\([^)]*\)/g, '').replace(/\[([^\]]+)\]\([^)]*\)/g, '$1').replace(/\*\*|^[-*] |^\d+[.)、] /gm, '').replace(/\n/g, ' ').trim();
  return cleanReadingCitations(productReadingCopy(excerpt)).slice(0, 320);
}

export function normalizeInsightRevision(value: ProductInsightRevision): ProductInsightRevision {
  const plan = value.plan && typeof value.plan === 'object' && !Array.isArray(value.plan) ? value.plan : {} as InsightPlan;
  return { ...value, title: displayText(value.title), adopted_asset_ids: displayStrings(value.adopted_asset_ids),
    blocks: displayRecords<ReadingBlock>(value.blocks).filter(item => displayText(item.id)).map(block => ({ ...block,
      id: displayText(block.id), kind: displayText(block.kind) as ReadingBlock['kind'], title: displayText(block.title),
      reader_question: displayText(block.reader_question), body_md: displayText(block.body_md),
      omission_reason: displayText(block.omission_reason), limitations: displayStrings(block.limitations),
      asset_refs: displayStrings(block.asset_refs), source_refs: refs(block.source_refs),
    })),
    assets: displayRecords<InsightAsset>(value.assets).filter(item => displayText(item.id)).map(asset => ({ ...asset,
      id: displayText(asset.id), kind: displayText(asset.kind), content_role: displayText(asset.content_role),
      url: displayText(asset.url), origin_page_url: displayText(asset.origin_page_url),
      caption_zh: displayText(asset.caption_zh), alt_zh: displayText(asset.alt_zh), purpose: displayText(asset.purpose),
      rights_note: displayText(asset.rights_note), limitations: displayStrings(asset.limitations),
    })),
    gaps: displayRecords<InsightGap>(value.gaps).filter(item => displayText(item.id)).map(gap => ({ ...gap,
      id: displayText(gap.id), question: displayText(gap.question), reason: displayText(gap.reason),
    })),
    plan: { ...plan, angle: displayText(plan.angle), reader: displayText(plan.reader), reader_promise: displayText(plan.reader_promise),
      questions: displayStrings(plan.questions),
      preliminary_claims: displayRecords<InsightPlan['preliminary_claims'][number]>(plan.preliminary_claims).filter(item => displayText(item.id)).map(item => ({ ...item, id: displayText(item.id), text: displayText(item.text) })),
      block_plan: displayRecords<InsightPlan['block_plan'][number]>(plan.block_plan).filter(item => displayText(item.id)).map(item => ({ ...item, id: displayText(item.id), title: displayText(item.title), core_content: displayText(item.core_content) })),
      followup_tasks: displayRecords<InsightPlan['followup_tasks'][number]>(plan.followup_tasks).filter(item => displayText(item.id)).map(item => ({ ...item, id: displayText(item.id), question: displayText(item.question), status: displayText(item.status), reason: displayText(item.reason) })),
      visual_tasks: displayRecords<InsightPlan['visual_tasks'][number]>(plan.visual_tasks).filter(item => displayText(item.id)).map(item => ({ ...item, id: displayText(item.id), purpose: displayText(item.purpose), status: displayText(item.status), reason: displayText(item.reason), fallback: displayText(item.fallback) })),
      omissions: displayRecords<InsightPlan['omissions'][number]>(plan.omissions).filter(item => displayText(item.topic) || displayText(item.reason)).map(item => ({ ...item, topic: displayText(item.topic), reason: displayText(item.reason) })),
    },
  };
}

// Only the registry's same-origin endpoint may serve adopted reading media.
export function insightAssetUrl(value: string | null) {
  if (!value || !/^\/api\/assets\/[a-zA-Z0-9_.-]+$/.test(value)) return undefined;
  return value;
}
function Figure({ asset }: { asset: ProductInsightRevision['assets'][number] }) {
  const [failed, setFailed] = useState(false);
  const url = insightAssetUrl(asset.url);
  if (!url || failed) return <p className="insight-gap">图片未能载入：{asset.purpose || asset.caption_zh}。请以邻近文字和来源为准。</p>;
  return <figure className="insight-figure">
    <a href={url} target="_blank" rel="noopener noreferrer" aria-label={`查看完整图片：${asset.alt_zh}`}><img src={url} alt={asset.alt_zh} loading="lazy" onError={() => setFailed(true)} /></a>
    <figcaption>{cleanReadingCitations(asset.caption_zh)}
      <VisualSource kind={asset.kind} page={asset.origin_page_url} video={asset.capture?.video_url} seconds={asset.capture?.timestamp_seconds} />
      {asset.rights_note && <span>{asset.rights_note}</span>}
      {asset.limitations.map((text, i) => <span key={i}>{cleanReadingCitations(text)}</span>)}
    </figcaption>
  </figure>;
}
export function InsightMarkdown({ text }: { text: string }) {
  const inline = (line: string) => line.split(/(\*\*[^*]+\*\*|\[[^\]]+\]\(https?:\/\/[^)]+\))/g).map((part, i) => {
    const link = part.match(/^\[([^\]]+)\]\((https?:\/\/[^)]+)\)$/);
    return link ? <a key={i} href={safeUrl(link[2])} target="_blank" rel="noopener noreferrer">{link[1]}</a> : part.startsWith('**') ? <strong key={i}>{part.slice(2, -2)}</strong> : part;
  });
  return <div className="markdown">{cleanReadingCitations(text).split(/\n\s*\n/).filter(Boolean).map((part, i) => {
    const lines = part.split('\n');
    if (lines.length > 1 && lines.every(line => /^\|.*\|$/.test(line.trim()))) {
      const rows = lines.filter(line => !/^\|?[\s:|-]+\|?$/.test(line));
      return <div className="insight-table" key={i}><table><tbody>{rows.map((line, row) => <tr key={row}>{line.trim().slice(1, -1).split('|').map((cell, col) => row === 0 ? <th key={col}>{inline(cell.trim())}</th> : <td key={col}>{inline(cell.trim())}</td>)}</tr>)}</tbody></table></div>;
    }
    if (lines.every(line => /^\d+[.)、] /.test(line))) return <ol key={i}>{lines.map((line, j) => <li key={j}>{inline(line.replace(/^\d+[.)、] /, ''))}</li>)}</ol>;
    if (lines.every(line => /^[-*] /.test(line))) return <ul key={i}>{lines.map((line, j) => <li key={j}>{inline(line.slice(2))}</li>)}</ul>;
    if (/^#{1,6} /.test(part)) return <h3 key={i}>{inline(part.replace(/^#{1,6} /, ''))}</h3>;
    return <p key={i}>{inline(part)}</p>;
  })}</div>;
}
export function InsightBlocks({ revision: rawRevision, onSource, sourceLabels = {} }: { revision: ProductInsightRevision; onSource?: (ref: InsightSourceSelection) => void; sourceLabels?: Record<string, string> }) {
  const revision = normalizeInsightRevision(rawRevision);
  return <div className="insight-blocks">{revision.blocks.map(block => {
    const images = revision.assets.filter(asset => block.asset_refs.includes(asset.id) && revision.adopted_asset_ids.includes(asset.id) && asset.verification_status === 'verified' && ['selected', 'embedded'].includes(asset.adoption_status) && asset.inspection?.result === 'accepted' && asset.inspection.file_sha256 === asset.sha256 && insightAssetUrl(asset.url));
    const grouped = new Map<string, SourceRef[]>();
    block.source_refs.forEach(ref => {
      const key = `${ref.material_snapshot_id}:${ref.source_id}`;
      grouped.set(key, [...(grouped.get(key) || []), ref]);
    });
    return <section key={block.id} className={`insight-block insight-${block.kind}`}>
      <h2>{block.title}</h2>
      <InsightMarkdown text={block.body_md} />
      {images.map(asset => <Figure key={asset.id} asset={asset} />)}
      {(block.visual_state === 'missing' || (block.kind === 'figure' && !images.length)) && <p className="insight-gap">{block.omission_reason || '尚无核对后可采用的图片；当前解释以文字和原始资料为准。'}</p>}
      {block.limitations.map((text, i) => <p className="insight-gap" key={i}>{cleanReadingCitations(text)}</p>)}
      <div className="insight-citations">{Array.from(grouped.entries()).map(([key, sourceRefs]) => <Button key={key} onClick={() => onSource?.({ ...sourceRefs[0], passage_ids: Array.from(new Set(sourceRefs.map(ref => ref.passage_id).filter((id): id is string => Boolean(id)))) })}>{sourceLabels[key] || '查看出处'}</Button>)}</div>
    </section>;
  })}</div>;
}
