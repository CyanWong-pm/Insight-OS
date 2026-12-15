import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  BookOpen,
  Check,
  ChevronRight,
  CircleAlert,
  ExternalLink,
  Link2,
  LoaderCircle,
  MessageSquare,
  Sparkles,
  X,
} from "lucide-react";
import { active, date, safeUrl, send } from "./api";
import { useApp } from "./App";
import type {
  Candidate,
  ProductFeedback,
  ProductSignal,
  ProductBriefSnapshotData,
  Source,
} from "./types";

export const hasChinese = (text?: string) => /[\u3400-\u9fff]/.test(text || "");
export const candidateSummary = (candidate: Candidate) =>
  hasChinese(candidate.breakdown?.summary)
    ? candidate.breakdown!.summary
    : "中文拆解尚未完成，可查看来源原文";
export const sourceLabel = (source?: string) =>
  ({
    producthunt: "Product Hunt",
    reddit: "Reddit",
    hackernews: "Hacker News",
    github: "GitHub",
  })[source as "producthunt" | "reddit" | "hackernews" | "github"] ||
  "其他来源";
export const sourceEventLabel = (event?: string) =>
  ({
    show_hn_post: "Show HN 发布",
    repository_created: "仓库创建",
    release_published: "版本发布",
  })[event as "show_hn_post" | "repository_created" | "release_published"] ||
  "来源事件";
export const sourceKind = (kind: string) =>
  (
    ({
      homepage: "官网页面",
      pricing: "定价页面",
      docs: "产品文档",
      about: "关于产品",
      supplement: "补充原文",
      launch_record: "产品发布记录",
      community_post: "社区帖子",
      maker_statement: "发布者自述",
      community_comment: "社区评论",
      official: "官网原文",
      website: "官网页面",
      producthunt: "产品来源",
      source: "相关原文",
      observation: "页面观察",
      inference: "推断",
      article: "相关原文",
      repository: "公开代码仓库",
      repository_metadata: "仓库公开资料",
      release_note: "版本发布说明",
      release_notes: "版本发布说明",
      source_announcement: "来源发布记录",
    }) as Record<string, string>
  )[kind] || "来源原文";
const chinese = (text?: string, fallback = "现有资料未说明") =>
  hasChinese(text) ? text : fallback;

const isChineseOriginal = (text: string) => {
  if (/[\u3040-\u30ff\uac00-\ud7af\u0400-\u052f]/.test(text)) return false;
  const han = text.match(/[\u3400-\u9fff]/g)?.length || 0;
  const latin =
    text.replace(/https?:\/\/\S+/g, "").match(/[a-z]/gi)?.length || 0;
  return han >= 2 && han / (han + latin) >= 0.6;
};
const readyTranslation = (feedback: ProductFeedback) =>
  feedback.translation?.status === "ready" &&
  Boolean(feedback.translation.source_hash) &&
  Boolean(feedback.translation.text_zh?.trim())
    ? feedback.translation.text_zh
    : undefined;

