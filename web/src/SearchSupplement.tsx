import { ExternalLink } from "lucide-react";
import { safeUrl } from "./api";
import type { BlogWebSearch, ProductWebResearch } from "./types";
import "./search-supplement.css";

const timestamp = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", month: "long", day: "numeric", hour: "2-digit", minute: "2-digit",
  hourCycle: "h23",
});

export function SearchSupplement({ blog, product, passage, findings }: {
  blog?: BlogWebSearch; product?: ProductWebResearch; passage?: {text: string; zh?: string};
  findings?: ReadonlyMap<string, string>;
}) {
  const record = blog || product;
  if (!record || record.provider !== "codex_live") return null;
  const instant = Date.parse(record.searched_at || "");
  const when = Number.isFinite(instant) ? timestamp.format(instant) : "";
  const blogUrl = safeUrl(blog?.url);
  const foundArticle = blog?.status === "verified" && blogUrl && !!blog.block_count && !!blog.body_chars;
  const sources = (product?.results || []).filter(item => safeUrl(item.url) && item.excerpt);
  if (!foundArticle && !sources.length) {
    return <details className="search-supplement search-supplement-status">
      <summary>网页补采记录{when && ` · ${when}`}</summary>
      <p>{record.error || "本次搜索尚未补到可核对的原文。"}</p>
    </details>;
  }
  return <section className="search-supplement" aria-label="实时搜索补采">
    <header><h3>{foundArticle ? "补采到的官方正文" : "网页补充证据"}</h3>
      <small>Codex 实时搜索{when && ` · ${when}（北京）`}</small></header>
    {foundArticle && <>
      <p>{blog.previous_scope === "excerpt" && blog.previous_chars !== undefined
        ? `此前仅有 ${blog.previous_chars.toLocaleString("zh-CN")} 字符的节选。`
        : blog.previous_scope === "full" ? "已重新核对同篇官方原文。" : ""}
        本次读取了 {blog.block_count} 个内容块，共 {blog.body_chars?.toLocaleString("zh-CN")} 字符。</p>
      <a href={blogUrl} target="_blank" rel="noreferrer">{blog.title || "查看补采原文"} <ExternalLink size={13} /></a>
      {(passage?.text || blog.excerpt) && <blockquote>{passage?.zh || passage?.text || blog.excerpt}</blockquote>}
    </>}
    {sources.map(item => <div className="search-evidence" key={item.url}>
      <a href={safeUrl(item.url)} target="_blank" rel="noreferrer">{item.title || item.url} <ExternalLink size={13} /></a>
      {findings?.get(item.url) && <p>{findings.get(item.url)}</p>}
      <blockquote>{item.excerpt.length > 380 ? `${item.excerpt.slice(0, 380).trimEnd()}…` : item.excerpt}</blockquote>
      {item.excerpt.length > 380 && <details><summary>展开本次保存的原文片段</summary><p>{item.excerpt}</p></details>}
    </div>)}
  </section>;
}
