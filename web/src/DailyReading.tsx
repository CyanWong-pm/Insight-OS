import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { Bookmark, NotebookPen, RotateCcw } from "lucide-react";
import { Link } from "react-router-dom";
import type { BoardKey, Entry } from "./DailyBrief";
import { dailyEntryPath } from "./productEditorial";
import { changeMark, readMarks, readingStorageKey, type Mark, type Marks } from "./dailyNotes";

type Story = {board: BoardKey; entry: Entry};
type Reading = {marks: Marks; temporary: boolean; change: (key: string, patch: Mark) => void};
const Context = createContext<Reading | null>(null);
const storyKey = ({board, entry}: Story) => `${board}/${entry.id}`;

// Scope by the actual published day, never by the mutable "latest" alias.
export function ReadingProvider({day, children}: {day: string; children: ReactNode}) {
  const key = readingStorageKey(day);
  const [snapshot, setSnapshot] = useState(() => readMarks(key));
  const change = useCallback((id: string, patch: Mark) => {
    setSnapshot(changeMark(key, id, patch));
  }, [key]);
  useEffect(() => {
    function sync(event: StorageEvent) {
      if (event.key === key || event.key === null) setSnapshot(readMarks(key));
    }
    window.addEventListener("storage", sync);
    return () => window.removeEventListener("storage", sync);
  }, [key]);
  return <Context.Provider value={{...snapshot, change}}>{children}</Context.Provider>;
}

export function BookmarkButton({story, compact = false}: {story: Story; compact?: boolean}) {
  const {marks, change} = useContext(Context)!;
  const id = storyKey(story);
  const saved = Boolean(marks[id]?.saved);
  const label = saved ? "取消收藏" : "收藏";
  return <button type="button" className="daily-bookmark" title={label} aria-pressed={saved}
    aria-label={`${label} ${story.entry.title}`} onClick={() => change(id, {saved: !saved})}>
    <Bookmark size={16} fill={saved ? "currentColor" : "none"} aria-hidden />
    {!compact && (saved ? "已收藏" : "收藏")}
  </button>;
}

export function ReadingActions({story, stream}: {story: Story; stream: boolean}) {
  const {marks, temporary, change} = useContext(Context)!;
  const toolbar = useRef<HTMLDivElement>(null);
  const id = storyKey(story);
  const note = marks[id]?.note || "";
  const [removed, setRemoved] = useState("");
  useEffect(() => {
    const article = toolbar.current?.closest("article");
    if (!stream) { change(id, {opened: Date.now()}); return; }
    // Prefetched articles are not visits. Only remember an article when it enters the reading area.
    if (!article || !("IntersectionObserver" in window)) return;
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) change(id, {opened: Date.now()});
    }, {root: article.closest(".daily-scroll"), rootMargin: "0px 0px -65% 0px"});
    observer.observe(article);
    return () => observer.disconnect();
  }, [change, id, stream]);
  return <div ref={toolbar} className="daily-personal">
    <BookmarkButton story={story} />
    <details>
      <summary><NotebookPen size={16} aria-hidden />{note ? "我的笔记" : "记笔记"}</summary>
      <textarea aria-label={`阅读笔记 ${story.entry.title}`} value={note} rows={4}
        onChange={event => {change(id, {note: event.target.value}); setRemoved("");}}
        placeholder="写下判断、待验证的问题或想到的例子…" />
      {note && <button type="button" onClick={() => {setRemoved(note); change(id, {note: ""});}}>清空笔记</button>}
      {removed && <button type="button" onClick={() => {change(id, {note: removed}); setRemoved("");}}>
        <RotateCcw size={14} aria-hidden /> 撤销清空
      </button>}
    </details>
    {!stream && !temporary && <span>仅存本浏览器</span>}
    {temporary && <p role="status" className="daily-board-note">浏览器无法保存，刷新将丢失本次阅读进度、收藏和笔记。</p>}
  </div>;
}

export function ReadingShelf({day, stories, list}: {day: string; stories: Story[]; list: {board?: BoardKey; day: string}}) {
  const {marks, temporary, change} = useContext(Context)!;
  const [undo, setUndo] = useState("");
  const pinned = stories.filter(s => marks[storyKey(s)]?.saved || marks[storyKey(s)]?.note?.trim());
  const visited = stories.filter(s => marks[storyKey(s)]?.opened);
  const latest = visited.sort((a, b) => marks[storyKey(b)].opened! - marks[storyKey(a)].opened!)[0];
  const state = {dailyList: list, fromList: true};
  return <section className="daily-shelf" aria-label="本期阅读记录">
    <div>
      <span>{list.board ? "全榜" : "本期"}已浏览 {visited.length} / {stories.length} 篇</span>
      {latest && <Link title={latest.entry.title} to={dailyEntryPath(day, latest.board, latest.entry.id)} state={state}>
        继续阅读 · {latest.entry.title}
      </Link>}
      {!temporary && <span>按篇记录，仅存本浏览器</span>}
    </div>
    {temporary && <p role="status" className="daily-board-note">浏览器无法保存，刷新将丢失本次阅读进度、收藏和笔记。</p>}
    <details>
      <summary>{list.board ? "本榜" : "本期"}收藏与笔记 · {pinned.length}</summary>
      {undo && !marks[undo]?.saved && <button type="button" onClick={() => {change(undo, {saved: true}); setUndo("");}}>
        <RotateCcw size={14} aria-hidden /> 撤销取消收藏
      </button>}
      {!pinned.length && <p>点条目旁的书签即可收藏。详情里的笔记也会保留在这里。</p>}
      {pinned.map(story => {
        const id = storyKey(story);
        const mark = marks[id];
        return <div key={id}>
          <Link to={dailyEntryPath(day, story.board, story.entry.id)} state={state}>{story.entry.title}</Link>
          {mark.saved && <button type="button" onClick={() => {change(id, {saved: false}); setUndo(id);}}>取消收藏</button>}
          {mark.note?.trim() && <p>{mark.note}</p>}
        </div>;
      })}
    </details>
  </section>;
}
