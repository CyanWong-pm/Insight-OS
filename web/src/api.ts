export class ApiError extends Error {
  status: number;
  currentRevision?: number;
  constructor(message: string, status: number, currentRevision?: number) {
    super(message);
    this.status = status;
    this.currentRevision = currentRevision;
  }
}
export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      ...init,
      headers: { "Content-Type": "application/json", ...init?.headers },
    });
  } catch {
    throw new ApiError(
      "无法连接本地服务。请确认 Insight OS 正在运行，然后重试。",
      0,
    );
  }
  const payload = await response.json().catch(() => null);
  if (!response.ok)
    throw new ApiError(
      typeof payload?.detail === "string"
        ? payload.detail
        : `请求失败（${response.status}）`,
      response.status,
      payload?.current_revision,
    );
  return payload as T;
}
export const send = <T>(path: string, method: string, body?: unknown) =>
  api<T>(path, {
    method,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
export const safeUrl = (url?: string) => {
  try {
    const u = new URL(url || "");
    return ["http:", "https:"].includes(u.protocol) ? u.href : undefined;
  } catch {
    return undefined;
  }
};
export const date = (value?: string, full = false) => {
  if (!value) return "尚无记录";
  const d = new Date(value);
  return Number.isNaN(d.getTime())
    ? value
    : d.toLocaleString(
        "zh-CN",
        full
          ? {
              month: "long",
              day: "numeric",
              hour: "2-digit",
              minute: "2-digit",
            }
          : {
              month: "2-digit",
              day: "2-digit",
              hour: "2-digit",
              minute: "2-digit",
            },
      );
};
export const jobLabel = (status: string) =>
  ({
    queued: "等待开始",
    running: "正在研究",
    completed: "已完成",
    failed: "需要处理",
    cancelled: "已取消",
  })[status] || status;
export const active = (status: string) =>
  status === "queued" || status === "running";

export const dailyWritingPhases: Record<string, string> = {
  queued: "等待开始",
  starting: "启动任务",
  reading: "核对洞察和来源",
  planning: "策划文章大纲",
  media: "核验配图",
  writing: "撰写正文",
  reviewing: "核对正文",
  rendering: "排版并保存稿件",
  completed: "已完成",
  failed: "已失败",
  cancelled: "已取消",
};

export const sourceDate = (value?: string) => {
  if (!value) return "来源日期未知";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime())
    ? value
    : parsed.toLocaleDateString("zh-CN", {
        year: "numeric",
        month: "long",
        day: "numeric",
      });
};
