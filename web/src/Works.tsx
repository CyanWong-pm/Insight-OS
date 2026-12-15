import { useEffect, useRef, useState } from "react";
import { Link, useBlocker, useNavigate, useParams } from "react-router-dom";
import {
  ArrowLeft,
  ArrowUpRight,
  Box,
  ChevronRight,
  CodeXml,
  FilePenLine,
  FileText,
  GraduationCap,
  Newspaper,
  Plus,
  RefreshCw,
  Search,
  X,
} from "lucide-react";
import { Button, Empty, ErrorLine, Modal, useApp } from "./App";
import { active, api, date, send } from "./api";
import type { Job } from "./types";
import { dailyEntryPath } from "./productEditorial";
import { readDailyNote } from "./dailyNotes";
import "./works.css";

const boards = {
  products: "AI 产品",
  github: "技术项目",
  blogs: "大厂博客",
  paper: "技术论文",
};
type Board = keyof typeof boards;
const icons = {
  products: Box,
  github: CodeXml,
  blogs: Newspaper,
  paper: GraduationCap,
};
type Key = {
  edition_date: string;
  board: Board;
  item_id: string;
  insight_ref: string;
};
type Source = Key & { title: string; summary: string; can_write: boolean };
type Draft = {
  id: string;
  title: string;
  revision: number;
  published_revision?: number;
};
type Work = {
  id: string;
  title: string;
  revision: number;
  note: string;
  question: string;
  sources: Source[];
  drafts: Draft[];
  updated_at: string;
};
type Item = {
  id: string;
  title: string;
  title_zh?: string;
  summary_zh?: string;
  summary?: string;
};
type Edition = {
  date: string;
  available_dates: string[];
  boards: Partial<
    Record<Board, { items: Item[]; related_repositories?: Item[] }>
  >;
};

function keyOf({ edition_date, board, item_id, insight_ref }: Key) {
  return { edition_date, board, item_id, insight_ref };
}
function openSource(key: Omit<Key, "insight_ref">) {
  return api<{ insight_ref: string; insight?: { summary?: string } }>(
    "/daily/" +
      key.edition_date +
      "/insight/" +
      key.board +
      "?item_id=" +
      encodeURIComponent(key.item_id),
  );
}

