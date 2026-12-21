"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const primary = [
  ["/", "热点分析", "M3 18 9 11l4 4 8-10m-6 0h6v6"],
  ["/search", "文献检索", "M16 16l5 5 M18 10a8 8 0 1 1-16 0 8 8 0 1 1 16 0"],
  ["/reader", "论文精读", "M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5q-5-2-10 1v14"],
  ["/library", "个人知识库", "M3 4v16M8 4v16M13 6l5-1 4 14-5 1z"],
  ["/ideas", "选题探索", "M9 21h6M9 17c0-4-4-4-4-9a7 7 0 0 1 14 0c0 5-4 5-4 9z"],
  ["/review", "综述生成", "M5 2h10l4 4v16H5zM9 10h6M9 14h6M9 18h4"],
  ["/chat", "科研对话", "M3 4h18v13H9l-6 4zM7 9h10M7 13h6"],
];
const settings = ["/settings", "API 设置", "M14 13a6 6 0 1 0-3-3L3 18v3h4v-3h3v-3z M17 7h.01"];
const other = [
  ["/dashboard", "学习仪表盘"],
  ["/learn", "资料导入"],
  ["/quiz", "自测练习"],
  ["/memory", "学习记忆"],
  ["/concept-map", "知识图谱"],
];

export function Nav() {
  const pathname = usePathname();
  function link([href, label, d]: string[]) {
    const active = pathname === href;
    return (
      <Link
        href={href}
        key={href}
        aria-current={active ? "page" : undefined}
        className={`flex shrink-0 items-center gap-3 rounded-xl px-4 py-3 text-sm font-medium transition ${active ? "bg-blue-50 text-blue-700" : "text-slate-600 hover:bg-slate-50"}`}
      >
        {d && (
          <svg
            aria-hidden="true"
            width="19"
            height="19"
            viewBox="0 0 24 24"
            stroke="currentColor"
            strokeWidth="1.7"
            fill="none"
            strokeLinecap="round"
            strokeLinejoin="round"
          >
            <path d={d} />
          </svg>
        )}
        {label}
      </Link>
    );
  }
  return (
    <aside className="border-b border-slate-200 bg-white md:fixed md:inset-y-0 md:w-64 md:overflow-y-auto md:border-r">
      <div className="flex min-h-full flex-col px-4 py-3 md:p-5">
        <div className="flex items-center justify-between">
          <Link href="/" className="flex items-center gap-3 px-2 py-2 md:mb-7">
            <span className="grid size-10 place-items-center rounded-xl bg-blue-700 font-bold text-white">
              LF
            </span>
            <span className="font-bold tracking-tight text-slate-900">
              LearnFlow
              <span className="block text-[10px] font-semibold tracking-[0.23em] text-blue-700">
                RESEARCH
              </span>
            </span>
          </Link>
          <div className="flex gap-4 text-sm text-blue-700 md:hidden">
            <Link href="/settings">API 设置</Link>
            <Link href="/auth">账户</Link>
          </div>
        </div>
        <nav className="flex gap-1 overflow-x-auto md:flex-col">
          {primary.map(link)}
          <div className="flex md:hidden">{other.map(link)}</div>
        </nav>
        <div className="mt-6 hidden border-t border-slate-100 pt-4 md:block">
          <details open={other.some(([href]) => href === pathname)}>
            <summary className="cursor-pointer px-4 py-2 text-sm text-slate-500">学习工具</summary>
            {other.map(link)}
          </details>
        </div>
        <div className="mt-auto hidden pt-6 md:block">
          {link(settings)}
          {link(["/auth", "我的账户", "M3 21a9 9 0 0 1 18 0M17 7a5 5 0 1 1-10 0 5 5 0 1 1 10 0"])}
        </div>
      </div>
    </aside>
  );
}
