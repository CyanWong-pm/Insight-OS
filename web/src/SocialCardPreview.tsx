import { useEffect, useRef, useState } from "react";

// Scale the finalized 1080px document as a whole. Reflowing its text to the
// viewport would change pagination and stop matching the exported PNGs.
export function SocialCardPreview({ src, title }: { src: string; title: string }) {
  const container = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ width: 430, height: 600 });
  useEffect(() => {
    const element = container.current;
    if (!element) return;
    const update = () => setSize({ width: element.clientWidth, height: element.clientHeight });
    update();
    const observer = new ResizeObserver(update);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const scale = Math.max(1, size.width) / 1080;
  return <div ref={container} className="xhs-preview-frame" data-card-scale={scale}>
    <iframe title={title} src={src} sandbox="" className="xhs-static-preview"
      style={{ width: 1080, height: Math.max(1, size.height) / scale, transform: `scale(${scale})` }} />
  </div>;
}
