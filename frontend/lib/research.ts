import { API_BASE, request } from "./api";
import { storage } from "./storage";
import type { Resource } from "./types";

export const sourceLabels = {
  auto: "自动选择", openalex: "OpenAlex", crossref: "Crossref", arxiv: "arXiv",
  serper: "Google Scholar（Serper）", wos: "Web of Science Starter", wanfang: "万方数据",
  paperhub: "PaperHub / OpenReview", nssd: "国家哲学社会科学学术期刊数据库", yiigle: "中华医学期刊库",
  pubmed: "PubMed", semantic: "Semantic Scholar", datacite: "DataCite",
};
export type LiteratureSource = keyof typeof sourceLabels;
export type Venue = { id: string; name: string; type: string; issn?: string | null };
export type SearchResult = {
  translation?: string | null;
  partial?: boolean;
  translation_failed?: boolean;
  query_totals?: [number, number];
  provider?: LiteratureSource;
  total: number;
  items: Paper[];
  ranking?: { batch_size: number; matched: number; candidates: number };
};
export type Paper = {
  matched_query?: string;
  provider?: LiteratureSource;
  venue_metrics?: { h_index?: number; "2yr_mean_citedness"?: number } | null;
  id: string;
  title: string;
  doi: string | null;
  date: string | null;
  authors: string[];
  source: string | null;
  source_type?: string | null;
  source_id?: string | null;
  source_raw?: string | null;
  work_type?: string | null;
  topic: string | null;
  citations: number | null;
  abstract: string;
  pdf: string | null;
  landing?: string | null;
};
export type Notes = {
  notes: string;
  tags: string[];
  status: "unread" | "reading" | "done";
  attached_pdf?: string | null;
};
export type PdfQuote = { page: number; text: string };
export type PdfAction = PdfQuote & { action: "ask" | "translate" | "explain"; key: number };
export type Highlight = PdfQuote & {
  id: string;
  color: "yellow" | "green" | "blue" | "pink";
  rects: [number, number, number, number][];
};
export type Entry = Resource & { metadata: { pending_pdf?: string; folder?: string; paper?: Paper; reading?: Notes; pdf_highlights?: Highlight[] } };
export type Trend = {
  id: string;
  name: string;
  current: number;
  previous: number | null;
  growth: number | null;
};
export type Radar = {
  provider?: "crossref";
  start: string;
  end: string;
  previous_start: string;
  previous_end: string;
  current: number;
  previous: number;
  topics: Trend[];
};
export type Passage = {
  section_id?: string;
  headings?: { title: string; level: number; page: number; position: [number, number] }[];
  anchors?: string[];
  id: string;
  resource_id: string;
  title: string;
  scope: string;
  page: number | null;
  page_end: number | null;
  section: string | null;
  text: string;
};
export type ResearchSkill = { id: string; name: string; source: string; revision: string; files: string[]; steps: string[] };
export type Analysis = {
  notice: string;
  evidence: Passage[];
  paragraphs: { text: string; sources: number[] }[];
};

export const statusNames = { unread: "待阅读", reading: "阅读中", done: "已读完" };
export function libraryEntries(rows: Entry[]) {
  const attached = new Set<string>();
  for (const row of rows) {
    if (row.source_type !== "paper") continue;
    const id = row.metadata.reading?.attached_pdf;
    if (id) attached.add(id);
    if (row.metadata.pending_pdf) attached.add(row.metadata.pending_pdf);
  }
  return rows.filter(row => row.source_type !== "pdf" || row.ingestion_status === "failed" || !attached.has(row.id));
}

export function scope(item: Entry) {
  return item.source_type === "pdf" ? "PDF" : item.metadata.paper?.abstract ? "摘要" : "仅题录";
}
export function locationLabel(p: Passage) {
  if (p.page && p.page_end && p.page_end !== p.page) return `第 ${p.page}–${p.page_end} 页`;
  return p.page ? `第 ${p.page}${p.page_end && p.page_end !== p.page ? "–" + p.page_end : ""} 页` : p.scope;
}
export function errorText(e: unknown) {
  return e instanceof Error ? e.message : "加载失败，请重试。";
}
const post = (body: unknown) => ({ method: "POST", body: JSON.stringify(body) });
export const research = {
  preference: (action: string, value = "") => request("/research/preferences", post({ action, value })),
  venues: (q: string, kind: string, signal: AbortSignal) =>
    request<Venue[]>(
      "/research/venues?" + new URLSearchParams({ q, ...(kind ? { venue_type: kind } : {}) }),
      { signal },
    ),
  trends: (q: string, days: string, signal?: AbortSignal) => request<Radar>("/research/trends?" + new URLSearchParams({ q, days }), { signal }),
  defaults: () => request<{provider: LiteratureSource | null}>("/research/search-settings", {cache:"no-store"}),
  setDefault: (provider: LiteratureSource) => request("/research/search-settings", post({provider: provider === "auto" ? null : provider})),
  search: (params: Record<string, string>) =>
    request<SearchResult>("/research/search?" + new URLSearchParams(params)),
  abstractZh: (id: string) =>
    request<{ introduction: string }>("/research/abstract-zh", post({ work_id: id })),
  folders: () => request<string[]>("/research/folders"),
  createFolder: (folder: string) => request<string[]>("/research/folders", post({ folder })),
  move: (id: string, folder: string) => request<Entry>(`/research/library/${id}/move`, post({ folder })),
  remove: (id: string) => request<{id: string}>(`/research/library/${id}`, { method: "DELETE" }),
  save: (id: string, folder: string) => request<Entry>("/research/library", post({ work_id: id, folder })),
  library: () => request<Entry[]>("/research/library"),
  notes: (id: string, notes: Notes) => request<Entry>(`/research/library/${id}/notes`, post(notes)),
  units: (id: string) => request<Passage[]>(`/research/library/${id}/units`),
  highlight: (id: string, mark: Omit<Highlight, "id">) =>
    request<Entry>(`/research/library/${id}/highlights`, post(mark)),
  removeHighlight: (id: string, mark: string) =>
    request<Entry>(`/research/library/${id}/highlights/${mark}/remove`, post({})),
  skills: () => request<ResearchSkill[]>("/research/skills"),
  installSkill: (url: string) => request<ResearchSkill>("/research/skills", post({ url })),
  uninstallSkill: (id: string) => request<{id: string}>(`/research/skills/${id}`, { method: "DELETE" }),
  analyze: (ids: string[], task: string, question: string, focus?: string, selection?: PdfQuote, instructions?: string, skill_id?: string) =>
    request<Analysis>("/research/analyze", post({ ids, task, question, focus, selection, instructions, skill_id })),
  async pdf(id: string) {
    const response = await fetch(`${API_BASE}/research/library/${id}/pdf`, {
      headers: { Authorization: "Bearer " + storage.getAccessToken() },
      cache: "no-store",
    });
    if (!response.ok) throw new Error("原始 PDF 暂时不可用，可切换至文本。");
    return response.blob();
  },
};
