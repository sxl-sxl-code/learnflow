"use client";
import { useEffect, useState } from "react";
import { research, errorText, type Venue } from "@/lib/research";

export function VenuePicker({
  kind,
  text,
  setText,
  selected,
  setSelected,
}: {
  kind: string;
  text: string;
  setText: (s: string) => void;
  selected: Venue[];
  setSelected: (v: Venue[]) => void;
}) {
  return (
    <div className="space-y-2">
      {selected.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {selected.map((v) => (
            <button
              type="button"
              key={v.id}
              className="pill max-w-full gap-2 text-left"
              onClick={() => setSelected(selected.filter((o) => o.id !== v.id))}
              aria-label={"移除 " + v.name}
            >
              {v.name} <span aria-hidden="true">×</span>
            </button>
          ))}
        </div>
      )}
      {selected.length < 5 && (
        <div className="flex gap-2">
          <input
            type="search"
            autoComplete="off"
            value={text}
            aria-label="期刊或会议名称"
            maxLength={150}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") setText("");
            }}
            placeholder="输入期刊或会议名称，选择匹配项（最多 5 个）"
            className="field w-full"
          />
          {text && (
            <button type="button" className="research-link shrink-0" onClick={() => setText("")}>
              取消
            </button>
          )}
        </div>
      )}
      {text.trim() && (
        <Suggestions
          key={kind + ":" + text.trim()}
          kind={kind}
          term={text.trim()}
          selected={selected}
          choose={(v) => {
            setSelected([...selected, v]);
            setText("");
          }}
        />
      )}
    </div>
  );
}

function Suggestions({
  kind,
  term,
  selected,
  choose,
}: {
  kind: string;
  term: string;
  selected: Venue[];
  choose: (v: Venue) => void;
}) {
  const [items, setItems] = useState<Venue[]>();
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      try {
        setItems(await research.venues(term, kind, controller.signal));
      } catch (e) {
        if (!controller.signal.aborted) setError(errorText(e));
      }
    }, 450);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [term, kind]);
  return (
    <div
      className="max-h-60 overflow-y-auto rounded-xl border border-slate-200 bg-white p-2 text-sm text-slate-600"
      aria-live="polite"
    >
      {error ||
        (!items
          ? "正在查找刊会…"
          : items.length === 0
            ? "未找到匹配项，请试试英文全称或切换到全部类型。"
            : items.map((v) => (
                <button
                  type="button"
                  key={v.id}
                  className="flex w-full items-start gap-2 rounded-lg p-2 text-left hover:bg-slate-50"
                  disabled={selected.some((s) => s.id === v.id)}
                  onClick={() => choose(v)}
                >
                  <span className="pill shrink-0">{v.type === "journal" ? "期刊" : "会议"}</span>
                  <span className="min-w-0 break-words">
                    {v.name}{" "}
                    <span className="text-xs text-slate-500">{v.issn ? "ISSN " + v.issn : v.id}</span>
                  </span>
                </button>
              )))}
    </div>
  );
}
