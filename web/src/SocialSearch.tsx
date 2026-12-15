import { useEffect, useRef, useState } from "react";
import { ExternalLink, LoaderCircle, Search } from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { Button, ErrorLine, Status, useApp } from "./App";
import { api, date, safeUrl, send, sourceDate } from "./api";

type Channel = "xiaohongshu" | "douyin_browser" | "douyin_tikhub";
const channels: Record<Channel, string> = {
  xiaohongshu: "小红书笔记", douyin_browser: "抖音网页版", douyin_tikhub: "抖音 · TikHub",
};
const statusText = {
  ok: "搜索成功", empty: "没有匹配结果", partial: "部分结果", not_configured: "缺少配置",
  login_required: "需要登录或授权", rate_limited: "请求受限", failed: "采集失败",
};
type Result = {
  channel: Channel; query: string; status: keyof typeof statusText; message?: string;
  cache_hit?: boolean; fetched_at?: string;
  items: {title: string; summary: string; author?: string; published_at?: string; url?: string; kind?: string}[];
};
type Login = {status: string; message: string};
type Qr = {logged_in: boolean; image: string};

export default function SocialSearch() {
  const { data, refresh } = useApp();
  const [params, setParams] = useSearchParams();
  const requested = params.get("channel");
  const channel: Channel = requested === "douyin_browser" || requested === "douyin_tikhub" ? requested : "xiaohongshu";
  const paid = channel === "douyin_tikhub";
  const configured = !!data.settings.sources?.douyin?.configured;
  const xhs = data.settings.sources?.xiaohongshu;
  const [query, setQuery] = useState(() => (params.get("q") || "").slice(0, 120));
  const [consent, setConsent] = useState(false);
  const [results, setResults] = useState<Partial<Record<Channel, Result>>>({});
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const [qr, setQr] = useState<Qr | null>(null);
  const [login, setLogin] = useState<Login | null>(null);
  const [key, setKey] = useState("");
  const result = results[channel];

  useEffect(() => {
    if (channel !== "douyin_browser") return;
    let stopped = false;
    let timer: number;
    async function poll() {
      try {
        const value = await api<Login>("/social/douyin/login");
        if (stopped) return;
        setLogin(value);
        if (value.status === "waiting") timer = window.setTimeout(() => void poll(), 2000);
      } catch (err) {
        if (!stopped) setError((err as Error).message);
      }
    }
    void poll();
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [channel, login?.status === "waiting"]);

  async function perform(action: () => Promise<void>) {
    if (inFlight.current) return;
    inFlight.current = true;
    setError(""); setBusy(true);
    try { await action(); }
    catch (err) { setError((err as Error).message); }
    finally { inFlight.current = false; setBusy(false); }
  }
  function search() {
    if (!query.trim() || (paid && (!consent || !configured))) return;
    void perform(async () => {
      setConsent(false);
      setQr(null);
      setResults((old) => ({ ...old, [channel]: undefined }));
      const next = await send<Result>("/social/search", "POST", { channel, query: query.trim(), allow_paid: paid && consent });
      setResults((old) => ({ ...old, [channel]: next }));
    });
  }
  return (
    <div className="x-search-page social-search">
      <div className="page-heading"><div>
        <h1>中文源搜索</h1><p>按关键词查找小红书笔记和抖音视频，每次最多显示 5 条。</p>
      </div></div>
      <section className="x-search-form-panel" aria-label="平台搜索">
        <form onSubmit={(e) => { e.preventDefault(); search(); }}>
          <label htmlFor="social-channel">搜索来源</label>
          <select id="social-channel" value={channel} disabled={busy} onChange={(e) => {
            setParams({channel: e.target.value}); setError(""); setQr(null); setConsent(false); setKey("");
          }}>{Object.entries(channels).map(([id, name]) => <option key={id} value={id}>{name}</option>)}</select>
          <label htmlFor="social-query">关键词</label>
          <div className="x-search-input-row">
            <input id="social-query" placeholder="例如：AI 会议纪要" maxLength={120} value={query} onChange={(e) => setQuery(e.target.value)} disabled={busy} />
            <Button type="submit" kind="primary" disabled={busy || !query.trim() || (paid && (!consent || !configured))}>
              {busy ? <LoaderCircle size={16} /> : <Search size={16} />} 搜索
            </Button>
          </div>
          {paid && <label className="social-consent"><input type="checkbox" checked={consent} disabled={busy || !configured}
            onChange={(e) => setConsent(e.target.checked)} />允许本次搜索使用 TikHub 额度（请求 1 页）</label>}
        </form>
        {channel === "xiaohongshu" && <div className="social-connect">
          <p>使用已登录的小红书服务搜索，并尝试读取首条笔记的正文。</p>
          {xhs?.interval_minutes && <p>建议输入产品名或具体使用场景。同词 {xhs.cache_hours} 小时内复用结果，新搜索至少间隔 {xhs.interval_minutes} 分钟，每 {xhs.window_hours} 小时最多 {xhs.max_searches} 次。</p>}
          {(!data.settings.sources?.xiaohongshu?.configured || result?.status === "not_configured") &&
            <p>首次使用请在项目目录运行 <code>./scripts/build_xhs_source.sh</code>，然后用 <code>./scripts/start_xhs_source.sh</code> 启动服务。在 <code>.insight/app/config/.env</code> 设置 <code>XIAOHONGSHU_API_BASE=http://127.0.0.1:18060</code>。</p>}
          <Button type="button" disabled={busy} onClick={() => void perform(async () => {
            setQr(null); setQr(await send<Qr>("/social/xiaohongshu/login-qr", "POST"));
          })}>{qr?.image ? "刷新登录二维码" : "小红书扫码登录"}</Button>
          {qr?.logged_in && <p role="status">小红书已登录，可以搜索。</p>}
          {qr?.image && <div role="status"><img className="social-qr" src={qr.image} alt="小红书登录二维码" />
            <p>用小红书 App 扫码并确认，然后点击搜索。二维码过期可刷新。</p></div>}
        </div>}
        {channel === "douyin_browser" && <div className="social-connect">
          <p>使用独立浏览器会话读取抖音搜索页。首次使用或登录过期时，可在本机浏览器完成登录。</p>
          <Button disabled={busy || login?.status === "waiting"} onClick={() => void perform(async () => {
            setLogin(await send<Login>("/social/douyin/login", "POST"));
          })}>打开抖音登录窗口</Button>
          {login && login.status !== "idle" && <p role="status">{login.message}</p>}
        </div>}
        {paid && <details className="social-connect" open={!configured || undefined}>
          <summary>{configured ? "更新 TikHub 凭证" : "配置 TikHub 凭证"}</summary>
          <form onSubmit={(e) => { e.preventDefault(); void perform(async () => {
            await send("/settings", "PUT", {tikhub_api_key: key.trim()}); setKey(""); await refresh();
          }); }}>
            <label htmlFor="tikhub-key">TikHub API Key</label>
            <div className="x-search-input-row"><input id="tikhub-key" type="password" autoComplete="new-password" maxLength={4000}
              value={key} onChange={(e) => setKey(e.target.value)} placeholder="输入 TikHub 签发的密钥" />
              <Button disabled={busy || !key.trim()} type="submit">保存密钥</Button></div>
          </form>
        </details>}
        {busy && <p role="status">正在连接，请稍候…</p>}
        {error && <ErrorLine>{error}</ErrorLine>}
      </section>
      {result && <section className="social-results" aria-live="polite" aria-label="搜索结果">
        <h2>{result.query} <Status status={result.status === "ok" ? "green" : "amber"}>{statusText[result.status]}</Status></h2>
        <p>{channels[result.channel]}{result.items.length > 0 && ` · ${result.items.length} 条`}</p>
        {result.fetched_at && <p>{result.cache_hit ? "复用上次搜索" : "采集时间"} · {date(result.fetched_at, true)}</p>}
        {result.message && <p>{result.message}</p>}
        {result.items.map((item, i) => <article className="x-post" key={item.url || i}>
          <small>{item.kind === "detail" ? "笔记正文摘录" : item.kind === "video" ? "视频描述" : "笔记卡片"}{item.author && ` · ${item.author}`}{item.published_at && ` · ${sourceDate(item.published_at)}`}</small>
          <h3>{item.title}</h3>{item.summary && item.summary !== item.title && <p>{item.summary}</p>}
          {safeUrl(item.url) && <a href={safeUrl(item.url)} target="_blank" rel="noreferrer">打开原文 <ExternalLink size={13}/></a>}
        </article>)}
      </section>}
    </div>
  );
}
