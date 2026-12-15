import { useState } from "react";
import { safeUrl } from "./api";

export function videoTimestamp(seconds?: number | null) {
  if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds < 0) return "";
  const whole = Math.floor(seconds);
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}

export function VisualSource({kind, page, video, seconds}: {
  kind?: string; page?: string; video?: string; seconds?: number | null;
}) {
  const [showVideo, setShowVideo] = useState(false);
  const labels: Record<string, string> = {
    official_image: "官方原图", page_capture: "网页截图", official_page_capture: "官网截图",
    official_demo_capture: "官方演示截图", video_frame: "演示视频画面", editorial_diagram: "编辑示意图",
  };
  const stamp = videoTimestamp(seconds);
  const isFrame = kind === "video_frame" || Boolean(stamp);
  const pageUrl = safeUrl(page);
  const host = pageUrl ? new URL(pageUrl).hostname.toLowerCase() : "";
  const launchPage = host === "producthunt.com" || host.endsWith(".producthunt.com");
  const label = isFrame ? labels.video_frame
    : launchPage && kind === "official_image" ? "发布者提供的图片"
    : launchPage && kind?.includes("capture") ? "发布页截图"
    : labels[kind || ""] || "来源配图";
  const videoUrl = isFrame ? safeUrl(video) : undefined;
  let playback = videoUrl;
  const directVideo = videoUrl && /\.(mp4|m4v|webm|ogv|mov)$/i.test(new URL(videoUrl).pathname);
  if (videoUrl && directVideo && stamp) {
    const address = new URL(videoUrl);
    address.hash = `t=${seconds}`;
    playback = address.href;
  }
  return <><small className="visual-source">
    <span>{label}{isFrame && stamp && ` · ${stamp}`}</span>
    {pageUrl && <a href={pageUrl} target="_blank" rel="noreferrer">来源页面</a>}
    {directVideo && <button type="button" aria-expanded={showVideo} onClick={() => setShowVideo(value => !value)}>
      {showVideo ? "收起视频" : "在此查看视频"}
    </button>}
    {playback && playback !== pageUrl && <a href={playback} target="_blank" rel="noreferrer">查看原视频</a>}
  </small>
    {directVideo && showVideo && <video className="visual-source-player" aria-label={`演示原视频 ${stamp}`}
      controls playsInline preload="metadata" src={playback}/>}
  </>;
}
