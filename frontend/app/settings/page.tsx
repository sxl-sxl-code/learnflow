"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { Card, EmptyState, ErrorBanner, PageHeader, primaryButton, secondaryButton } from "@/components/ui";
import { ApiError, request } from "@/lib/api";
import { research, sourceLabels, type LiteratureSource } from "@/lib/research";
import { storage } from "@/lib/storage";

const services = {
  deepseek: {
    name: "DeepSeek", field: "API Key", logo: "D", color: "bg-blue-50 text-blue-700",
    description: "用于科研对话、论文精读、资料解析和自测。模型调用可能产生费用。",
    link: "https://platform.deepseek.com/api_keys", help: "获取 API Key",
  },
  openai: {
    name: "OpenAI", field: "API Key", logo: "AI", color: "bg-emerald-50 text-emerald-800",
    description: "使用 GPT 系列模型。OpenAI API 与 ChatGPT 订阅单独计费。",
    link: "https://platform.openai.com/api-keys", help: "获取 API Key",
  },
  anthropic: {
    name: "Claude", field: "API Key", logo: "C", color: "bg-orange-50 text-orange-800",
    description: "使用 Anthropic 的 Claude 模型，通过官方兼容接口调用。",
    link: "https://platform.claude.com/settings/keys", help: "获取 API Key",
  },
  gemini: {
    name: "Gemini", field: "API Key", logo: "G", color: "bg-indigo-50 text-indigo-800",
    description: "使用 Google AI Studio 的 Gemini API 密钥。",
    link: "https://aistudio.google.com/apikey", help: "获取 API Key",
  },
  custom: {
    name: "自定义接口", field: "API Key", logo: "＋", color: "bg-slate-100 text-slate-700",
    description: "选择支持 OpenAI Chat Completions 的服务。请使用对应地址的专用密钥，资料会发送到此地址。",
    link: "", help: "",
  },
  openalex: {
    name: "OpenAlex", field: "API Key", logo: "OA", color: "bg-teal-50 text-teal-800",
    description: "跨学科论文、学科筛选与引用", link: "https://openalex.org/settings/api", help: "获取密钥",
  },
  semantic: {
    name: "Semantic Scholar", field: "API Key", logo: "S", color: "bg-blue-50 text-blue-800",
    description: "学术论文与引用", link: "https://www.semanticscholar.org/product/api", help: "申请密钥",
  },
  pubmed: {
    name: "PubMed", field: "NCBI API Key", logo: "P", color: "bg-indigo-50 text-indigo-800",
    description: "生物医学与临床文献", link: "https://www.ncbi.nlm.nih.gov/account/settings/", help: "获取密钥",
  },
  serper: {
    name: "Google Scholar（Serper）", field: "Serper API Key", logo: "G", color: "bg-blue-50 text-blue-800",
    description: "连接测试、检索和热搜榜会使用 Serper 额度。", link: "https://serper.dev/api-key", help: "获取密钥",
  },
  wos: {
    name: "Web of Science Starter", field: "Clarivate API Key", logo: "W", color: "bg-indigo-50 text-indigo-800",
    description: "连接测试、检索和热搜榜会使用授权额度。", link: "https://developer.clarivate.com/apis/wos-starter", help: "申请密钥",
  },
  wanfang: {
    name: "万方数据", field: "万方 AppKey", logo: "万", color: "bg-teal-50 text-teal-800",
    description: "期刊、学位论文与会议论文", link: "https://www.wanfangdata.com.cn/", help: "万方数据",
  },
  github: {
    name: "GitHub", field: "Personal Access Token", logo: "GH", color: "bg-slate-900 text-white",
    description: "导入私有仓库中的科研技能，仅需 Contents 只读权限。",
    link: "https://github.com/settings/personal-access-tokens", help: "创建访问令牌",
  },
  zotero: {
    name: "Zotero", field: "API Key", logo: "Z", color: "bg-red-50 text-red-700",
    description: "在科研对话中检索个人在线文献库，读取题录和摘要。请授权个人库只读访问。",
    link: "https://www.zotero.org/settings/keys", help: "查看用户 ID 和密钥",
  },
};

