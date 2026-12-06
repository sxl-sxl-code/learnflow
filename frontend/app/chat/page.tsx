"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent, KeyboardEvent } from "react";

import { AnswerContent } from "@/components/answer-content";
import { EmptyState, ErrorBanner, primaryButton } from "@/components/ui";
import { api, ApiError } from "@/lib/api";
import { citationRows, friendlyError, newThread, readChat, saveChat, sourceLabel, sourceText, sourceTitle, terminationMessage } from "@/lib/chat";
import type { ChatSession, ChatThread, ChatTurn } from "@/lib/chat";
import { storage } from "@/lib/storage";
import type { Resource } from "@/lib/types";

const starters = [
  { title: "读懂一篇论文", description: "检索文献，梳理研究问题与方法", icon: "book", prompt: "请在我的 Zotero 文献库中查找多模态联邦学习相关论文，选一篇读取摘要，用中文解释研究问题和主要方法，并注明来源。" },
  { title: "复盘我的学习", description: "结合掌握度与记忆找到薄弱点", icon: "chart", prompt: "结合我已有的掌握度和学习记忆，帮我找出最需要加强的知识点。没有记录的部分请明确说明。" },
  { title: "解释学习资料", description: "从选中的资料里寻找有据可查的答案", icon: "layers", prompt: "请根据我选中的学习资料，梳理最重要的三个知识点及它们之间的关系，并引用原文依据。" },
  { title: "安排一次复习", description: "查看已有任务，给出今天的学习建议", icon: "calendar", prompt: "查看我今天的复习任务，结合掌握度给出复习建议。只提供建议，不修改现有记录。" },
];

function Icon({ name, className = "size-5" }: { name: string; className?: string }) {
  const paths: Record<string, React.ReactNode> = {
    plus: <path d="M12 5v14M5 12h14" />,
    send: <><path d="m5 12 7-7 7 7M12 5v14" /></>,
    chat: <><path d="M20 11.5a7.5 7.5 0 0 1-7.5 7.5H5l-2 2v-8.5A7.5 7.5 0 0 1 10.5 5h2A7.5 7.5 0 0 1 20 11.5Z" /><path d="M7 10h8M7 14h5" /></>,
    book: <><path d="M12 6v15M3 4h5a4 4 0 0 1 4 3 4 4 0 0 1 4-3h5v15h-5a4 4 0 0 0-4 2 4 4 0 0 0-4-2H3Z" /></>,
    chart: <><path d="M4 4v16h16M8 15v-4M12 15V7M16 15v-6" /></>,
    layers: <><path d="m12 3 9 5-9 5-9-5 9-5ZM3 12l9 5 9-5M3 16l9 5 9-5" /></>,
    calendar: <><rect x="4" y="5" width="16" height="16" rx="3" /><path d="M8 3v4M16 3v4M4 10h16m-11 5 2 2 4-4" /></>,
    arrow: <path d="m5 12 14 0m-5-5 5 5-5 5" />,
    check: <path d="m5 12 4 4L19 6" />,
    chevron: <path d="m6 9 6 6 6-6" />,
  };
  return <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round" className={className} aria-hidden="true">{paths[name] ?? paths.chat}</svg>;
}

