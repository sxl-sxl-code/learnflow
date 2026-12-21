"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { Card, EmptyState, ErrorBanner, PageHeader, primaryButton, secondaryButton } from "@/components/ui";
import { ApiError, request } from "@/lib/api";
import { storage } from "@/lib/storage";

const services = {
  deepseek: {
    name: "DeepSeek", field: "API Key", logo: "D", color: "bg-blue-50 text-blue-700",
    description: "用于科研对话、论文精读、资料解析和自测。模型调用可能产生费用。",
    link: "https://platform.deepseek.com/api_keys", help: "获取 API Key",
  },
  github: {
    name: "GitHub", field: "Personal Access Token", logo: "GH", color: "bg-slate-900 text-white",
    description: "从「资料导入」读取 GitHub 仓库。建议只授予所需仓库的 Contents 只读权限。",
    link: "https://github.com/settings/personal-access-tokens", help: "创建访问令牌",
  },
  zotero: {
    name: "Zotero", field: "API Key", logo: "Z", color: "bg-red-50 text-red-700",
    description: "在科研对话中检索个人在线文献库，读取题录和摘要。请授权个人库只读访问。",
    link: "https://www.zotero.org/settings/keys", help: "查看用户 ID 和密钥",
  },
};

type Service = keyof typeof services;
type Connection = { saved: boolean; default: boolean; library_id?: string | null };
type Settings = {
  storage_ready: boolean;
  agent_enabled: boolean;
  harness: boolean;
  model: string;
  services: Record<Service, Connection>;
};
type Action = "save" | "test" | "remove";

function ConnectionCard({ service, settings, userId, onChange, onExpired }: {
  service: Service;
  settings: Settings;
  userId: string;
  onChange: (value: Connection) => void;
  onExpired: () => void;
}) {
  const info = services[service];
  const current = settings.services[service];
  const [secret, setSecret] = useState("");
  const [visible, setVisible] = useState(false);
  const [library, setLibrary] = useState(current.library_id ?? "");
  const [busy, setBusy] = useState<Action | null>(null);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const draft = Boolean(secret.trim());
  const ready = draft && (service !== "zotero" || /^[1-9][0-9]{0,15}$/.test(library));
  const testSaved = !secret && current.saved && library === (current.library_id ?? "");
  const state = current.saved ? "个人密钥已保存" : current.default ? "使用服务器配置" : "未配置";

  function resetFeedback() {
    setMessage("");
    setError("");
  }

  async function perform(action: Action) {
    if (busy) return;
    if (storage.getUserId() !== userId) return onExpired();
    if (action === "remove" && !window.confirm(`移除 ${info.name} 的个人密钥？${current.default ? "之后将使用服务器配置。" : ""}已导入的资料会保留。`)) return;
    resetFeedback();
    setBusy(action);
    const path = `/integrations/${service}`;
    const payload = JSON.stringify({ secret: secret.trim(), library_id: library || undefined });
    try {
      if (action === "test") {
        await request(`${path}/test`, { method: "POST", body: testSaved ? undefined : payload });
        setMessage(testSaved ? "已保存的密钥通过连接测试。" : "连接测试通过，点击保存后生效。");
      } else {
        const result = await request<Pick<Connection, "saved" | "library_id">>(
          action === "save" ? path : `${path}/remove`,
          { method: "POST", body: action === "save" ? payload : undefined },
        );
        setLibrary(result.library_id ?? "");
        setSecret("");
        setVisible(false);
        onChange({ ...current, ...result });
        setMessage(result.saved ? "个人密钥已保存。" : "个人密钥已移除。");
      }
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return onExpired();
      setError(err instanceof ApiError ? err.message : "无法连接服务器，请稍后重试。");
    } finally {
      setBusy(null);
    }
  }

  return (
    <div id={service} className="scroll-mt-6">
      <Card className="grid gap-5 lg:grid-cols-[minmax(15rem,0.8fr)_minmax(0,1.2fr)] lg:gap-10 lg:p-6">
        <div>
          <div className="flex flex-wrap items-center gap-2.5">
            <span aria-hidden className={`grid size-9 place-items-center rounded-xl text-sm font-bold ${info.color}`}>{info.logo}</span>
            <h2 className="text-lg font-semibold text-slate-950">{info.name}</h2>
            <span className={`rounded-full px-2.5 py-1 text-xs ${current.saved ? "bg-emerald-50 text-emerald-800" : current.default ? "bg-blue-50 text-blue-700" : "bg-slate-100 text-slate-500"}`}>{state}</span>
          </div>
          <p className="mt-3 text-sm leading-6 text-slate-600">{info.description}</p>
          {service === "deepseek" && <p className="mt-1 break-all text-xs text-slate-500">当前模型 · {settings.model}</p>}
          <a className="research-link mt-3 inline-block" href={info.link} target="_blank" rel="noopener noreferrer">{info.help} ↗</a>
        </div>
        <form className="min-w-0 space-y-3" autoComplete="off" onSubmit={(e) => {
          e.preventDefault();
          if (ready && settings.storage_ready) void perform("save");
        }}>
          {service === "zotero" && <label className="block text-sm font-medium">
            Zotero 用户 ID
            <input className="field mt-1.5 w-full" inputMode="numeric" maxLength={16} pattern="[1-9][0-9]{0,15}"
              required placeholder="个人文献库的数字 ID" value={library} disabled={!!busy}
              onChange={(e) => { setLibrary(e.target.value.trim()); resetFeedback(); }} />
          </label>}
          <div>
            <label htmlFor={`${service}-secret`} className="text-sm font-medium">{info.field}</label>
            <div className="relative mt-1.5">
              <input id={`${service}-secret`} type={visible ? "text" : "password"} className="field w-full pr-16"
                placeholder={current.saved ? "已保存，输入新密钥可替换" : `输入 ${info.name} ${info.field}`}
                autoComplete="new-password" spellCheck={false} autoCapitalize="none" maxLength={1024}
                value={secret} required disabled={!!busy} onChange={(e) => { setSecret(e.target.value); resetFeedback(); }} />
              <button type="button" className="absolute inset-y-0 right-0 px-4 text-xs text-blue-700"
                disabled={!secret} aria-pressed={visible} onClick={() => setVisible(!visible)}>{visible ? "隐藏" : "显示"}</button>
            </div>
          </div>
          {service === "zotero" && current.saved && !testSaved && !secret &&
            <p className="text-xs text-slate-600">更换用户 ID 时，请重新输入对应的 API Key。</p>}
          <div className="flex flex-wrap items-center gap-2 pt-1">
            <button type="submit" className={primaryButton} disabled={!!busy || !ready || !settings.storage_ready}>
              {busy === "save" ? "保存中…" : current.saved ? "替换密钥" : "保存密钥"}
            </button>
            <button type="button" className={secondaryButton} disabled={!!busy || (!ready && !testSaved)}
              onClick={() => perform("test")}>{busy === "test" ? "测试中…" : "测试连接"}</button>
            {current.saved && <button type="button" className="ml-auto p-2 text-sm text-red-700"
              disabled={!!busy} onClick={() => perform("remove")}>移除</button>}
          </div>
          {message && <p role="status" className="text-sm text-emerald-700">{message}</p>}
          {error && <ErrorBanner message={error} />}
        </form>
      </Card>
    </div>
  );
}