export function SignalSummary({
  candidate,
  compact = false,
}: {
  candidate: Candidate;
  compact?: boolean;
}) {
  const allSignals = candidate.signals || [];
  const signals = compact
    ? allSignals.filter(
        (signal, index) =>
          allSignals.findIndex((item) => item.source === signal.source) ===
          index,
      )
    : allSignals;
  if (!signals.length)
    return (
      <span className="signal-unknown">
        {compact
          ? "尚无可核对热度数据"
          : "未取得可核对的来源指标，不合成热度评分。"}
      </span>
    );
  const display = (signal: ProductSignal) => {
    if (signal.source === "producthunt")
      return [
        signal.votes !== undefined ? `${signal.votes} 票` : "票数未知",
        signal.comments !== undefined
          ? `${signal.comments} 评论`
          : "评论数未知",
      ].join(" / ");
    if (signal.source === "github")
      return [
        signal.stars !== undefined
          ? `累计 Stars ${signal.stars}`
          : "累计 Stars 未知",
        signal.forks !== undefined
          ? `累计 Forks ${signal.forks}`
          : "累计 Forks 未知",
        ...(!compact && signal.open_issues !== undefined
          ? [`未关闭项 ${signal.open_issues}`]
          : []),
      ].join(" / ");
    if (signal.source === "hackernews")
      return [
        signal.score !== undefined ? `积分 ${signal.score}` : "积分未知",
        signal.comments !== undefined
          ? `${signal.comments} 回复`
          : "回复数未知",
      ].join(" / ");
    return [
      signal.score !== undefined ? `帖子分数 ${signal.score}` : "分数未知",
      signal.comments !== undefined ? `${signal.comments} 回复` : "回复数未知",
    ].join(" / ");
  };
  return (
    <div className={`signal-summary ${compact ? "compact" : ""}`}>
      {signals.map((signal, index) => (
        <div key={`${signal.source}-${index}`}>
          <span className="signal-platform">{sourceLabel(signal.source)}</span>
          <strong>{display(signal)}</strong>
          {!compact && (
            <>
              <time>
                {signal.source === "github" || signal.source === "hackernews"
                  ? sourceEventLabel(
                      signal.event_type ||
                        (signal.source === candidate.source
                          ? candidate.source_event_type
                          : undefined),
                    ) + "时间"
                  : "来源时间"}{" "}
                {date(signal.created_at, true)}
                <span>采样 {date(signal.collected_at, true)}</span>
              </time>
              {(signal.metrics_scope || signal.source === "github") && (
                <small>
                  {signal.metrics_scope ||
                    "Stars 与 Forks 是采样时的累计值，不是最近 48 小时的新增。"}
                </small>
              )}
            </>
          )}
        </div>
      ))}
    </div>
  );
}

export function SourceCoverage({
  status,
}: {
  status: Record<string, unknown>;
}) {
  const records = ["producthunt", "reddit", "hackernews", "github"].map(
    (key) => ({
      key,
      data: (status[key] || {}) as Record<string, unknown>,
    }),
  );
  const start = String(
    status.window_start ||
      records.find((item) => item.data.window_start)?.data.window_start ||
      "",
  );
  const end = String(
    status.window_end ||
      records.find((item) => item.data.window_end)?.data.window_end ||
      "",
  );
  const label: Record<string, string> = {
    ok: "已取得资料",
    empty: "窗口内无结果",
    failed: "采集失败",
    error: "采集失败",
    unconfigured: "未配置",
    not_configured: "未配置",
    never_collected: "尚未采集",
    stale: "上次资料",
    partial: "部分资料",
    pending: "等待采集",
    running: "采集中",
  };
  return (
    <section className="coverage-strip" aria-label="采集窗口和来源覆盖">
      <div className="coverage-window">
        <ClockWindow />
        <strong>最近 48 小时</strong>
        <span>
          {start && end
            ? `${date(start, true)} 至 ${date(end, true)}`
            : "尚无已完成批次的时间窗口"}
        </span>
      </div>
      <div className="coverage-sources">
        {records.map(({ key, data }) => (
          <details key={key}>
            <summary>
              <span
                className={`connection-dot ${["failed", "error"].includes(String(data.status)) ? "bad" : data.partial || !["ok", "empty"].includes(String(data.status)) ? "pending" : ""}`}
              />
              {sourceLabel(key)}
              <span>
                {(data.partial
                  ? label.partial
                  : label[String(data.status || "never_collected")]) ||
                  "状态待核对"}
              </span>
            </summary>
            <p>{String(data.message || "尚未获取这个来源的采集记录。")}</p>
            {Boolean(data.collected_at) && (
              <p>最近尝试 {date(String(data.collected_at), true)}</p>
            )}
            {Boolean(data.last_success_at) && (
              <p>最近成功 {date(String(data.last_success_at), true)}</p>
            )}
            {data.candidate_count !== undefined && (
              <p>本批取得 {String(data.candidate_count)} 条线索</p>
            )}
            {Array.isArray(data.limitations) &&
              data.limitations.map((item, index) => (
                <p key={index}>{String(item)}</p>
              ))}
          </details>
        ))}
      </div>
    </section>
  );
}
function ClockWindow() {
  return <BookOpen size={14} />;
}

