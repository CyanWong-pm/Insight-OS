import { ExternalLink } from "lucide-react";
import { safeUrl } from "./api";
import { displayDate } from "./dailyDate";

const kinds = {maker: "作者自述", comment: "社区评论", article: "相关文章", video: "相关视频", discussion: "讨论帖"};
const states = {ok: "已检索", empty: "未找到匹配内容", partial: "部分完成", failed: "检索失败"};
type Sample = {
  platform: string; kind: keyof typeof kinds; author?: string; published_at?: string;
  title: string; excerpt: string; url: string;
};
export type Community = {
  checked_at: string; days: number; items: Sample[];
  sources: {name: string; status: keyof typeof states; count: number}[];
};

function Samples({items}: {items: Sample[]}) {
  return <ul>{items.map((item, index) =>
    <li key={`${item.url}-${index}`}>
      <div className="daily-community-meta">
        <strong>{item.platform}</strong>
        <span>{kinds[item.kind]}</span>
        {item.author && <span>{item.author}</span>}
        {item.published_at && <time dateTime={item.published_at}>{displayDate(item.published_at)}</time>}
      </div>
      {item.excerpt && <p>{item.excerpt}</p>}
      <a href={safeUrl(item.url)} target="_blank" rel="noreferrer">
        {item.title && item.title !== item.excerpt ? item.title : "查看原文"} <ExternalLink size={12} aria-hidden />
      </a>
    </li>
  )}</ul>;
}

export function DailyCommunity({community}: {community: Community}) {
  const {sources, days, checked_at} = community;
  const items = community.items.filter(item => safeUrl(item.url) && (item.excerpt || item.title));
  if (!sources.length && !items.length) return null;
  const incomplete = sources.some(source => source.status === "failed" || source.status === "partial");
  const unavailable = sources.length > 0 && sources.every(source => source.status === "failed");
  const emptyMessage = unavailable ? "本次检索失败，暂时无法查看相关讨论。"
    : incomplete ? "已检索的来源中未找到匹配内容，部分来源尚未查完。" : "本次检索未找到直接相关的讨论。";
  const preview = 2;
  return <section className="daily-community" aria-label="原文之外的讨论">
    <header>
      <h3>原文之外的讨论</h3>
      <span>近 {days} 天{items.length > 0 && ` · ${items.length} 条`}</span>
    </header>
    {items.length ? <>
      <p>以下为公开样本，仅代表各自的观点。</p>
      <Samples items={items.slice(0, preview)} />
      {items.length > preview && <details>
        <summary>其余 {items.length - preview} 条讨论与报道</summary>
        <Samples items={items.slice(preview)} />
      </details>}
    </> : <p>{emptyMessage}</p>}
    {sources.length > 0 && <details className="daily-community-coverage">
      <summary>检索记录{incomplete && !unavailable && " · 部分来源未完成"}</summary>
      <p>检索于 <time dateTime={checked_at}>{displayDate(checked_at, true)}</time>（北京时间）</p>
      <ul>{sources.map(source => <li key={source.name}>
        {source.name} · {states[source.status]}{source.count > 0 && ` · ${source.count} 条`}
      </li>)}</ul>
    </details>}
  </section>;
}
