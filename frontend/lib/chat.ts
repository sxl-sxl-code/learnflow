import { ApiError } from "@/lib/api";
import type { AgentRequest, AgentRun } from "@/lib/types";

export type ChatTurn = {
  id: string;
  requestId: string;
  payload: AgentRequest;
  result?: AgentRun;
  pending?: boolean;
  error?: string;
};

export type ChatThread = {
  id: string;
  title: string;
  resourceIds: string[];
  turns: ChatTurn[];
};

export type ChatSession = { threads: ChatThread[]; selectedId: string };

export function newThread(resourceIds: string[] = []): ChatThread {
  return { id: crypto.randomUUID(), title: "新对话", resourceIds, turns: [] };
}

export function readChat(userId: string): ChatSession {
  try {
    const raw = JSON.parse(sessionStorage.getItem(`learnflow.chat.${userId}`) ?? "null") as ChatSession | null;
    if (raw && Array.isArray(raw.threads) && raw.threads.length && raw.threads.every((t) => typeof t.id === "string" && Array.isArray(t.turns) && Array.isArray(t.resourceIds))) {
      return { ...raw, threads: raw.threads.map((t) => ({ ...t, turns: t.turns.map((turn) => turn.pending
        ? { ...turn, pending: false, error: "上次连接已中断。可恢复请求以获取结果。" } : turn) })) };
    }
  } catch { /* An unavailable or stale browser cache does not prevent a new chat. */ }
  const thread = newThread();
  return { threads: [thread], selectedId: thread.id };
}

export function saveChat(userId: string, session: ChatSession) {
  try { sessionStorage.setItem(`learnflow.chat.${userId}`, JSON.stringify(session)); }
  catch { /* Continue in memory if the browser's storage quota is exhausted. */ }
}

export function friendlyError(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 401) return "登录已过期，请重新登录后恢复请求。";
    if (error.status === 403) return "当前账户没有访问这些资料的权限。";
    if (error.status === 404) return "资料或对话已不可用，请开始新对话。";
    if (error.status === 409) return "请求可能仍在执行，或对话状态已变化。请稍后恢复；若仍失败，请开始新对话。";
    if (error.status === 503) return "Agent 服务暂不可用，请确认后端已启用 Agent 后重试。";
    if (error.status === 422) return "问题或资料参数不符合要求，请开始新对话后重试。";
    return "服务处理请求失败，请稍后恢复请求。";
  }
  return "连接中断，暂未收到回答。可以恢复同一次请求，避免重复发起任务。";
}

export function terminationMessage(reason: string | null) {
  const labels: Record<string, string> = {
    timeout: "本次查询超时，可以缩小问题范围后重新提问。",
    budget_exceeded: "这次提问的检索或模型用量已达上限。可以继续提问，建议少选几篇论文或聚焦一个问题。",
    grounding_failure: "回答未通过来源校验，请补充资料或缩小问题范围。",
    context_budget_exceeded: "对话内容较长，请开始新对话继续。",
    provider_not_configured: "回答服务尚未配置，请联系管理员。",
    payment_required: "模型服务额度不足，请处理账户额度后重新提问。",
    authorization_failure: "当前账户无法访问所需资料，请检查资料范围。",
  };
  return labels[reason ?? ""] ?? "本次任务未能生成完整回答，请调整问题后重试。";
}

export function citationRows(turns: ChatTurn[]) {
  const rows = new Map<string, { tool: string; row: Record<string, unknown> }>();
  for (const turn of turns) {
    for (const tool of turn.result?.tool_results ?? []) {
      if (tool.status !== "success") continue;
      for (const row of tool.results) if (row.evidence_id) rows.set(row.evidence_id, { tool: tool.tool, row });
    }
  }
  return rows;
}

export function sourceLabel(ref: string, row?: Record<string, unknown>) {
  if (ref.startsWith("mcp:")) return String(row?.source_type ?? ref.split(":")[1]);
  return ({ unit: "学习资料", concept: "知识点", mastery: "掌握度", memory: "学习记忆", review: "复习任务" } as Record<string, string>)[ref.split(":")[0]] ?? "来源";
}

export function sourceText(row: Record<string, unknown>) {
  if (typeof row.content === "string") return row.content;
  if (typeof row.snippet === "string") return row.snippet;
  if (typeof row.text === "string") return row.text;
  if (typeof row.summary === "string") return row.summary;
  return JSON.stringify(row, null, 2);
}

export function sourceTitle(row: Record<string, unknown>, fallback: string) {
  for (const field of ["title", "resource_title", "concept_name"]) if (typeof row[field] === "string") return row[field];
  if (typeof row.content === "string") {
    try {
      const data = JSON.parse(row.content);
      if (typeof (data?.data?.title ?? data?.title) === "string") return data?.data?.title ?? data.title;
    } catch { /* Some MCP servers return Markdown rather than JSON. */ }
    const heading = row.content.split("\n").find((line) => /^#{1,3}\s/.test(line));
    if (heading) return heading.replace(/^#+\s*/, "");
  }
  return fallback;
}