export function CandidateBreakdown({
  candidate,
  showSignals = true,
}: {
  candidate: Candidate;
  showSignals?: boolean;
}) {
  const { data, refresh, notify } = useApp();
  const [translating, setTranslating] = useState(false);
  const [translationError, setTranslationError] = useState("");
  const translationJob = data.jobs.find(
    (job) =>
      job.candidate_id === candidate.id &&
      job.kind.includes("feedback") &&
      active(job.status),
  );
  const needsTranslation = candidate.feedback?.some(
    (feedback) =>
      !readyTranslation(feedback) && !isChineseOriginal(feedback.text),
  );
  const hasTranslationFailure = candidate.feedback?.some(
    (feedback) => feedback.translation?.status === "failed",
  );
  async function translateFeedback() {
    if (translating || translationJob) return;
    setTranslating(true);
    setTranslationError("");
    try {
      await send(`/candidates/${candidate.id}/translate-feedback`, "POST");
      await refresh();
      notify("评论翻译任务已排队，完成后会显示中文译文。");
    } catch (error) {
      setTranslationError((error as Error).message);
    } finally {
      setTranslating(false);
    }
  }
  const breakdown = candidate.breakdown;
  const [sourceOpen, setSourceOpen] = useState(false),
    [selectedSource, setSelectedSource] = useState("");
  const sources = candidate.sources || [];
  const knownSourceIds = new Set(sources.map((source) => source.id));
  const refs = (ids?: string[]) => {
    const validIds = [...new Set(ids || [])].filter((id) =>
      knownSourceIds.has(id),
    );
    return validIds.length ? (
      <span className="breakdown-refs">
        {validIds.map((id) => (
          <button
            key={id}
            onClick={() => {
              setSelectedSource(id);
              setSourceOpen(true);
            }}
          >
            [{id}]
          </button>
        ))}
      </span>
    ) : null;
  };
  const groundedSources = (
    field: keyof NonNullable<NonNullable<typeof breakdown>["grounding"]>,
    legacySourceIds?: string[],
  ) => {
    const passageIds = breakdown?.grounding?.[field] || [];
    const ids = [
      ...new Set(passageIds.map((id) => id.replace(/-Q\d+$/, ""))),
    ].filter((id) => knownSourceIds.has(id));
    return ids.length
      ? ids
      : (breakdown?.schema_version || 0) < 3
        ? legacySourceIds || []
        : [];
  };
  const painPoints =
    breakdown?.pain_points?.filter((point) => hasChinese(point)) || [];
  const conclusion = chinese(
    breakdown?.conclusion,
    "总结待补充；当前材料尚不足以形成完整判断。",
  );
  const selectionReason = chinese(
    breakdown?.recommendation_reason || candidate.recommendation_reason,
    "目前只有来源线索，尚未形成可核对的选题理由。",
  );
  const sameConclusionAndReason =
    Boolean(breakdown?.conclusion?.trim()) &&
    breakdown?.conclusion?.trim() ===
      (
        breakdown?.recommendation_reason || candidate.recommendation_reason
      )?.trim();
  const ready = breakdown?.status === "ready" && hasChinese(breakdown.summary);
  const original =
    candidate.raw_english?.description ||
    candidate.description ||
    candidate.raw_english?.tagline ||
    candidate.tagline;
  return (
    <div className="candidate-breakdown">
      {!ready && (
        <div className="breakdown-state">
          <CircleAlert size={16} />
          <div>
            <strong>
              {breakdown?.status === "pending"
                ? "中文拆解正在准备"
                : "中文拆解尚未完成"}
            </strong>
            <p>
              {breakdown?.error ||
                "这个产品保留了来源资料，尚未取得完整的中文分析。缺失内容会明确标注。"}
            </p>
          </div>
        </div>
      )}
      <section className="reading-section">
        <h2>
          产品概述 {refs(groundedSources("summary", breakdown?.source_ids))}
        </h2>
        <p>
          {chinese(
            breakdown?.summary,
            "尚无可核对的中文产品介绍。可查看下方原始资料。",
          )}
        </p>
      </section>
      <section className="reading-section brief-pain-points">
        <h2>解决的痛点 {refs(groundedSources("pain_points"))}</h2>
        {painPoints.length ? (
          <ul>
            {painPoints.map((point, index) => (
              <li key={index}>{point}</li>
            ))}
          </ul>
        ) : (
          <p className="brief-missing">
            痛点待补充；现有底稿尚未明确说明用户原先遇到的具体问题。
          </p>
        )}
      </section>
      <section className="reading-section brief-mechanism">
        <h2>核心原理 {refs(groundedSources("core_mechanism"))}</h2>
        <p>
          {chinese(
            breakdown?.core_mechanism,
            "公开机制待补充；现有资料未说明具体实现方式。",
          )}
        </p>
        <small>
          这里只说明公开材料披露的机制；未公开的内部算法、训练过程和实现细节不作推断。
        </small>
      </section>
      <div className="breakdown-pair">
        <section className="reading-section">
          <h2>
            适用人群{" "}
            {refs(
              groundedSources(
                "audience",
                hasChinese(breakdown?.audience) ? breakdown?.source_ids : [],
              ),
            )}
          </h2>
          <p>{chinese(breakdown?.audience)}</p>
        </section>
        <section className="reading-section">
          <h2>产品形态</h2>
          <div className="form-tags">
            {breakdown?.form?.length ? (
              breakdown.form.map((form) => (
                <span key={form}>
                  {(
                    {
                      web_app: "网页应用",
                      desktop_app: "桌面应用",
                      mobile_app: "手机应用",
                      api: "API",
                      browser_extension: "浏览器扩展",
                      agent: "AI 智能体",
                    } as Record<string, string>
                  )[form] || form}
                </span>
              ))
            ) : (
              <p className="muted">现有资料未说明</p>
            )}
          </div>
        </section>
      </div>
      <section className="reading-section">
        <h2>怎么使用</h2>
        <dl className="usage-flow">
          <div>
            <dt>输入</dt>
            <dd>{chinese(breakdown?.usage?.input)}</dd>
          </div>
          <div>
            <dt>操作</dt>
            <dd>
              {breakdown?.usage?.actions?.length ? (
                <ol>
                  {breakdown.usage.actions.map((action, index) => (
                    <li key={index}>{chinese(action)}</li>
                  ))}
                </ol>
              ) : (
                "现有资料未说明"
              )}
            </dd>
          </div>
          <div>
            <dt>产出</dt>
            <dd>{chinese(breakdown?.usage?.output)}</dd>
          </div>
        </dl>
      </section>
      <section className="reading-section commerce-section">
        <h2>商业化怎么看 {refs(breakdown?.commercialization?.source_ids)}</h2>
        <dl>
          <div>
            <dt>谁付费</dt>
            <dd>{chinese(breakdown?.commercialization?.customer)}</dd>
          </div>
          <div>
            <dt>收费方式</dt>
            <dd>{chinese(breakdown?.commercialization?.model)}</dd>
          </div>
          <div>
            <dt>价格与套餐</dt>
            <dd>
              {chinese(
                breakdown?.commercialization?.pricing,
                "未取得可核对的官方价格",
              )}
            </dd>
          </div>
          <div>
            <dt>免费范围</dt>
            <dd>
              {chinese(
                breakdown?.commercialization?.free_limits,
                "免费额度与限制尚未核实",
              )}
            </dd>
          </div>
        </dl>
        <div className="commercial-analysis">
          <span>分析判断</span>
          <p>
            {chinese(
              breakdown?.commercialization?.analysis,
              "现有材料不足以判断付费意愿、转化率或收入。",
            )}
          </p>
        </div>
      </section>
      <section className="reading-section feedback-section">
        <h2>
          <MessageSquare size={15} />
          公开反馈 <span>{candidate.feedback?.length || 0} 条样本</span>
        </h2>
        {candidate.breakdown?.feedback_summary &&
          hasChinese(candidate.breakdown.feedback_summary) && (
            <p>
              {candidate.breakdown.feedback_summary}{" "}
              {refs(candidate.breakdown.feedback_source_ids)}
            </p>
          )}
        <p className="feedback-scope">
          公开帖子与评论只是采样；发布者自述、社区讨论和实际使用评价分别标注，不代表整体口碑。
        </p>
        <p className="feedback-scope">
          <Link
            className="text-link"
            to={`/x-search?q=${encodeURIComponent(`"${candidate.name.replace(/["\\]/g, " ").slice(0, 120)}" -is:retweet`)}`}
          >
            在 X 搜索这个产品
          </Link>
          {" · 只预填关键词，确认搜索后才会请求 X。"}
        </p>
        {candidate.feedback?.length ? (
          <>
            {(needsTranslation || translating || translationJob) && (
              <div className="feedback-translation-action">
                <button
                  className="button soft"
                  disabled={translating || Boolean(translationJob)}
                  onClick={() => void translateFeedback()}
                >
                  {translating || translationJob ? (
                    <LoaderCircle size={14} className="spin" />
                  ) : (
                    <MessageSquare size={14} />
                  )}{" "}
                  {translating || translationJob
                    ? "正在翻译评论…"
                    : hasTranslationFailure
                      ? "重试翻译"
                      : "翻译社区评论"}
                </button>
                <span>保留原文和来源，逐条翻译。</span>
              </div>
            )}
            {translationError && (
              <p className="feedback-translation-error" role="alert">
                {translationError}
                <button
                  className="text-link"
                  onClick={() => void translateFeedback()}
                >
                  重试翻译
                </button>
              </p>
            )}
            {candidate.feedback.map((feedback, index) => (
              <FeedbackComment
                key={`${feedback.url}-${index}`}
                feedback={feedback}
              />
            ))}
          </>
        ) : (
          <p className="unknown-feedback">
            尚未取得可归因的公开反馈样本，不据此判断口碑好坏。
          </p>
        )}
      </section>
      <section className="reading-section">
        <h2>这次有什么变化</h2>
        <p>
          {chinese(
            breakdown?.recent_change,
            "当前只取得发布线索，尚未核实相对旧版的变化。",
          )}
        </p>
      </section>
      {showSignals && (
        <section className="reading-section">
          <h2>热度依据</h2>
          <SignalSummary candidate={candidate} />
          <p className="feedback-scope">
            各平台计数含义不同，保留原始指标与采样时间；热度不等于产品质量。
          </p>
        </section>
      )}
      <section className="reading-section brief-conclusion">
        <h2>
          总结 <span className="brief-judgment-label">编辑判断</span>
          {refs(groundedSources("conclusion"))}
        </h2>
        <p>{conclusion}</p>
        <div className="brief-selection-reason">
          <h3>
            <Sparkles size={14} />
            {candidate.recommended ? "为什么优先列入候选" : "为什么列入候选"}
          </h3>
          {sameConclusionAndReason ? (
            <small>本次列入候选也基于以上判断。</small>
          ) : (
            <p>{selectionReason}</p>
          )}
        </div>
      </section>
      <section className="breakdown-limitations">
        <h2>依据与边界</h2>
        {breakdown?.limitations?.length ? (
          <ul>
            {breakdown.limitations.map((limitation, index) => (
              <li key={index}>{limitation}</li>
            ))}
          </ul>
        ) : (
          <p>
            以上基于公开材料，尚未进行功能实验；不能据此声称亲测、效果保证或收入表现。
          </p>
        )}
        <button className="button soft" onClick={() => setSourceOpen(true)}>
          <Link2 size={14} />
          查看 {sources.length} 条原始资料
          <ChevronRight size={13} />
        </button>
      </section>
      {original && (
        <details className="raw-source">
          <summary>
            来源原始介绍
            {!hasChinese(original) ? "（英文原文，未标作中文翻译）" : ""}
          </summary>
          <p>{original}</p>
          {safeUrl(candidate.url) && (
            <a
              href={safeUrl(candidate.url)}
              target="_blank"
              rel="noopener noreferrer"
            >
              打开来源
              <ExternalLink size={12} />
            </a>
          )}
        </details>
      )}
      {breakdown?.generated_at && (
        <p className="breakdown-time">
          拆解生成于 {date(breakdown.generated_at, true)}
          ，结论仍需对照来源核对。
        </p>
      )}
      {sourceOpen && (
        <CandidateSources
          sources={sources}
          selectedId={selectedSource}
          onClose={() => setSourceOpen(false)}
        />
      )}
    </div>
  );
}

