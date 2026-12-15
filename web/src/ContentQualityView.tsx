import { useEffect, useState } from "react";
import { BookOpen, Check, CircleAlert, LoaderCircle, RefreshCw } from "lucide-react";
import { api } from "./api";
import { Button, ErrorLine } from "./App";
import type { Draft, Source } from "./types";

type QualityReport = {
  schema_version: number;
  revision: number;
  checks: { id: string; label: string; status: "pass" | "fail" | "warning" | "not_run"; detail: string }[];
  issues: { code: string; severity: string; message: string; source_id?: string; block_id?: string }[];
  summary: { passed: number; failed: number; warnings: number; not_run: number };
  judge: { status: string };
};

const statusText = { pass: "通过规则核查", fail: "需要修正", warning: "需要人工核对", not_run: "尚未评估" };

export function ContentQualityView({ draft, revision, dirty, sources, onRevisionChange, onSource }: {
  draft: Draft;
  revision: number;
  dirty: boolean;
  sources: Source[];
  onRevisionChange: (value: number) => void;
  onSource: (id: string) => void;
}) {
  const [report, setReport] = useState<QualityReport | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const abort = new AbortController();
    setReport(null);
    setError("");
    void api<QualityReport>(`/drafts/${draft.id}/quality?revision=${revision}`, { signal: abort.signal })
      .then((value) => {
        if (abort.signal.aborted) return;
        if (value.revision !== revision) throw new Error("核查版本不匹配，请重新核查。");
        setReport(value);
      })
      .catch((failure: Error) => { if (!abort.signal.aborted) setError(failure.message); });
    return () => abort.abort();
  }, [draft.id, revision, attempt]);
  return (
    <div className="document-scroll">
      <article className="research-document quality-document">
        <div className="quality-toolbar">
          <div><span className="document-kicker">发布前核查</span><h1>内容核查</h1></div>
          <label>保存版本
            <select value={revision} onChange={(event) => onRevisionChange(Number(event.target.value))}>
              {draft.revisions.map((item) => <option key={item.revision} value={item.revision}>v{item.revision}{item.revision === draft.current_revision ? " · 当前" : ""}</option>)}
            </select>
          </label>
        </div>
        <p className="quality-scope">检查 v{revision} 稿件与它采用的冻结资料。以下为离线规则核查，不调用模型；事实是否成立、来源是否可靠和产品实际效果仍需人工确认。</p>
        {dirty && <p className="quality-warning" role="status">当前编辑尚未保存，核查结果对应服务器已保存的 v{revision}。</p>}
        {error ? <ErrorLine action={<Button onClick={() => setAttempt((value) => value + 1)}>重新核查</Button>}>{error}</ErrorLine> : !report ? <p role="status"><LoaderCircle size={16} className="spin" /> 正在读取保存版本并核查…</p> : <>
          <div className="quality-summary" aria-label="核查摘要">
            <span>{report.summary.passed} 项规则通过</span>
            <span>{report.summary.failed} 项需修正</span>
            <span>{report.summary.warnings} 项待人工核对</span>
            <span>模型语义评分未执行</span>
          </div>
          <section aria-label="逐项核查"><h2>逐项核查</h2><ul className="quality-checks">
            {report.checks.map((check) => <li key={check.id} className={`quality-check ${check.status}`}>
              {check.status === "pass" ? <Check size={18} /> : <CircleAlert size={18} />}
              <div><h3>{check.label}<span>{statusText[check.status]}</span></h3><p>{check.detail}</p></div>
            </li>)}
          </ul></section>
          <section aria-label="待核对内容"><h2>待核对内容</h2>
            {report.issues.length ? <ul className="quality-issues">{report.issues.map((issue, index) => <li key={`${issue.code}-${index}`}>
              <p>{issue.message}</p>{issue.source_id && sources.some((source) => source.id === issue.source_id) && <Button onClick={() => onSource(issue.source_id!)}><BookOpen size={14} />查看 {issue.source_id} 原文</Button>}
            </li>)}</ul> : <p>当前规则未发现待修正项。发布前仍请核对价格、功能条件、归因和适用边界。</p>}
          </section>
          <div className="research-bottom"><span>核查不会改变稿件、来源或“待核对”状态。</span><Button onClick={() => setAttempt((value) => value + 1)}><RefreshCw size={14} />重新核查</Button></div>
        </>}
      </article>
    </div>
  );
}
