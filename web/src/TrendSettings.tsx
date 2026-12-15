import { useEffect, useRef, useState } from "react";
import { api, send } from "./api";
import type { Settings } from "./types";

type Receipt = { status: string; message: string };
type PersonalStatus = "unconfigured" | "scan" | "scanned" | "activating" | "connected" | "verify_code" | "expired" | "failed";
type PersonalLink = { status: PersonalStatus; message: string; qr_image?: string; bound?: boolean };

function localQr(source?: string) {
  if (!source) return undefined;
  if (/^data:image\/png;base64,[A-Za-z0-9+/=]+$/.test(source)) return source;
  try {
    const url = new URL(source, window.location.origin);
    return url.origin === window.location.origin ? url.href : undefined;
  } catch {
    return undefined;
  }
}

function canPoll(status?: PersonalStatus) {
  return status === "scan" || status === "scanned" || status === "activating";
}

export function TrendSettings({ settings, onSave }: { settings: Settings; onSave: (s: Settings) => void }) {
  const [url, setUrl] = useState("");
  const [enabled, setEnabled] = useState(false);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [receipt, setReceipt] = useState("");
  const [link, setLink] = useState<PersonalLink | null>(null);
  const [watching, setWatching] = useState(false);
  const [verifying, setVerifying] = useState(false);
  const [verifyCode, setVerifyCode] = useState("");
  const request = useRef<AbortController | null>(null);
  const timer = useRef<number | undefined>(undefined);
  const delivery = settings.wechat_delivery;
  const connected = link ? link.status === "connected" : Boolean(delivery?.personal_connected);
  const bound = connected || link?.status === "activating" || Boolean(link?.bound ?? delivery?.personal_bound);
  const rebind = link?.status === "expired" || link?.status === "failed";
  const canDeliver = connected || (!bound && Boolean(delivery?.configured));
  const qr = link?.status === "scan" ? localQr(link.qr_image) : undefined;
  useEffect(() => { setEnabled(Boolean(delivery?.enabled)); }, [delivery?.enabled]);

  function cancelRequests() {
    request.current?.abort();
    window.clearTimeout(timer.current);
  }
  useEffect(() => {
    const controller = new AbortController();
    request.current = controller;
    void api<PersonalLink>("/settings/wechat/personal/status", { signal: controller.signal }).then(result => {
      if (!controller.signal.aborted) setLink(result);
    }).catch(e => {
      if (!controller.signal.aborted) setLink({ status: "failed", message: e.message });
    });
    return cancelRequests;
  }, []);
  useEffect(() => {
    if (!canDeliver) return;
    let active = true;
    void api<Receipt>("/settings/wechat/status").then(r => { if (active) setReceipt(r.message); })
      .catch(e => { if (active) setReceipt(e.message); });
    return () => { active = false; };
  }, [canDeliver]);

  async function watch(action: "start" | "poll", code?: string) {
    cancelRequests();
    const controller = new AbortController();
    request.current = controller;
    setWatching(true);
    setVerifying(Boolean(code));
    setVerifyCode("");
    if (action === "start") setLink(null);

    async function step(method: "start" | "poll", pin?: string) {
      try {
        const result = await api<PersonalLink>(`/settings/wechat/personal/${method}`, {
          method: "POST", signal: controller.signal,
          body: pin ? JSON.stringify({ verify_code: pin }) : undefined,
        });
        if (controller.signal.aborted) return;
        setVerifying(false);
        setLink(previous => ({
          ...result,
          qr_image: result.status === "scan" ? (result.qr_image || previous?.qr_image) : undefined,
        }));
        if (canPoll(result.status)) {
          timer.current = window.setTimeout(() => void step("poll"), 2200);
        } else {
          setWatching(false);
          if (result.status === "connected") {
            try {
              const updated = await api<Settings>("/settings", { signal: controller.signal });
              if (!controller.signal.aborted) onSave(updated);
            } catch (e) {
              if (!controller.signal.aborted) setFeedback((e as Error).message);
            }
          }
        }
      } catch (e) {
        if (controller.signal.aborted) return;
        setLink(previous => ({
          status: "failed", message: (e as Error).message,
          bound: previous?.bound || previous?.status === "activating",
        }));
        setWatching(false);
        setVerifying(false);
      }
    }
    await step(action, code);
  }

  function pause() {
    cancelRequests();
    setWatching(false);
    setVerifying(false);
    setVerifyCode("");
  }

  async function save() {
    setFeedback(""); setBusy(true);
    try {
      const result = await send<Settings>("/settings", "PUT", {
        wework_webhook_url: url.trim(), wechat_daily_enabled: enabled,
      });
      onSave(result); setUrl(""); setFeedback("已保存微信设置。");
    } catch (e) { setFeedback((e as Error).message); }
    finally { setBusy(false); }
  }
  async function deliver(action: "test" | "send") {
    setBusy(true); setFeedback("");
    try {
      const response = await send<Receipt>(`/settings/wechat/${action}`, "POST");
      setReceipt(response.message);
      if (connected) {
        // WeChat can require a fresh private message before the next delivery.
        const state = await api<PersonalLink>("/settings/wechat/personal/status");
        setLink(state);
      }
    }
    catch (e) { setReceipt((e as Error).message); }
    finally { setBusy(false); }
  }

  return <form onSubmit={e => { e.preventDefault(); void save(); }}>
    <section className="settings-section">
      <div><h2>微信晨报</h2><p>接收当日产品深读安排和来源链接。</p></div>
      <div className="setting-fields">
        <div className="wechat-personal">
          <strong>个人微信</strong>
          <p role="status">{link?.message || (connected ? "已连接个人微信。" : watching ? "正在获取微信二维码…" : "用微信扫一扫连接 ClawBot。")}</p>
          {qr && <img className="wechat-login-qr" src={qr} alt="用个人微信扫描此二维码" />}
          {link?.status === "verify_code" && <label className="wechat-pin">
            微信显示的验证码
            <input inputMode="numeric" type="text" autoComplete="one-time-code" pattern="[0-9]*"
              value={verifyCode} maxLength={12} disabled={verifying}
              onChange={e => setVerifyCode(e.target.value.replace(/\D/g, ""))}
              onKeyDown={e => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  if (verifyCode && !verifying) void watch("poll", verifyCode);
                }
              }} />
          </label>}
          <div className="wechat-actions">
            {link?.status === "verify_code" && <button type="button" className="button" disabled={!verifyCode || verifying}
              onClick={() => void watch("poll", verifyCode)}>提交验证码</button>}
            {!watching && canPoll(link?.status) && <button type="button" className="button" onClick={() => void watch("poll")}>继续检查连接</button>}
            {!watching && (!bound || rebind) && !canPoll(link?.status) && link?.status !== "verify_code" &&
              <button type="button" className="button" onClick={() => void watch("start")}>
                {link?.status === "expired" ? "重新生成二维码" : "生成微信登录二维码"}
              </button>}
            {!watching && !connected && bound && !rebind && !canPoll(link?.status) && link?.status !== "verify_code" &&
              <button type="button" className="button" onClick={() => void watch("poll")}>检查微信连接</button>}
            {watching && <button type="button" className="button" onClick={pause}>暂停检查</button>}
          </div>
        </div>
        <details className="wechat-enterprise"><summary>企业微信群机器人{delivery?.configured ? "（已配置）" : "（可选）"}</summary>
          <label>企业微信机器人 Webhook
            <input type="password" autoComplete="off" spellCheck={false} value={url} onChange={e => setUrl(e.target.value)}
              placeholder={delivery?.configured ? "已保存，留空沿用" : "粘贴企业微信内部群机器人的 Webhook"} />
          </label>
          <p>单独使用此方式时，简报会发往机器人的接收群。绑定个人微信后，简报发给个人微信。</p>
        </details>
        <label className="checkbox-label"><input type="checkbox" checked={enabled}
          onChange={e => setEnabled(e.target.checked)} /> 每天 06:30 后，产品深读安排就绪时发送一次</label>
        <div className="settings-actions wechat-actions">
          <button className="button primary" disabled={busy || !delivery} type="submit">保存微信设置</button>
          <button className="button" type="button" disabled={busy || !canDeliver || (!bound && !!url.trim())} onClick={() => void deliver("test")}>发送测试消息</button>
          <button className="button" type="button" disabled={busy || !canDeliver || (!bound && !!url.trim())} onClick={() => void deliver("send")}>发送本期日报</button>
        </div>
        {feedback && <p role="status">{feedback}</p>}{receipt && <p role="status">{receipt}</p>}
      </div>
    </section>
  </form>;
}