export function ProductBriefSnapshot({
  brief,
}: {
  brief: ProductBriefSnapshotData;
}) {
  const sources = brief.source_refs || [];
  const refs = (
    field: keyof NonNullable<ProductBriefSnapshotData["grounding"]>,
  ) => {
    const ids = [
      ...new Set(
        (brief.grounding?.[field] || []).map((id) => id.replace(/-Q\d+$/, "")),
      ),
    ];
    const matching = sources.filter(
      (source) => ids.includes(source.id) && safeUrl(source.url),
    );
    return matching.length ? (
      <span className="snapshot-refs">
        {matching.map((source) => (
          <a
            key={source.id}
            href={safeUrl(source.url)}
            target="_blank"
            rel="noopener noreferrer"
            title={source.title}
          >
            [{source.id}]<ExternalLink size={10} />
          </a>
        ))}
      </span>
    ) : null;
  };
  const pains = brief.pain_points?.filter((point) => hasChinese(point)) || [];
  const sameReason =
    Boolean(brief.conclusion?.trim()) &&
    brief.conclusion?.trim() === brief.selection_reason?.trim();
  return (
    <details className="draft-product-brief">
      <summary>
        <span>本稿采用的产品底稿</span>
        <span>冻结快照 · 只读</span>
      </summary>
      <div className="snapshot-brief-body">
        <p className="snapshot-scope">
          这份底稿随本稿保存。当前候选的后续更新不会改写它，正文结构由当次内容策划决定。
        </p>
        <section>
          <h2>产品概述 {refs("summary")}</h2>
          <p>{chinese(brief.overview, "这份底稿未保存中文概述。")}</p>
        </section>
        <section>
          <h2>解决的痛点 {refs("pain_points")}</h2>
          {pains.length ? (
            <ul>
              {pains.map((pain, index) => (
                <li key={index}>{pain}</li>
              ))}
            </ul>
          ) : (
            <p className="brief-missing">这份底稿中的痛点待补充。</p>
          )}
        </section>
        <section>
          <h2>核心原理 {refs("core_mechanism")}</h2>
          <p>
            {chinese(
              brief.core_mechanism,
              "这份底稿未说明具体公开机制，内部实现不作推断。",
            )}
          </p>
        </section>
        <section>
          <h2>适用人群 {refs("audience")}</h2>
          <p>{chinese(brief.audience, "这份底稿未说明适用人群。")}</p>
        </section>
        {brief.form?.length ? (
          <section>
            <h2>产品形态</h2>
            <p>{brief.form.join("、")}</p>
          </section>
        ) : null}
        {brief.usage && (
          <section>
            <h2>怎么使用 {refs("usage")}</h2>
            <dl className="usage-flow">
              <div>
                <dt>输入</dt>
                <dd>{chinese(brief.usage.input)}</dd>
              </div>
              <div>
                <dt>操作</dt>
                <dd>
                  {brief.usage.actions?.length ? (
                    <ol>
                      {brief.usage.actions.map((action, index) => (
                        <li key={index}>{chinese(action)}</li>
                      ))}
                    </ol>
                  ) : (
                    "这份底稿未保存操作步骤。"
                  )}
                </dd>
              </div>
              <div>
                <dt>产出</dt>
                <dd>{chinese(brief.usage.output)}</dd>
              </div>
            </dl>
          </section>
        )}
        {brief.commercialization && (
          <section>
            <h2>商业化 {refs("commercialization")}</h2>
            <dl className="snapshot-commerce">
              <div>
                <dt>谁付费</dt>
                <dd>{chinese(brief.commercialization.customer)}</dd>
              </div>
              <div>
                <dt>收费方式</dt>
                <dd>{chinese(brief.commercialization.model)}</dd>
              </div>
              <div>
                <dt>价格与套餐</dt>
                <dd>
                  {chinese(
                    brief.commercialization.pricing,
                    "这份底稿未保存已核实的官方价格。",
                  )}
                </dd>
              </div>
              <div>
                <dt>免费范围</dt>
                <dd>
                  {chinese(
                    brief.commercialization.free_limits,
                    "免费额度尚未核实。",
                  )}
                </dd>
              </div>
            </dl>
            {hasChinese(brief.commercialization.analysis) && (
              <p className="snapshot-editorial">
                分析判断：{brief.commercialization.analysis}
              </p>
            )}
          </section>
        )}
        {hasChinese(brief.feedback_summary) && (
          <section>
            <h2>采样反馈 {refs("feedback_summary")}</h2>
            <p>{brief.feedback_summary}</p>
          </section>
        )}
        {hasChinese(brief.recent_change) && (
          <section>
            <h2>本次变化 {refs("recent_change")}</h2>
            <p>{brief.recent_change}</p>
          </section>
        )}
        <section>
          <h2>
            总结 <span className="brief-judgment-label">编辑判断</span>
            {refs("conclusion")}
          </h2>
          <p>{chinese(brief.conclusion, "这份底稿的总结判断待补充。")}</p>
          {hasChinese(brief.selection_reason) && !sameReason && (
            <div className="brief-selection-reason">
              <h3>本次选题理由</h3>
              <p>{brief.selection_reason}</p>
            </div>
          )}
        </section>
        {brief.limitations?.length ? (
          <section>
            <h2>资料边界</h2>
            <ul>
              {brief.limitations.map((limitation, index) => (
                <li key={index}>{limitation}</li>
              ))}
            </ul>
          </section>
        ) : null}
        <details className="snapshot-source-list">
          <summary>
            本稿保存的底稿来源 <span>{sources.length} 条</span>
          </summary>
          {sources.map((source) => (
            <div key={source.id}>
              <strong>
                [{source.id}] {source.title || "来源页面"}
              </strong>
              <span>
                {sourceKind(source.kind)}
                {source.fetched_at ? ` · ${date(source.fetched_at, true)}` : ""}
              </span>
              {safeUrl(source.url) && (
                <a
                  href={safeUrl(source.url)}
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  打开保存的原文地址
                  <ExternalLink size={11} />
                </a>
              )}
              {source.passages?.length ? (
                <details>
                  <summary>查看当时保存的原文片段</summary>
                  {source.passages.map((passage) => (
                    <p key={passage.id}>
                      <strong>[{passage.id}]</strong> {passage.text}
                    </p>
                  ))}
                </details>
              ) : null}
            </div>
          ))}
          {!sources.length && (
            <p>这份底稿未保存来源登记，不能从当前候选补写历史依据。</p>
          )}
        </details>
        {brief.generated_at && (
          <small className="snapshot-time">
            底稿生成于 {date(brief.generated_at, true)}
          </small>
        )}
      </div>
    </details>
  );
}

