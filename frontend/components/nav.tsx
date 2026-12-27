"use client";

import { useEffect, useRef } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";

const primary = [
  ["/", "科研发现", "M3 18 9 11l4 4 8-10m-6 0h6v6"],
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
  const menu = useRef<HTMLDetailsElement>(null);
  const rail = useRef<HTMLElement>(null);
  useEffect(() => {
    const node = menu.current;
    if (!node) return;
    node.open = false;
    const bar = rail.current;
    const active = bar?.querySelector<HTMLElement>('[aria-current="page"]');
    if (bar && active) {
      bar.scrollLeft += active.getBoundingClientRect().left - bar.getBoundingClientRect().left
        - (bar.clientWidth - active.clientWidth) / 2;
    }
    function outside(event: PointerEvent) {
      if (node && !node.contains(event.target as Node)) node.open = false;
    }
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, [pathname]);

  function link([href, label, path]: string[], iconOnly = false) {
    return (
      <Link key={href} href={href} aria-current={pathname === href ? "page" : undefined}
        className={iconOnly ? "tool-link" : "nav-link"} title={label} aria-label={label}>
        {path && <svg aria-hidden="true" width="17" height="17" viewBox="0 0 24 24"
          stroke="currentColor" strokeWidth="1.7" fill="none" strokeLinecap="round" strokeLinejoin="round">
          <path d={path} />
        </svg>}
        {!iconOnly && label}
      </Link>
    );
  }
  return (
    <header className="workspace-shell masthead">
      <Link href="/" className="wordmark" aria-label="LearnFlow Research">
        <svg width="43" height="36" viewBox="0 0 46 36" aria-hidden="true">
          <defs>
            <linearGradient id="flow" x2="1" y2="1">
              <stop stopColor="#5DF69A" /><stop offset=".55" stopColor="#26D6CE" /><stop offset="1" stopColor="#058E94" />
            </linearGradient>
          </defs>
          <path fill="url(#flow)" d="M16 3h15a12 12 0 0 1 0 24H19L8 16Z"/>
          <path fill="#137D80" d="M16 3h8l9 24H19L8 16Z"/>
          <path fill="#63E6E6" d="M16 3a15 15 0 0 0 0 30h14Z"/>
        </svg>
        <span>LearnFlow<small>Research</small></span>
      </Link>
      <nav ref={rail} aria-label="科研工作台" className="nav-rail">
        {primary.map(item => link(item))}
      </nav>
      <div className="tools">
        <details ref={menu} onKeyDown={e => {
          if (e.key === "Escape") {
            e.currentTarget.open = false;
            e.currentTarget.querySelector("summary")?.focus();
          }
        }}>
          <summary className="tool-link" aria-label="学习工具" title="学习工具"
            data-active={other.some(([href]) => href === pathname)}>
            <svg width="17" height="17" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
              {[1, 12].map(x => [1, 12].map(y => <rect x={x} y={y} width="7" height="7" rx="2" key={x+"-"+y}/>))}
            </svg>
          </summary>
          <div className="tool-menu" onClick={() => { if (menu.current) menu.current.open = false; }}>
            <p className="px-3 py-2 text-xs text-slate-500">学习工具</p>
            {other.map(item => link(item))}
          </div>
        </details>
        {link(settings, true)}
        {link(["/auth", "我的账户", "M3 21a9 9 0 0 1 18 0M17 7a5 5 0 1 1-10 0 5 5 0 1 1 10 0"], true)}
      </div>
    </header>
  );
}