function SourcePicker({
  work,
  onClose,
  onSaved,
}: {
  work?: Work;
  onClose: () => void;
  onSaved: (work: Work) => void;
}) {
  const [day, setDay] = useState("");
  const [board, setBoard] = useState<Board | "">("");
  const [search, setSearch] = useState("");
  const [error, setError] = useState("");
  const [edition, setEdition] = useState<Edition>();
  const [saving, setSaving] = useState(false);
  const request = useRef({ signature: "", key: "" });
  useEffect(() => {
    let ignore = false;
    setError("");
    void api<Edition>("/daily/" + (day || "latest"))
      .then((d) => {
        if (!ignore) setEdition(d);
      })
      .catch((e) => {
        if (!ignore) setError(e.message);
      });
    return () => {
      ignore = true;
    };
  }, [day]);
  async function choose(b: Board, id: string) {
    if (!edition?.date || saving) return;
    setSaving(true);
    setError("");
    try {
      const ref = { edition_date: edition.date, board: b, item_id: id };
      const { insight_ref } = await openSource(ref);
      if (!insight_ref)
        throw new Error("无法取得所选洞察的版本，请刷新后重试。");
      const source = { ...ref, insight_ref };
      const signature = JSON.stringify(source);
      if (request.current.signature !== signature)
        request.current = { signature, key: crypto.randomUUID() };
      const saved = work
        ? await send<Work>("/works/" + work.id, "PATCH", {
            base_revision: work.revision,
            sources: [...work.sources.map(keyOf), source],
          })
        : await send<Work>("/works", "POST", {
            ...source,
            request_key: request.current.key,
          });
      onSaved(saved);
    } catch (e) {
      setError((e as Error).message);
      setSaving(false);
    }
  }
  const rows = (Object.keys(boards) as Board[]).flatMap((b) => {
    const group = edition?.boards[b];
    if (!group || (board && board !== b)) return [];
    return [...group.items, ...(group.related_repositories || [])]
      .filter((i) =>
        [i.title, i.title_zh, i.summary_zh, i.summary]
          .join(" ")
          .toLowerCase()
          .includes(search.toLowerCase().trim()),
      )
      .map((i) => ({ b, i }));
  });
  return (
    <Modal
      title={work ? "关联其他洞察" : "从洞察开始创作"}
      onClose={() => {
        if (!saving) onClose();
      }}
    >
      <div className="wk-picker">
        <div className="wk-line">
          <select
            aria-label="期次"
            disabled={saving}
            value={day || edition?.date || ""}
            onChange={(e) => setDay(e.target.value)}
          >
            {edition?.available_dates.map((d) => (
              <option key={d}>{d}</option>
            ))}
          </select>
          <select
            aria-label="筛选榜单"
            value={board}
            onChange={(e) => setBoard(e.target.value as Board | "")}
          >
            <option value="">全部榜单</option>
            {Object.entries(boards).map(([k, label]) => (
              <option key={k} value={k}>
                {label}
              </option>
            ))}
          </select>
          <input
            aria-label="查找素材"
            type="search"
            placeholder="搜索本期内容"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
        {error && <ErrorLine>{error}</ErrorLine>}
        {!edition || (day && day !== edition.date) ? (
          <p>正在读取榜单…</p>
        ) : rows.length ? (
          rows.map(({ b, i }) => {
            const used = work?.sources.some(
              (s) =>
                s.edition_date === edition.date &&
                s.board === b &&
                s.item_id === i.id,
            );
            return (
              <button
                key={b + i.id}
                disabled={saving || used}
                className="wk-pick"
                onClick={() => void choose(b, i.id)}
              >
                <span>
                  {boards[b]}
                  {used ? " · 已关联" : ""}
                </span>
                <strong>{i.title}</strong>
                <small>{i.summary_zh || i.title_zh || i.summary}</small>
              </button>
            );
          })
        ) : (
          <p>本期没有匹配的洞察。</p>
        )}
      </div>
    </Modal>
  );
}