function FeedbackComment({ feedback }: { feedback: ProductFeedback }) {
  // The API validates its composite source hash before exposing a ready result.
  const translated = readyTranslation(feedback);
  const originalChinese = !translated && isChineseOriginal(feedback.text);
  const unchangedOriginal =
    translated && feedback.translation?.provider === "original";
  const failed = feedback.translation?.status === "failed";
  const role =
    feedback.author_role === "submitter"
      ? "发帖者回复"
      : feedback.kind === "maker_statement" || feedback.author_role === "maker"
        ? "发布者自述"
        : feedback.kind === "community_comment"
          ? "社区评论"
          : "社区帖子";
  return (
    <article className="feedback-item translated-feedback">
      <div className="feedback-comment-heading">
        <span>{role}</span>
        <span>{sourceLabel(feedback.source)}</span>
        {safeUrl(feedback.url) && (
          <a
            href={safeUrl(feedback.url)}
            target="_blank"
            rel="noopener noreferrer"
          >
            查看讨论
            <ExternalLink size={12} />
          </a>
        )}
      </div>
      {translated || originalChinese ? (
        <>
          <div className="feedback-language">
            {unchangedOriginal
              ? hasChinese(translated)
                ? "中文原文"
                : "原文（无需翻译）"
              : translated
                ? "中文翻译"
                : "中文原文"}
          </div>
          <blockquote className="feedback-translated">
            {translated || feedback.text}
          </blockquote>
        </>
      ) : (
        <p className={`feedback-translation-state ${failed ? "failed" : ""}`}>
          {failed ? "翻译暂未完成" : "中文翻译待生成"}
          。原文保留在下方，可展开查看。
        </p>
      )}
      <details className="feedback-original">
        <summary>查看原文</summary>
        <blockquote>{feedback.text}</blockquote>
      </details>
    </article>
  );
}

