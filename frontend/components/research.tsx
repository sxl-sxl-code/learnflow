"use client";

import { FolderProvider } from "./folders";
import Link from "next/link";
import { useEffect, useState, type ReactNode } from "react";
import { EmptyState, ErrorBanner, primaryButton } from "@/components/ui";
import { storage } from "@/lib/storage";
import { research, errorText, type Entry } from "@/lib/research";

export function Workspace({
  children,
  guest,
  progressive = false,
}: {
  progressive?: boolean;
  guest?: ReactNode;
  children: (entries: Entry[], update: (item: Entry) => void, remove: (id: string) => void, loading: boolean) => ReactNode;
}) {
  const [rows, setRows] = useState<Entry[]>();
  const [error, setError] = useState("");
  const [auth, setAuth] = useState(true);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let active = true;
    const reset = (event: StorageEvent) => {
      if (event.key === "learnflow.auth") window.location.reload();
    };
    window.addEventListener("storage", reset);
    async function load() {
      if (!storage.getUserId()) {
        setAuth(false);
        return;
      }
      if (progressive) setRows([]);
      try {
        const list = await research.library();
        if (active) setRows(old => {
          if (!old?.length) return list;
          const updated = new Set(old.map(row => row.id));
          return [...old, ...list.filter(row => !updated.has(row.id))];
        });
      } catch (e) {
        if (active) setError(errorText(e));
      } finally {
        if (active) setLoading(false);
      }
    }
    void load();
    return () => {
      active = false;
      window.removeEventListener("storage", reset);
    };
  }, [progressive]);
  if (!auth)
    return guest ?? (
      <EmptyState
        title="请先登录"
        action={
          <Link href="/auth" className={primaryButton}>
            登录或注册
          </Link>
        }
      />
    );
  if (error && !progressive)
    return (
      <div className="space-y-4">
        <ErrorBanner message={error} />
        <Link href="/auth" className="research-link">
          查看账户
        </Link>
      </div>
    );
  if (!rows)
    return (
      <p role="status" className="py-20 text-center text-sm text-slate-500">
        正在读取个人文献…
      </p>
    );
  return <FolderProvider>{error && <ErrorBanner message={error} />}{children(rows,
    item => setRows(old => [item, ...(old ?? []).filter(r => r.id !== item.id)]),
    id => setRows(old => old?.filter(r => r.id !== id).map(r => {
      const reading = r.metadata.reading;
      return reading?.attached_pdf === id ? {...r, metadata: {...r.metadata, reading: {...reading, attached_pdf: null}}} : r;
    })),
    loading || !!error,
  )}</FolderProvider>;
}

export const examples = [
  ["城市热岛", "urban heat island"],
  ["联邦学习", "federated learning"],
  ["社会资本", "social capital"],
  ["睡眠质量", "sleep quality"],
  ["钙钛矿电池", "perovskite solar cells"],
];

export function Examples({ choose }: { choose: (q: string) => void }) {
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
      试试这些方向{" "}
      {examples.map(([name, q]) => (
        <button key={name} className="pill hover:bg-blue-100" onClick={() => choose(q)}>
          {name}
        </button>
      ))}
    </div>
  );
}

export function Period({
  days,
  setDays,
  all = false,
  byYear = false,
}: {
  days: string;
  setDays: (value: string) => void;
  all?: boolean;
  byYear?: boolean;
}) {
  return (
    <select
      className="field"
      aria-label="发表时间"
      value={byYear ? "year" : days}
      onChange={(e) => setDays(e.target.value)}
    >
      {byYear && (
        <option value="year" disabled>
          指定年份
        </option>
      )}
      {all && <option value="">全部时间</option>}
      {["30", "90", "365"].map((d) => (
        <option key={d} value={d}>
          近 {d} 天
        </option>
      ))}
    </select>
  );
}
