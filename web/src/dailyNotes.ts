// Reading history and notes belong to the browser. The author explicitly
// chooses whether to import a note into a server-side work.
type Mark = {opened?: number; saved?: boolean; note?: string};
type Marks = Record<string, Mark>;
const fallback = new Map<string, Marks>();

export function readingStorageKey(day: string) {
  return "insight-os:daily-reader:v1:" + day;
}

export function readMarks(key: string) {
  const memory = fallback.get(key);
  if (memory) return {marks: memory, temporary: true};
  try {
    const data = JSON.parse(localStorage.getItem(key) || "{}");
    if (!data || typeof data !== "object" || Array.isArray(data)) throw new TypeError();
    const marks: Marks = {};
    for (const [id, mark] of Object.entries(data)) {
      if (!mark || typeof mark !== "object") continue;
      marks[id] = {
        opened: "opened" in mark && typeof mark.opened === "number" ? mark.opened : undefined,
        saved: "saved" in mark && mark.saved === true,
        note: "note" in mark && typeof mark.note === "string" ? mark.note : undefined,
      };
    }
    return {marks, temporary: false};
  } catch {
    return {marks: {} as Marks, temporary: true};
  }
}

export function changeMark(key: string, id: string, patch: Mark) {
  const previous = readMarks(key);
  const marks = {...previous.marks, [id]: {...previous.marks[id], ...patch}};
  let temporary = previous.temporary;
  if (!temporary) {
    try { localStorage.setItem(key, JSON.stringify(marks)); }
    catch { temporary = true; }
  }
  if (temporary) fallback.set(key, marks);
  return {marks, temporary};
}

export function readDailyNote(day: string, board: string, itemId: string): string {
  return readMarks(readingStorageKey(day)).marks[`${board}/${itemId}`]?.note || "";
}

export type { Mark, Marks };