function CandidateSources({
  sources,
  selectedId,
  onClose,
}: {
  sources: Source[];
  selectedId: string;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const before = document.activeElement as HTMLElement;
    ref.current?.showModal();
    if (selectedId)
      requestAnimationFrame(() =>
        ref.current
          ?.querySelector(`[data-source-id="${CSS.escape(selectedId)}"]`)
          ?.scrollIntoView({ block: "nearest" }),
      );
    return () => {
      ref.current?.close();
      before?.focus();
    };
  }, []);
  return (
    <dialog
      ref={ref}
      className="candidate-sources-dialog"
      aria-label="产品原始资料"
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
    >
      <div className="dialog-head">
        <div>
          <h2>产品原始资料</h2>
          <p>{sources.length} 条可追溯来源</p>
        </div>
        <button className="button" aria-label="关闭原始资料" onClick={onClose}>
          <X size={18} />
        </button>
      </div>
      <div className="candidate-sources-content">
        {sources.map((source, index) => (
          <section
            key={source.id || index}
            data-source-id={source.id}
            className={selectedId === source.id ? "highlighted" : ""}
          >
            <h3>
              <span className="source-number">
                {source.id || `S${index + 1}`}
              </span>
              {source.title || "来源页面"}
            </h3>
            <div className="source-kind">
              <span className="status">{sourceKind(source.kind)}</span>
              <time>{date(source.fetched_at, true)}</time>
            </div>
            {safeUrl(source.url) && (
              <a
                href={safeUrl(source.url)}
                target="_blank"
                rel="noopener noreferrer"
              >
                打开原文
                <ExternalLink size={12} />
              </a>
            )}
            <details>
              <summary>展开读取摘录</summary>
              <blockquote>
                {source.excerpt || "未保存可展示摘录，请核对原文。"}
              </blockquote>
            </details>
          </section>
        ))}
        {!sources.length && (
          <div className="small-empty">
            <CircleAlert size={22} />
            <p>这个旧候选尚无已登记的原始资料。可重新采集或补充公开链接。</p>
          </div>
        )}
        <p className="feedback-scope">
          <Check size={13} />
          这里只展示已取得的资料。来源数量不等于论证充分。
        </p>
      </div>
    </dialog>
  );
}
