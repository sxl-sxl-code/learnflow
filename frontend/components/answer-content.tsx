import { MathText } from "@/components/math-text";
import type { ReactNode } from "react";

// Render a small, safe Markdown subset. All text remains React-escaped; HTML is never injected.
function inline(text: string): ReactNode[] {
  return text.split(/(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\(https?:\/\/[^\s)]+\))/g).map((part, i) => {
    if (part.startsWith("**") && part.endsWith("**")) return <strong key={i} className="font-semibold text-slate-900"><MathText text={part.slice(2, -2)} /></strong>;
    if (part.startsWith("`") && part.endsWith("`")) return <code key={i} className="rounded bg-slate-100 px-1.5 py-0.5 text-[0.88em] text-blue-800">{part.slice(1, -1)}</code>;
    const link = part.match(/^\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)$/);
    if (link) return <a key={i} href={link[2]} target="_blank" rel="noopener noreferrer" className="break-all text-blue-700 underline decoration-blue-200 underline-offset-4"><MathText text={link[1]} /></a>;
    return <MathText key={i} text={part} />;
  });
}

export function AnswerContent({ text }: { text: string }) {
  const blocks = text.split(/(```[\s\S]*?```)/g);
  return <div className="space-y-4 break-words text-[14px] leading-7 text-slate-700">{blocks.map((block, index) => {
    if (block.startsWith("```")) {
      const content = block.slice(3, -3);
      const newline = content.indexOf("\n");
      return <div key={index} className="min-w-0 overflow-hidden rounded-xl bg-slate-950 text-slate-100">
        {newline >= 0 && <div className="border-b border-white/10 px-4 py-2 font-mono text-[11px] text-slate-400">{content.slice(0, newline) || "code"}</div>}
        <pre className="max-w-full overflow-x-auto p-4 font-mono text-xs leading-6"><code>{newline >= 0 ? content.slice(newline + 1) : content}</code></pre>
      </div>;
    }
    return <div key={index} className="space-y-3">{block.split(/\n\s*\n/).filter(Boolean).map((paragraph, i) => {
      const lines = paragraph.trim().split("\n");
      if (lines.length === 1 && /^#{1,4}\s/.test(lines[0])) return <h3 key={i} className="pt-1 text-base font-semibold text-slate-900">{inline(lines[0].replace(/^#+\s/, ""))}</h3>;
      if (lines.every((line) => /^\s*[-*]\s+/.test(line))) return <ul key={i} className="list-disc space-y-1 pl-5 marker:text-blue-400">{lines.map((line, n) => <li key={n}>{inline(line.replace(/^\s*[-*]\s+/, ""))}</li>)}</ul>;
      if (lines.every((line) => /^\s*\d+[.)]\s+/.test(line))) return <ol key={i} className="list-decimal space-y-1 pl-5 marker:font-medium marker:text-blue-600">{lines.map((line, n) => <li key={n}>{inline(line.replace(/^\s*\d+[.)]\s+/, ""))}</li>)}</ol>;
      return <p key={i} className="whitespace-pre-wrap">{inline(paragraph.trim())}</p>;
    })}</div>;
  })}</div>;
}