function Library({ works }: { works: Work[] }) {
  const { data } = useApp();
  const navigate = useNavigate();
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("全部作品");
  const [create, setCreate] = useState(false);
  const linked = new Set(works.flatMap((w) => w.drafts.map((d) => d.id)));
  const workIds = new Set(works.map((w) => w.id));
  const running = new Set(
    data.jobs.filter((j) => active(j.status)).map((j) => j.options?.work_id),
  );
  const rows = [
    ...works.map((w) => ({
      id: w.id,
      path: "/works/" + w.id,
      title: w.title,
      subtitle:
        w.sources[0]?.title +
        (w.sources.length > 1 ? " 等 " + w.sources.length + " 份素材" : ""),
      board: w.sources[0]?.board,
      search: w.sources.map((s) => s.title).join(" "),
      updated: w.updated_at,
      published: w.drafts.some((d) => !!d.published_revision),
      draft:
        !w.drafts.length ||
        w.drafts.some((d) => d.published_revision !== d.revision),
      channel: running.has(w.id)
        ? "起稿中"
        : w.drafts.length
          ? "公众号"
          : "整理素材",
    })),
    ...data.drafts
      .filter((d) => !linked.has(d.id) && !workIds.has(d.candidate_id))
      .map((d) => ({
        id: d.id,
        path: "/workbench/" + d.id + "?mode=draft",
        title: d.title,
        subtitle: d.product_name,
        board: undefined,
        search: d.product_name,
        updated: d.updated_at,
        published: false,
        draft: true,
        channel: d.platform === "xiaohongshu" ? "小红书" : "公众号",
      })),
  ]
    .sort((a, b) => b.updated.localeCompare(a.updated))
    .filter(
      (r) =>
        (status === "全部作品" ||
          (status === "草稿" ? r.draft : r.published)) &&
        [r.title, r.subtitle, r.search]
          .join(" ")
          .toLowerCase()
          .includes(search.trim().toLowerCase()),
    );
  return (
    <>
      <div className="wk-heading">
        <h1>创作台</h1>
        <Button kind="primary" onClick={() => setCreate(true)}>
          <Plus size={17} />
          新建创作
        </Button>
      </div>
      <div className="wk-heading wk-toolbar">
        <div className="wk-tabs">
          {["全部作品", "草稿", "已发布"].map((k) => (
            <button
              key={k}
              aria-pressed={status === k}
              onClick={() => setStatus(k)}
            >
              {k}
            </button>
          ))}
        </div>
        <label className="wk-search">
          <Search size={16} />
          <input
            type="search"
            aria-label="搜索作品或素材"
            placeholder="搜索作品或素材"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </label>
      </div>
      <div className="wk-table">
        {rows.length ? (
          <>
            <div className="wk-row wk-head">
              <span>作品与素材</span>
              <span>平台</span>
              <span>状态</span>
              <span>最近编辑</span>
              <span />
            </div>
            {rows.map((r) => {
              const Icon = r.board ? icons[r.board] : FileText;
              return (
                <Link key={r.id} to={r.path} className="wk-row">
                  <div className="wk-info">
                    <span className="wk-emblem">
                      <Icon size={19} />
                    </span>
                    <div>
                      <strong>{r.title}</strong>
                      <small>{r.subtitle}</small>
                    </div>
                  </div>
                  <span>{r.channel}</span>
                  <span className={r.published ? "wk-published" : ""}>
                    {r.published
                      ? r.draft
                        ? "已发布 · 有新稿"
                        : "已发布"
                      : "草稿"}
                  </span>
                  <time>{date(r.updated)}</time>
                  <ChevronRight size={17} />
                </Link>
              );
            })}
          </>
        ) : (
          <Empty
            title="暂无匹配作品"
            action={
              <Link className="button" to="/daily">
                去每日四榜阅读
              </Link>
            }
          >
            选择一篇洞察开始，或调整搜索条件。
          </Empty>
        )}
      </div>
      {create && (
        <SourcePicker
          onClose={() => setCreate(false)}
          onSaved={(w) => navigate("/works/" + w.id)}
        />
      )}
    </>
  );
}
function Desk({ initial }: { initial: Work }) {
  const [work, setWork] = useState(initial);
  const [title, setTitle] = useState(work.title);
  const [question, setQuestion] = useState(work.question);
  const [note, setNote] = useState(work.note);
  const [role, setRole] = useState("domain_editor");
  const [include, setInclude] = useState(false);
  const [picker, setPicker] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [update, setUpdate] = useState<{
    key: Key;
    index: number;
    summary?: string;
  }>();
  const [publishing, setPublishing] = useState<Draft>();
  const { data, refresh, notify } = useApp();
  const jobs = data.jobs.filter((j) => j.options?.work_id === work.id);
  const inProgress = jobs.filter((j) => active(j.status));
  const pending = inProgress.length
    ? inProgress
    : jobs.slice(0, 1).filter((j) => j.status === "failed");
  const navigate = useNavigate();
  const dirty =
    title !== work.title || question !== work.question || note !== work.note;
  const blocker = useBlocker(dirty);
  const locked = busy || dirty;
  const path = "/works/" + work.id;
  const completedId = jobs.find((j) => j.status === "completed")?.result
    ?.draft_id;
  const missingDraft =
    completedId && !work.drafts.some((d) => d.id === completedId);
  useEffect(() => {
    if (!missingDraft) return;
    let cancelled = false;
    void api<Work>(path)
      .then((saved) => {
        // A background result must never overwrite the author's current edits.
        if (!cancelled) setWork((old) => ({ ...old, drafts: saved.drafts }));
      })
      .catch((e) => {
        if (!cancelled) setError(e.message);
      });
    return () => {
      cancelled = true;
    };
  }, [path, missingDraft, completedId]);
  const ready =
    work.sources.length > 0 && work.sources.every((s) => s.can_write);
  const intent = useRef({ signature: "", key: "" });
  const writing = useRef(false);
  useEffect(() => {
    function warn(event: BeforeUnloadEvent) {
      event.preventDefault();
      event.returnValue = true;
    }
    if (dirty) window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);
  function adopt(saved: Work) {
    setWork(saved);
    setTitle(saved.title);
    setNote(saved.note);
    setQuestion(saved.question);
    setPicker(false);
    setUpdate(undefined);
    setPublishing(undefined);
    setError("");
    setInclude(false);
  }
  async function run(action: () => Promise<void>) {
    if (writing.current) return;
    writing.current = true;
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      writing.current = false;
      setBusy(false);
    }
  }
  async function save(fields: object) {
    await run(async () => {
      adopt(
        await send<Work>(path, "PATCH", {
          base_revision: work.revision,
          ...fields,
        }),
      );
      notify("已保存到本机");
    });
  }
  function generate() {
    void run(async () => {
      const signature = JSON.stringify([work.id, work.revision, role, include]);
      if (intent.current.signature !== signature)
        intent.current = { signature, key: crypto.randomUUID() };
      const job = await send<Job>(path + "/drafts", "POST", {
        base_revision: work.revision,
        author_role: role,
        request_key: intent.current.key,
        include_note: include,
      });
      await refresh().catch(() => {});
      navigate(
        job.result?.draft_id
          ? "/workbench/" + job.result.draft_id + "?mode=draft"
          : "/workbench?job=" + job.id + "&mode=draft",
      );
    });
  }
  function checkUpdate(s: Source, index: number) {
    void run(async () => {
      const result = await openSource(s);
      if (!result.insight_ref) throw new Error("没有找到可采用的洞察。");
      if (result.insight_ref === s.insight_ref) {
        notify("已是当前版本");
        return;
      }
      setUpdate({
        index,
        key: { ...keyOf(s), insight_ref: result.insight_ref },
        summary: result.insight?.summary,
      });
    });
  }
  return (
    <>
      <div className="wk-heading">
        <Link to="/works" className="wk-back">
          <ArrowLeft size={16} />
          全部作品
        </Link>
        <div className="wk-line">
          <span className="wk-muted" role="status">
            {dirty ? "有未保存的更改" : "已保存 · " + date(work.updated_at)}
          </span>
          <Button
            disabled={!dirty || busy || !title.trim()}
            onClick={() => void save({ title: title.trim(), question, note })}
          >
            保存修改
          </Button>
        </div>
      </div>
      {error && <ErrorLine>{error}</ErrorLine>}
      <div className="wk-layout">
        <section className="wk-panel wk-sources">
          <div className="wk-heading">
            <h2>创作素材 · {work.sources.length}</h2>
            <Button
              disabled={locked || work.sources.length >= 8}
              onClick={() => setPicker(true)}
            >
              <Plus size={15} />
              添加
            </Button>
          </div>
          {work.sources.map((s, i) => {
            const reading = readDailyNote(s.edition_date, s.board, s.item_id);
            return (
              <article key={s.insight_ref + i}>
                <div className="wk-heading">
                  <small>
                    {i === 0 ? "主素材" : "参考"} · {boards[s.board]} ·{" "}
                    {s.edition_date}
                  </small>
                  {i > 0 && (
                    <button
                      className="wk-link"
                      disabled={locked}
                      aria-label={"移除 " + s.title}
                      onClick={() =>
                        void save({
                          sources: work.sources
                            .filter((_, j) => j !== i)
                            .map(keyOf),
                        })
                      }
                    >
                      <X size={16} />
                    </button>
                  )}
                </div>
                <Link to={dailyEntryPath(s.edition_date, s.board, s.item_id)}>
                  {s.title} <ArrowUpRight size={15} />
                </Link>
                {s.summary && <p>{s.summary}</p>}
                {!s.can_write && (
                  <p className="wk-alert">
                    请先在详情补齐{s.board === "products" ? "已审报告" : "依据"}
                    ，再检查新版。
                  </p>
                )}
                <div className="wk-line">
                  <button
                    className="wk-link"
                    disabled={locked}
                    onClick={() => checkUpdate(s, i)}
                  >
                    <RefreshCw size={13} />
                    检查新版
                  </button>
                  {!!reading && !note.includes(reading) && (
                    <button
                      className="wk-link"
                      disabled={busy}
                      onClick={() =>
                        setNote([note, reading].filter(Boolean).join("\n\n"))
                      }
                    >
                      带入阅读笔记
                    </button>
                  )}
                </div>
              </article>
            );
          })}
        </section>
        <div className="wk-main">
          <section className="wk-panel">
            <textarea
              rows={2}
              className="wk-title"
              aria-label="作品名称"
              disabled={busy}
              value={title}
              maxLength={500}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="作品名称"
            />
            <label className="wk-field">
              想帮读者回答什么问题？
              <textarea
                rows={2}
                disabled={busy}
                value={question}
                maxLength={2000}
                onChange={(e) => setQuestion(e.target.value)}
                placeholder="例如，现有工具已经够用的团队，还有必要迁移吗？"
              />
            </label>
            <label className="wk-field">
              我的笔记
              <textarea
                rows={6}
                disabled={busy}
                value={note}
                maxLength={20000}
                onChange={(e) => setNote(e.target.value)}
                placeholder="写下你的判断、具体案例、亲自验证过的结果，或者尚未想清楚的问题。"
              />
            </label>
            <label className="wk-opt">
              <input
                type="checkbox"
                checked={include}
                disabled={!note || locked}
                onChange={(e) => setInclude(e.target.checked)}
              />
              本次起稿允许使用我的笔记
            </label>
            <div className="wk-compose">
              <div className="wk-line">
                <span>
                  <FilePenLine size={17} /> 公众号
                </span>
                <select
                  aria-label="写作角色"
                  value={role}
                  onChange={(e) => setRole(e.target.value)}
                  disabled={busy}
                >
                  <option value="domain_editor">领域编辑</option>
                  <option value="practitioner">实践向作者</option>
                  <option value="technical">技术解读作者</option>
                </select>
              </div>
              <Button
                kind="primary"
                disabled={locked || !ready || inProgress.length > 0}
                onClick={generate}
              >
                {inProgress.length
                  ? "正在起稿"
                  : work.drafts.length
                    ? "另写一稿"
                    : "生成公众号初稿"}
                <ChevronRight size={16} />
              </Button>
            </div>
            <small>
              {dirty
                ? "保存修改后可以继续关联材料或起稿。"
                : !ready
                  ? "当前可以整理素材。所有来源满足写作条件后即可起稿。"
                  : "起稿使用所选材料和读者问题。未勾选的笔记仅保存在本机。"}
            </small>
          </section>
          <section className="wk-panel">
            <h2>公众号稿件</h2>
            {pending.map((j) => (
              <div className="wk-draft" key={j.id}>
                <Link
                  to={
                    "/workbench?job=" + encodeURIComponent(j.id) + "&mode=draft"
                  }
                >
                  {j.status === "failed"
                    ? "起稿未完成，查看原因和重试"
                    : "查看起稿进度"}{" "}
                  <ArrowUpRight size={15} />
                </Link>
              </div>
            ))}
            {work.drafts.length === 0 && !pending.length && (
              <p className="wk-muted">
                初稿生成后，可在这里继续编辑、预览和导出。
              </p>
            )}
            {work.drafts.map((d) => (
              <div key={d.id} className="wk-draft">
                <div>
                  <Link to={"/workbench/" + d.id + "?mode=draft"}>
                    {d.title} <ArrowUpRight size={15} />
                  </Link>
                  <small>
                    第 {d.revision} 版
                    {d.published_revision
                      ? " · 第 " + d.published_revision + " 版已发布"
                      : ""}
                  </small>
                </div>
                {d.revision !== d.published_revision && (
                  <Button disabled={locked} onClick={() => setPublishing(d)}>
                    登记发布
                  </Button>
                )}
              </div>
            ))}
          </section>
        </div>
      </div>
      {picker && (
        <SourcePicker
          work={work}
          onClose={() => setPicker(false)}
          onSaved={adopt}
        />
      )}
      {blocker.state === "blocked" && (
        <Modal title="作品有未保存的修改" onClose={() => blocker.reset()}>
          <div className="wk-modal">
            <p>离开会丢失这次对作品名称、读者问题和笔记的修改。</p>
            <Button onClick={() => blocker.proceed()}>
              放弃修改并离开
            </Button>{" "}
            <Button kind="primary" onClick={() => blocker.reset()}>
              继续编辑
            </Button>
          </div>
        </Modal>
      )}
      {update && (
        <Modal title="采用新版洞察？" onClose={() => setUpdate(undefined)}>
          <div className="wk-modal">
            <h3>{work.sources[update.index].title}</h3>
            <small>当前材料</small>
            <p>{work.sources[update.index].summary || "正文尚未完成"}</p>
            <small>更新后</small>
            <p>{update.summary || "材料版本已变更，请回到详情核实。"}</p>
            <p>仅更换后续起稿使用的材料，已有稿件保持原样。</p>
            <Button onClick={() => setUpdate(undefined)}>保留原版</Button>{" "}
            <Button
              kind="primary"
              disabled={busy}
              onClick={() =>
                void save({
                  sources: work.sources.map((s, i) =>
                    i === update.index ? update.key : keyOf(s),
                  ),
                })
              }
            >
              采用新版
            </Button>
            {error && <ErrorLine>{error}</ErrorLine>}
          </div>
        </Modal>
      )}
      {publishing && (
        <Modal
          title="登记已发布的版本"
          onClose={() => setPublishing(undefined)}
        >
          <div className="wk-modal">
            <p>
              确认《{publishing.title}》第 {publishing.revision}{" "}
              版已由你在公众号发布？此操作仅在本机记录，不会向微信发文。
            </p>
            <Button onClick={() => setPublishing(undefined)}>取消</Button>{" "}
            <Button
              kind="primary"
              disabled={busy}
              onClick={() =>
                void run(async () => {
                  adopt(
                    await send<Work>(path + "/publications", "POST", {
                      draft_id: publishing.id,
                      revision: publishing.revision,
                    }),
                  );
                  notify("已登记发布");
                })
              }
            >
              确认登记
            </Button>
            {error && <ErrorLine>{error}</ErrorLine>}
          </div>
        </Modal>
      )}
    </>
  );
}

export default function Works() {
  const { workId } = useParams();
  const [result, setResult] = useState<{
    id?: string;
    work?: Work;
    works?: Work[];
    error?: string;
  }>({});
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let ignore = false;
    setResult({ id: workId });
    async function load() {
      const data = workId
        ? { work: await api<Work>("/works/" + encodeURIComponent(workId)) }
        : await api<{ works: Work[] }>("/works");
      if (!ignore) setResult({ ...data, id: workId });
    }
    void load().catch((e) => {
      if (!ignore) setResult({ id: workId, error: e.message });
    });
    return () => {
      ignore = true;
    };
  }, [workId, retry]);
  return (
    <div className="wk-scroll">
      <div className="wk-page">
        {result.id === workId && result.error ? (
          <ErrorLine
            action={
              <Button onClick={() => setRetry((n) => n + 1)}>重试</Button>
            }
          >
            {result.error}
          </ErrorLine>
        ) : result.id === workId && result.work ? (
          <Desk key={workId} initial={result.work} />
        ) : result.id === workId && result.works ? (
          <Library works={result.works} />
        ) : (
          <p role="status">正在读取作品…</p>
        )}
      </div>
    </div>
  );
}
