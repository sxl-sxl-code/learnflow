import type { Paper } from "@/lib/research";

export function ScholarLink({ title }: { title: string }) {
  const params = new URLSearchParams({ hl: "zh-CN", q: '"' + title.replace(/"/g, "").trim() + '"' });
  return (
    <a
      href={"https://scholar.google.com/scholar?" + params}
      target="_blank"
      rel="noopener noreferrer"
      className="research-link"
      title="在 Google Scholar 按论文标题检索"
    >
      谷歌学术 ↗
    </a>
  );
}

export function Publication({ paper }: { paper: Paper }) {
  const kind = paper.provider === "arxiv" ? "预印本" :
    paper.source_type === "journal"
      ? "期刊"
      : paper.source_type === "conference"
        ? "会议"
        : paper.work_type === "conference-paper"
          ? "会议论文来源"
          : "来源";
  const name = paper.source || paper.source_raw;
  return (
    <span className="min-w-0 break-words text-sm text-slate-700" title={paper.source_raw || undefined}>
      <span className="mr-2 rounded bg-slate-100 px-2 py-1 text-xs text-slate-600">{kind}</span>
      {name || "未标注刊会名称"}
    </span>
  );
}