export default function SettingsPage() {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [userId, setUserId] = useState<string | null>(null);
  const [login, setLogin] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    const owner = storage.getUserId();
    function checkAccount() {
      if (owner !== storage.getUserId()) window.location.reload();
    }
    window.addEventListener("storage", checkAccount);
    request<Settings>("/integrations", { signal: controller.signal, cache: "no-store" }).then((data) => {
      if (!owner) return setLogin(true);
      setUserId(owner);
      setSettings(data);
    }).catch((err) => {
      if (controller.signal.aborted) return;
      if (err instanceof ApiError && err.status === 401) setLogin(true);
      else setFailed(true);
    });
    return () => { controller.abort(); window.removeEventListener("storage", checkAccount); };
  }, []);

  if (login) return <EmptyState title="登录后管理 API 设置" description="为你的账户配置 DeepSeek、GitHub 和 Zotero。"
    action={<Link href="/auth?next=settings" className={primaryButton} onClick={() => storage.clearAuth()}>前往登录</Link>} />;
  if (failed) return <EmptyState title="无法读取 API 设置" description="请检查后端服务是否已启动并更新。"
    action={<button className={secondaryButton} onClick={() => window.location.reload()}>重新加载</button>} />;
  if (!settings || !userId) return <p className="text-sm text-slate-500">正在读取 API 设置…</p>;

  return (
    <div className="mx-auto max-w-5xl space-y-5">
      <PageHeader eyebrow="Integrations" title="API 设置" description="个人密钥仅对当前账户生效。密钥在服务器加密保存，保存后无法查看原文。你可以随时替换或移除。" />
      {!settings.storage_ready && <ErrorBanner message="密钥存储不可用，请联系管理员检查 INTEGRATION_ENCRYPTION_KEY。" />}
      {!settings.agent_enabled ? <p className="rounded-xl bg-amber-50 p-4 text-sm text-amber-900">服务器尚未开启 AI 阅读和科研对话。请管理员启用 AGENT_ENABLED。</p> :
        !settings.harness ? <p className="text-sm text-amber-900">个人 Zotero 查询需要管理员启用 harness 运行模式。</p> :
        !settings.services.deepseek.default && !settings.services.deepseek.saved && <p className="text-sm text-slate-600">要在科研对话中查询 Zotero，请先配置 DeepSeek。</p>}
      {(Object.keys(services) as Service[]).map((service) => (
        <ConnectionCard key={service} service={service} userId={userId} settings={settings}
          onExpired={() => setLogin(true)}
          onChange={(value) => setSettings((prev) => prev && ({ ...prev, services: { ...prev.services, [service]: value } }))} />
      ))}
      <p className="text-xs leading-5 text-slate-500">测试连接只检查服务访问权限。使用 AI 功能时，相关资料片段或检索结果会发送给模型服务。移除密钥后，如有服务器默认配置，将自动恢复使用。</p>
    </div>
  );
}