export default function ChatPage() {
  const [userId, setUserId] = useState<string | null>(null);
  const [hydrated, setHydrated] = useState(false);
  const [session, setSession] = useState<ChatSession>({ threads: [], selectedId: "" });
  const [draft, setDraft] = useState("");
  const [resources, setResources] = useState<Resource[]>([]);
  const [resourceError, setResourceError] = useState("");
  const [resourcesLoading, setResourcesLoading] = useState(false);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState("");
  const endRef = useRef<HTMLDivElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const abortRef = useRef<AbortController | null>(null);
  const sendingRef = useRef(false);

  useEffect(() => {
    const id = storage.getUserId();
    // Hydrate account-scoped, tab-local history after mount, never during server rendering.
    setUserId(id);
    if (id) setSession(readChat(id));
    const prompt = new URLSearchParams(window.location.search).get("prompt");
    if (prompt) setDraft(prompt.slice(0, 4000));
    setHydrated(true);
    const onAccountChange = (event: StorageEvent) => {
      if (event.key !== "learnflow.auth") return;
      abortRef.current?.abort();
      const nextId = storage.getUserId();
      try {
        const previousId = JSON.parse(event.oldValue ?? "null")?.user_id;
        if (previousId && previousId !== nextId) sessionStorage.removeItem(`learnflow.chat.${previousId}`);
      } catch { /* Ignore a malformed previous session. */ }
      setUserId(nextId);
      setSession(nextId ? readChat(nextId) : { threads: [], selectedId: "" });
      setResources([]);
      setDraft("");
      setPickerOpen(false);
    };
    window.addEventListener("storage", onAccountChange);
    return () => {
      window.removeEventListener("storage", onAccountChange);
      abortRef.current?.abort();
    };
  }, []);

  useEffect(() => { if (userId && hydrated) saveChat(userId, session); }, [session, userId, hydrated]);

  const loadResources = useCallback(async () => {
    setResourcesLoading(true);
    setResourceError("");
    try { setResources(await api.resources()); }
    catch { setResourceError("学习资料暂时加载失败。你仍可查询文献与个人学习记录。"); }
    finally { setResourcesLoading(false); }
  }, []);

  useEffect(() => {
    if (userId) {
        void loadResources();
    }
  }, [userId, loadResources]);

  const thread = session.threads.find((item) => item.id === session.selectedId) ?? session.threads[0];
  const turns = thread?.turns ?? [];
  const sources = useMemo(() => citationRows(thread?.turns ?? []), [thread]);
  const parent = [...turns].reverse().find((turn) => turn.result?.status === "completed")?.result;
  const atTurnLimit = (parent?.telemetry.turn_depth ?? -1) >= 5;
  const needsRecovery = turns.some((turn) => turn.error);
  const selectedResources = resources.filter((resource) => thread?.resourceIds.includes(resource.id));

  useEffect(() => {
    if (!turns.length) scrollRef.current?.scrollTo({ top: 0, behavior: "instant" });
    else endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [thread?.id, turns.length, busy]);

  function updateThread(id: string, update: (current: ChatThread) => ChatThread) {
    setSession((current) => ({ ...current, threads: current.threads.map((item) => item.id === id ? update(item) : item) }));
  }

  function startNew() {
    if (sendingRef.current) return;
    const next = newThread();
    setSession((current) => ({ threads: [next, ...current.threads.filter((item) => item.turns.length)].slice(0, 12), selectedId: next.id }));
    setDraft("");
    setPickerOpen(false);
    inputRef.current?.focus();
  }

  async function execute(threadId: string, turn: ChatTurn) {
    if (sendingRef.current) return;
    sendingRef.current = true;
    setBusy(true);
    abortRef.current = new AbortController();
    updateThread(threadId, (item) => ({ ...item, turns: item.turns.map((t) => t.id === turn.id ? { ...t, pending: true, error: undefined } : t) }));
    try {
      if (storage.getUserId() !== userId) throw new ApiError("登录状态已变化", 401);
      const result = await api.runAgent(turn.payload, turn.requestId, abortRef.current.signal);
      updateThread(threadId, (item) => ({ ...item, turns: item.turns.map((t) => t.id === turn.id ? { ...t, result, pending: false, error: undefined } : t) }));
    } catch (error) {
      updateThread(threadId, (item) => ({ ...item, turns: item.turns.map((t) => t.id === turn.id ? { ...t, pending: false, error: friendlyError(error) } : t) }));
    } finally {
      setBusy(false);
      sendingRef.current = false;
      abortRef.current = null;
    }
  }

  function submit(event?: FormEvent) {
    event?.preventDefault();
    if (!thread || !draft.trim() || sendingRef.current || atTurnLimit || needsRecovery) return;
    const turn: ChatTurn = {
      id: crypto.randomUUID(), requestId: crypto.randomUUID(), pending: true,
      payload: { task: draft.trim(), resource_ids: [...thread.resourceIds], ...(parent ? { parent_run_id: parent.run_id } : {}) },
    };
    updateThread(thread.id, (item) => ({ ...item, title: item.turns.length ? item.title : turn.payload.task.slice(0, 28), turns: [...item.turns, turn] }));
    setDraft("");
    setPickerOpen(false);
    void execute(thread.id, turn);
  }

  function inputKey(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      submit();
    }
  }

  async function copyAnswer(id: string, answer: string) {
    try {
      await navigator.clipboard.writeText(answer);
      setCopied(id);
      window.setTimeout(() => setCopied(""), 1800);
    } catch { /* The answer remains selectable when clipboard permission is unavailable. */ }
  }

  if (!hydrated) return <div className="grid min-h-[65vh] place-items-center text-sm text-slate-400">正在打开学习助手…</div>;
  if (!userId) return <EmptyState title="和你的学习助手聊一聊" description="登录后，你可以查询文献、提问学习资料，或结合个人学习记录获得建议。" action={<Link href="/auth" className={primaryButton}>登录后开始对话 <Icon name="arrow" className="ml-2 size-4" /></Link>} />;

  return (
    <div className="space-y-5">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div><p className="text-xs font-semibold uppercase tracking-[0.2em] text-blue-700">Chat</p><h1 className="mt-1.5 text-3xl font-semibold tracking-tight text-slate-950">学习助手</h1><p className="mt-2 text-sm text-slate-500">从论文到你的学习记录，把问题交给 Agent。</p></div>
        <Link href="/learn" className="flex items-center gap-2 text-xs font-medium text-slate-500 transition hover:text-blue-700">管理学习资料 <Icon name="arrow" className="size-4" /></Link>
      </header>

      <div className="grid min-w-0 gap-4 lg:grid-cols-[210px_minmax(0,1fr)]">
        <aside className="hidden min-w-0 flex-col rounded-2xl border border-slate-200/80 bg-white/65 p-3 lg:flex">
          <button type="button" onClick={startNew} disabled={busy} className="flex items-center justify-center gap-2 rounded-xl border border-blue-200 bg-blue-50 px-3 py-3 text-sm font-semibold text-blue-700 transition hover:bg-blue-100 disabled:opacity-40"><Icon name="plus" className="size-4" /> 新对话</button>
          <p className="px-2 pb-2 pt-6 text-[10px] font-semibold uppercase tracking-[0.16em] text-slate-400">最近对话</p>
          <nav aria-label="对话历史" className="max-h-[55vh] space-y-1 overflow-y-auto">{session.threads.map((item) => <button key={item.id} type="button" disabled={busy} onClick={() => { setSession((current) => ({ ...current, selectedId: item.id })); setDraft(""); setPickerOpen(false); }} aria-current={item.id === thread?.id ? "true" : undefined} className={`flex w-full items-center gap-2.5 rounded-xl px-3 py-3 text-left text-xs transition disabled:opacity-50 ${item.id === thread?.id ? "bg-white font-medium text-slate-900 shadow-sm ring-1 ring-slate-200" : "text-slate-500 hover:bg-white"}`}><Icon name="chat" className="size-4 shrink-0" /><span className="truncate">{item.title}</span></button>)}</nav>
          <div className="mt-auto px-2 pb-2 pt-10"><span className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 bg-white px-2 py-1 text-[10px] font-medium text-slate-500"><Icon name="check" className="size-3 text-blue-600" /> 只读学习助手</span><p className="mt-3 text-[11px] leading-5 text-slate-400">查询与建议不会修改你的资料和学习记录。对话缓存在当前标签页。</p></div>
        </aside>

        <section aria-label="Agent 对话" className="flex h-[calc(100dvh-340px)] min-h-[480px] sm:h-[calc(100dvh-215px)] sm:min-h-[570px] min-w-0 flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm shadow-slate-200/40">
          <div className="flex min-h-16 items-center justify-between gap-3 border-b border-slate-100 px-4 sm:px-6">
            <div className="flex min-w-0 items-center gap-3"><div className="grid size-8 shrink-0 place-items-center rounded-lg bg-slate-950 text-white"><Icon name="chat" className="size-4" /></div><div className="min-w-0"><h2 className="truncate text-sm font-semibold text-slate-800">{turns.length ? thread?.title : "开始一次有依据的探索"}</h2><p className="mt-0.5 text-[11px] text-slate-400">{selectedResources.length ? `已选择 ${selectedResources.length} 份学习资料` : "文献检索 · 个人学习记录"}</p></div></div>
            <div className="flex items-center gap-2"><button type="button" onClick={startNew} disabled={busy} className="rounded-lg border border-slate-200 p-2 text-slate-500 disabled:opacity-40 lg:hidden" aria-label="新对话"><Icon name="plus" className="size-4" /></button><span className="hidden rounded-full bg-slate-50 px-3 py-1.5 text-[10px] text-slate-500 sm:block">回答附带来源</span></div>
          </div>

          {session.threads.length > 1 && <div className="border-b border-slate-100 px-4 py-2 lg:hidden"><label className="flex items-center gap-2 text-[10px] text-slate-400">最近对话<select aria-label="切换对话" disabled={busy} value={thread?.id} onChange={(event) => { setSession((current) => ({ ...current, selectedId: event.target.value })); setDraft(""); setPickerOpen(false); }} className="min-w-0 flex-1 rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-600">{session.threads.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}</select></label></div>}

          <div ref={scrollRef} className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 py-7 sm:px-7" aria-live="polite" aria-busy={busy}>
            {turns.length === 0 ? <div className="mx-auto flex min-h-full max-w-xl flex-col justify-center py-5">
              <div className="mb-5 grid size-12 place-items-center rounded-2xl bg-blue-50 text-blue-700 ring-1 ring-blue-100"><Icon name="chat" className="size-6" /></div>
              <p className="hidden text-[10px] font-semibold uppercase tracking-[0.2em] text-blue-600 sm:block">A little curiosity, a deeper understanding.</p>
              <h2 className="mt-3 text-2xl font-semibold tracking-tight text-slate-900 sm:text-[29px]">今天，想弄懂什么？</h2>
              <p className="mt-3 max-w-md text-sm leading-6 text-slate-500">一起读论文、拆解知识点，或从你的学习记录里找到下一步。回答会尽量给出可核对的依据。</p>
              <div className="mt-7 grid gap-2.5 sm:grid-cols-2">{starters.map((starter) => <button key={starter.title} type="button" onClick={() => { setDraft(starter.prompt); inputRef.current?.focus(); }} className="group rounded-xl border border-slate-200 bg-white p-4 text-left transition hover:-translate-y-0.5 hover:border-blue-200 hover:bg-blue-50/40 hover:shadow-sm"><div className="flex items-center justify-between text-slate-500"><Icon name={starter.icon} className="size-[18px]" /><Icon name="arrow" className="size-3.5 text-slate-300 transition group-hover:text-blue-500" /></div><p className="mt-3 text-xs font-semibold text-slate-800">{starter.title}</p><p className="mt-1 text-[11px] leading-5 text-slate-400">{starter.description}</p></button>)}</div>
            </div> : <div className="mx-auto max-w-2xl space-y-8">{turns.map((turn) => <div key={turn.id} className="space-y-5" data-testid="chat-turn">
              <div className="ml-auto max-w-[90%] rounded-2xl rounded-tr-md bg-blue-50 px-4 py-3 text-sm leading-6 text-slate-800 ring-1 ring-blue-100/50"><p className="whitespace-pre-wrap break-words">{turn.payload.task}</p></div>
              <div className="flex min-w-0 items-start gap-3"><div className="mt-1 grid size-7 shrink-0 place-items-center rounded-lg bg-slate-950 text-white"><Icon name="chat" className="size-3.5" /></div><div className="min-w-0 flex-1 pt-0.5">
                <div className="mb-3 flex items-center gap-2"><p className="text-xs font-semibold text-slate-900">LearnFlow</p><span className="text-[10px] text-slate-400">学习助手</span></div>
                {turn.pending ? <div role="status" className="flex items-center gap-2 py-2 text-xs text-slate-500"><span className="flex gap-1" aria-hidden="true">{[0, 1, 2].map((i) => <i key={i} className="size-1.5 animate-pulse rounded-full bg-blue-400" style={{ animationDelay: `${i * 180}ms` }} />)}</span>正在处理你的问题，完成后会显示回答与来源…</div> : turn.error ? <div className="space-y-3"><ErrorBanner message={turn.error} /><button type="button" disabled={busy} onClick={() => void execute(thread!.id, turn)} className="text-xs font-semibold text-blue-700 disabled:opacity-40">恢复这次请求 →</button>{turn.error.includes("登录") && <Link href="/auth" onClick={() => storage.clearAuth({ preserveChat: true })} className="ml-4 text-xs text-blue-700 underline">前往登录</Link>}</div> : turn.result ? <>
                  {turn.result.final ? <>
                    <AnswerContent text={turn.result.final.answer} />
                    {turn.result.final.insufficient_evidence && <p className="mt-4 rounded-lg bg-amber-50 px-3 py-2 text-xs leading-5 text-amber-800">当前证据有限。可以补充学习资料，或提供更具体的论文名称、作者与问题。</p>}
                    {turn.result.final.citations.length > 0 && <div className="mt-5 border-t border-slate-100 pt-4"><p className="mb-2.5 text-[10px] font-semibold tracking-wider text-slate-400">参考来源 · {turn.result.final.citations.length}</p><div className="space-y-2">{turn.result.final.citations.map((ref, i) => {
                      const source = sources.get(ref);
                      return <details key={ref} className="group rounded-xl border border-slate-200/80 bg-slate-50/50"><summary className="flex cursor-pointer list-none items-center gap-2.5 px-3 py-2.5"><span className="grid size-5 shrink-0 place-items-center rounded-md bg-white text-[10px] font-semibold text-blue-700 ring-1 ring-slate-200">{i + 1}</span><span className="min-w-0 flex-1 truncate text-xs text-slate-700">{source ? sourceTitle(source.row, sourceLabel(ref, source.row)) : "前文授权来源"}</span><span className="shrink-0 text-[10px] capitalize text-slate-400">{sourceLabel(ref, source?.row)}</span><Icon name="chevron" className="size-3 shrink-0 text-slate-400 transition group-open:rotate-180" /></summary><div className="border-t border-slate-200/70 px-3 py-3">{source && <pre className="max-h-56 overflow-auto whitespace-pre-wrap break-words font-sans text-xs leading-6 text-slate-500">{sourceText(source.row)}</pre>}<p className="mt-2 break-all font-mono text-[10px] text-slate-400">{ref}</p></div></details>;
                    })}</div></div>}
                    <div className="mt-4 flex flex-wrap items-center gap-3 text-[10px] text-slate-400"><button type="button" onClick={() => void copyAnswer(turn.id, turn.result!.final!.answer)} className="transition hover:text-blue-700">{copied === turn.id ? "已复制" : "复制回答"}</button>{typeof turn.result.telemetry.execution_seconds === "number" && <span>{turn.result.telemetry.execution_seconds.toFixed(1)} 秒</span>}{typeof turn.result.telemetry.tool_calls === "number" && <span>{turn.result.telemetry.tool_calls} 次工具查询</span>}</div>
                  </> : <ErrorBanner message={terminationMessage(turn.result.termination_reason)} />}
                  {turn.result.tool_results.length > 0 && <details className="mt-4 text-[11px] text-slate-400"><summary className="cursor-pointer hover:text-slate-600">查看查询过程</summary><div className="mt-2 space-y-2 rounded-xl bg-slate-50 p-3">{turn.result.tool_results.map((call) => <div key={call.call_id} className="flex flex-wrap items-center justify-between gap-2"><span className="break-all font-mono text-[10px]">{call.tool}</span><span className={call.status === "success" ? "text-emerald-600" : "text-amber-700"}>{call.status === "success" ? (call.results.length ? "已返回结果" : "未找到结果") : "查询未成功"}</span></div>)}</div></details>}
                </> : null}
              </div></div>
            </div>)}</div>}
            <div ref={endRef} />
          </div>

          <div className="border-t border-slate-100 bg-white px-4 pb-3 pt-3 sm:px-6">
            {atTurnLimit ? <div className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-xl bg-blue-50 px-4 py-3 text-xs text-blue-800"><span>本段对话已达上下文上限，开始新对话继续探索。</span><button type="button" onClick={startNew} className="font-semibold underline underline-offset-4">新对话</button></div> : null}
            <div className="relative mb-2">
              <button type="button" aria-expanded={pickerOpen} onClick={() => setPickerOpen(!pickerOpen)} className={`flex max-w-full items-center gap-1.5 rounded-lg px-2 py-1.5 text-[11px] transition ${thread?.resourceIds.length ? "bg-blue-50 text-blue-700" : "text-slate-500 hover:bg-slate-50"}`}><Icon name="book" className="size-3.5 shrink-0" /><span className="truncate">学习资料 {thread?.resourceIds.length ? `· ${thread.resourceIds.length} 份` : "· 未选择"}</span><Icon name="chevron" className="size-3" /></button>
              {pickerOpen && <div className="absolute bottom-10 left-0 z-20 max-h-72 w-[min(360px,calc(100vw-5rem))] overflow-y-auto rounded-xl border border-slate-200 bg-white p-3 shadow-xl shadow-slate-200/70"><div className="mb-3 flex items-center justify-between"><p className="text-xs font-semibold text-slate-800">选择学习资料 · 最多 10 份</p><button type="button" onClick={() => setPickerOpen(false)} className="px-2 text-xs text-slate-400" aria-label="关闭资料选择">✕</button></div>{turns.length > 0 && <p className="mb-3 rounded-lg bg-slate-50 p-2 text-[11px] leading-5 text-slate-500">对话开始后资料范围固定；更换资料请开始新对话。</p>}{resourceError ? <div className="text-xs leading-5 text-slate-500">{resourceError}<button type="button" onClick={() => void loadResources()} className="ml-2 text-blue-700">重新加载</button></div> : resourcesLoading ? <p className="py-3 text-xs text-slate-400">正在加载资料…</p> : !resources.length ? <p className="py-3 text-xs leading-6 text-slate-500">还没有已完成导入的资料。<Link href="/learn" className="text-blue-700 underline">去添加</Link><br />不选择资料也可查询文献和个人记录。</p> : resources.map((resource) => <label key={resource.id} className="flex cursor-pointer items-start gap-2.5 rounded-lg p-2.5 hover:bg-slate-50"><input type="checkbox" className="mt-0.5 accent-blue-600" checked={thread?.resourceIds.includes(resource.id) ?? false} disabled={busy || turns.length > 0 || (!thread?.resourceIds.includes(resource.id) && (thread?.resourceIds.length ?? 0) >= 10)} onChange={(event) => { if (thread) updateThread(thread.id, (item) => ({ ...item, resourceIds: event.target.checked ? [...item.resourceIds, resource.id] : item.resourceIds.filter((id) => id !== resource.id) })); }} /><span className="min-w-0"><span className="block break-words text-xs font-medium text-slate-700">{resource.title}</span><span className="mt-0.5 block text-[10px] uppercase text-slate-400">{resource.source_type}</span></span></label>)}</div>}
            </div>
            <form onSubmit={submit} className="rounded-2xl border border-slate-200 bg-slate-50/60 p-2.5 transition focus-within:border-blue-300 focus-within:bg-white focus-within:ring-4 focus-within:ring-blue-50">
              <label htmlFor="chat-input" className="sr-only">向学习助手提问</label><textarea id="chat-input" ref={inputRef} value={draft} onChange={(event) => setDraft(event.target.value)} onKeyDown={inputKey} maxLength={4000} rows={2} disabled={atTurnLimit || needsRecovery} placeholder={needsRecovery ? "请先恢复上次请求，或开始新对话。" : "提出你的问题，或从上面的灵感开始…"} className="max-h-44 min-h-16 w-full resize-y border-0 bg-transparent px-2 py-1 text-sm leading-6 text-slate-800 outline-none placeholder:text-slate-400 focus-visible:outline-none disabled:opacity-50" />
              <div className="flex items-center justify-between gap-2 px-1"><span className="text-[10px] text-slate-400">{draft.length ? `${draft.length} / 4000` : "Enter 发送 · Shift + Enter 换行"}</span><button type="submit" aria-label="发送消息" disabled={busy || !draft.trim() || atTurnLimit || needsRecovery} className="grid size-8 place-items-center rounded-lg bg-blue-700 text-white transition hover:bg-blue-800 disabled:cursor-not-allowed disabled:bg-slate-200 disabled:text-slate-400"><Icon name="send" className="size-4" /></button></div>
            </form>
            <p className="mt-2 text-center text-[10px] leading-4 text-slate-400">可用资料与工具由账户权限决定。重要结论请结合引用核对。</p>
          </div>
        </section>
      </div>
    </div>
  );
}