type Service = keyof typeof services;
const providers = ["deepseek", "openai", "anthropic", "gemini", "custom"] as const;
type Provider = typeof providers[number];
type Connection = { saved: boolean; default: boolean; library_id?: string | null };
type Settings = {
  active: Provider | "server" | null;
  server_provider: Provider | null;
  profiles: Record<Provider, { model: string; base_url: string | null }>;
  custom_urls: string[];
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
  onChange: () => Promise<void>;
  onExpired: () => void;
}) {
  const info = services[service];
  const current = settings.services[service];
  const profile = providers.includes(service as Provider) ? settings.profiles[service as Provider] : null;
  const [model, setModel] = useState(profile?.model ?? "");
  const [models, setModels] = useState<string[]>([]);
  const [baseUrl, setBaseUrl] = useState(profile?.base_url || settings.custom_urls[0] || "");
  const [secret, setSecret] = useState("");
  const [visible, setVisible] = useState(false);
  const [library, setLibrary] = useState(current.library_id ?? "");
  const [busy, setBusy] = useState<Action | null>(null);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const draft = Boolean(secret.trim());
  const validUrl = service !== "custom" || settings.custom_urls.includes(baseUrl);
  const sameUrl = service !== "custom" || baseUrl === profile?.base_url;
  const ready = validUrl && (draft || (profile && current.saved && sameUrl && model.trim() !== profile.model)) &&
    (!profile || !!model.trim()) && (service !== "zotero" || /^[1-9][0-9]{0,15}$/.test(library));
  const testSaved = validUrl && sameUrl && !secret && current.saved && library === (current.library_id ?? "");
  const state = current.saved ? "个人密钥已保存" : current.default ? "服务器已配置" : "未配置";

  function resetFeedback() {
    setMessage("");
    setError("");
  }

  async function perform(action: Action) {
    if (busy) return;
    if (storage.getUserId() !== userId) return onExpired();
    if (action === "remove" && !window.confirm(`移除 ${info.name} 的个人密钥？${settings.active === service ? "之后将恢复服务器默认设置。" : ""}已导入的资料会保留。`)) return;
    resetFeedback();
    setBusy(action);
    const path = `/integrations/${service}`;
    const payload = JSON.stringify({ secret: secret.trim(), library_id: library || undefined,
      model: profile ? model.trim() || undefined : undefined, base_url: service === "custom" ? baseUrl : undefined });
    try {
      if (action === "test") {
        const result = await request<{ models: string[] }>(`${path}/test`, { method: "POST", body: testSaved ? undefined : payload });
        setModels(result.models);
        setMessage(profile ? `已连接，读取到 ${result.models.length} 个模型。请确认所选模型支持对话和工具调用。` : testSaved ? "已保存的密钥通过连接测试。" : "连接测试通过，点击保存后生效。");
      } else {
        const result = await request<Pick<Connection, "saved" | "library_id">>(
          action === "save" ? path : `${path}/remove`,
          { method: "POST", body: action === "save" ? payload : undefined },
        );
        if (!result.saved || draft) setModels([]);
        setLibrary(result.library_id ?? "");
        setSecret("");
        setVisible(false);
        await onChange();
        setMessage(result.saved ? "配置已保存。" : "个人密钥已移除。");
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
          {settings.active === service && <p className="mt-2 break-all text-xs text-blue-700">当前默认 · {profile?.model}</p>}
          {info.link && <a className="research-link mt-3 inline-block" href={info.link} target="_blank" rel="noopener noreferrer">{info.help} ↗</a>}
        </div>
        <form className="min-w-0 space-y-3" autoComplete="off" onSubmit={(e) => {
          e.preventDefault();
          if (ready && settings.storage_ready) void perform("save");
        }}>
          {service === "custom" && (settings.custom_urls.length ? (
            <label className="block text-sm font-medium">API 地址
              <select className="field mt-1.5 w-full" value={baseUrl} disabled={!!busy}
                onChange={(e) => { setBaseUrl(e.target.value); setModels([]); setSecret(""); resetFeedback(); }}>
                {!validUrl && <option value={baseUrl} disabled>地址已停用，请重新选择</option>}
                {settings.custom_urls.map((url) => <option key={url}>{url}</option>)}
              </select>
            </label>
          ) : <p className="text-sm text-amber-800">请管理员先在 LLM_CUSTOM_BASE_URLS 中添加可信 API 地址。</p>)}
          {profile && <label className="block text-sm font-medium">模型 ID
            <input className="field mt-1.5 w-full" value={model} required maxLength={160}
              placeholder="输入模型 ID 或测试连接后选择" disabled={!!busy || !validUrl}
              onChange={(e) => { setModel(e.target.value); resetFeedback(); }} />
          </label>}
          {profile && models.length > 0 && <select aria-label="从服务返回的模型中选择" className="field w-full"
            value={models.includes(model) ? model : ""} disabled={!!busy}
            onChange={(e) => { setModel(e.target.value); resetFeedback(); }}>
            <option value="" disabled>选择模型</option>
            {models.map((id) => <option value={id} key={id}>{id}</option>)}
          </select>}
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
                placeholder={current.saved && sameUrl ? "已保存，输入新密钥可替换" : `输入 ${info.name} ${info.field}`}
                autoComplete="new-password" spellCheck={false} autoCapitalize="none" maxLength={1024}
                value={secret} required={!profile || !current.saved || !sameUrl} disabled={!!busy || !validUrl} onChange={(e) => { setModels([]); setSecret(e.target.value); resetFeedback(); }} />
              <button type="button" className="absolute inset-y-0 right-0 px-4 text-xs text-blue-700"
                disabled={!secret} aria-pressed={visible} onClick={() => setVisible(!visible)}>{visible ? "隐藏" : "显示"}</button>
            </div>
          </div>
          {service === "zotero" && current.saved && !testSaved && !secret &&
            <p className="text-xs text-slate-600">更换用户 ID 时，请重新输入对应的 API Key。</p>}
          <div className="flex flex-wrap items-center gap-2 pt-1">
            <button type="submit" className={primaryButton} disabled={!!busy || !ready || !settings.storage_ready}>
              {busy === "save" ? "保存中…" : profile ? "保存配置" : current.saved ? "替换密钥" : "保存密钥"}
            </button>
            <button type="button" className={secondaryButton} disabled={!!busy || (!testSaved && !(profile ? draft && validUrl : ready))}
              onClick={() => perform("test")}>{busy === "test" ? "测试中…" : "测试连接"}</button>
            {current.saved && <button type="button" className="ml-auto p-2 text-sm text-red-700"
              disabled={!!busy} onClick={() => perform("remove")}>移除密钥</button>}
          </div>
          {message && <p role="status" className="text-sm text-emerald-700">{message}</p>}
          {error && <ErrorBanner message={error} />}
        </form>
      </Card>
    </div>
  );
}

const sources = ["openalex", "semantic", "pubmed", "serper", "wos", "wanfang"] as const;
const publicSources = ["arxiv", "crossref", "datacite", "paperhub", "nssd", "yiigle"] as const;
function SourceSettings({settings, userId, refresh, expired}: {
  settings: Settings; userId: string; refresh: () => Promise<void>; expired: () => void;
}) {
  const [source, setSource] = useState<LiteratureSource>();
  const [editing, setEditing] = useState<typeof sources[number]>();
  useEffect(() => {
    if (editing) document.getElementById(editing)?.scrollIntoView({ block: "nearest" });
  }, [editing]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    if (window.location.hash === "#sources") document.getElementById("sources")?.scrollIntoView();
    research.defaults().then(data => { if (live) setSource(data.provider || "auto"); })
      .catch(() => { if (live) setError("无法读取默认数据源。"); });
    return () => { live = false; };
  }, []);
  return <section id="sources" className="scroll-mt-6 space-y-3">
    <Card className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-lg font-semibold">文献数据源</h2>
        <label className="flex max-w-full flex-wrap items-center gap-2 text-sm">默认数据源
          <select className="field max-w-full sm:max-w-64" value={source ?? "auto"} disabled={!source || busy}
            onChange={async e => {
              if (userId !== storage.getUserId()) return expired();
              const next = e.target.value as LiteratureSource;
              setBusy(true); setError("");
              try { await research.setDefault(next); setSource(next); }
              catch { setError("未能保存默认数据源。"); }
              finally { setBusy(false); }
            }}>
            {Object.entries(sourceLabels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
        </label>
      </div>
      {error && <ErrorBanner message={error} />}
      <div className="grid gap-x-10 text-sm lg:grid-cols-2">
        <div className="divide-y divide-slate-100">
        {sources.map(key => <div key={key} className="flex flex-wrap items-center justify-between gap-2 py-3">
          <span>{sourceLabels[key]}</span>
          <button className="research-link" aria-expanded={editing === key}
            aria-label={sourceLabels[key] + " 密钥"} onClick={() => setEditing(editing === key ? undefined : key)}>
            {editing === key ? "收起" : settings.services[key]?.saved ? "管理密钥" : ["serper", "wos", "wanfang"].includes(key) ? "配置密钥" : "配置密钥（可选）"}
          </button>
        </div>)}
        </div>
        <div className="divide-y divide-slate-100 max-lg:border-t max-lg:border-slate-100">
        {publicSources.map(key => <div key={key} className="flex flex-wrap justify-between gap-2 py-3">
          <span>{sourceLabels[key]}</span><span>无需密钥</span>
        </div>)}
        </div>
      </div>
    </Card>
    {editing && <ConnectionCard key={editing} service={editing} userId={userId} settings={settings} onExpired={expired} onChange={refresh} />}
  </section>;
}

export default function SettingsPage() {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [userId, setUserId] = useState<string | null>(null);
  const [login, setLogin] = useState(false);
  const [provider, setProvider] = useState<Provider>("deepseek");
  const [switching, setSwitching] = useState(false);
  const [switchError, setSwitchError] = useState("");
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
      setProvider(data.active && data.active !== "server" ? data.active : data.server_provider || "deepseek");
      setSettings(data);
    }).catch((err) => {
      if (controller.signal.aborted) return;
      if (err instanceof ApiError && err.status === 401) setLogin(true);
      else setFailed(true);
    });
    return () => { controller.abort(); window.removeEventListener("storage", checkAccount); };
  }, []);

  if (login) return <EmptyState title="登录后管理 API 设置" description="为你的账户配置模型服务、GitHub 和 Zotero。"
    action={<Link href="/auth?next=settings" className={primaryButton} onClick={() => storage.clearAuth()}>前往登录</Link>} />;
  if (failed) return <EmptyState title="无法读取 API 设置" description="请检查后端服务是否已启动并更新。"
    action={<button className={secondaryButton} onClick={() => window.location.reload()}>重新加载</button>} />;
  if (!settings || !userId) return <p className="text-sm text-slate-500">正在读取 API 设置…</p>;

  async function refresh() {
    setSettings(await request<Settings>("/integrations", { cache: "no-store" }));
  }

  async function switchModel(value: string) {
    if (storage.getUserId() !== userId) return setLogin(true);
    setSwitching(true);
    setSwitchError("");
    try {
      await request("/integrations/default/" + value, { method: "POST" });
      await refresh();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return setLogin(true);
      setSwitchError(err instanceof ApiError ? err.message : "模型切换失败，请刷新后重试。");
    } finally {
      setSwitching(false);
    }
  }

  return (
    <div className="mx-auto max-w-5xl space-y-5">
      <PageHeader title="API 设置" description="密钥仅供当前账户使用。服务器加密保存后，只能替换或移除。" />
      {!settings.storage_ready && <ErrorBanner message="密钥存储不可用，请联系管理员检查 INTEGRATION_ENCRYPTION_KEY。" />}
      {!settings.agent_enabled ? <p className="rounded-xl bg-amber-50 p-4 text-sm text-amber-900">服务器尚未开启 AI 阅读和科研对话。请管理员启用 AGENT_ENABLED。</p> :
        !settings.harness ? <p className="text-sm text-amber-900">个人 Zotero 查询需要管理员启用 harness 运行模式。</p> :
        !settings.server_provider && settings.active === "server" && <p className="text-sm text-slate-600">请先配置一个模型服务。</p>}
      <Card className="space-y-4">
        <label className="block text-sm font-semibold">默认模型
          <select className="field mt-2 w-full" disabled={switching || !settings.storage_ready}
            value={settings.active ?? ""} onChange={(e) => void switchModel(e.target.value)}>
            {!settings.active && <option value="" disabled>请重新选择默认模型</option>}
            <option value="server">{settings.server_provider ? `服务器默认 · ${services[settings.server_provider].name} · ${settings.model}` : "服务器未配置模型"}</option>
            {providers.filter((p) => settings.services[p].saved).map((p) => (
              <option key={p} value={p}>{services[p].name} · {settings.profiles[p].model}</option>
            ))}
          </select>
        </label>
        {switchError && <ErrorBanner message={switchError} />}
        <p className="text-xs leading-5 text-slate-600">首次保存的个人模型会自动启用。默认模型用于科研对话、阅读、资料解析和自测。切换立即生效，调用可能产生费用。</p>
        <div className="flex flex-wrap gap-2" aria-label="配置模型服务">
          {providers.map((p) => <button type="button" key={p} aria-pressed={provider === p}
            className={provider === p ? primaryButton : secondaryButton} onClick={() => setProvider(p)}>
            {services[p].name}{settings.services[p].saved && " ✓"}
          </button>)}
        </div>
      </Card>
      <SourceSettings userId={userId} settings={settings} refresh={refresh} expired={() => setLogin(true)} />
      {([provider, "github", "zotero"] as Service[]).map((service) => (
        <ConnectionCard key={service} service={service} userId={userId} settings={settings}
          onExpired={() => setLogin(true)} onChange={refresh} />
      ))}
      <p className="text-xs leading-5 text-slate-500">测试连接只检查服务访问权限。使用 AI 功能时，相关资料片段或检索结果会发送给模型服务。移除密钥后，如有服务器默认配置，将自动恢复使用。</p>
    </div>
  );
}
