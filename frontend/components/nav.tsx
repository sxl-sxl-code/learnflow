"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const links = [
  { href: "/", label: "Dashboard", short: "D" },
  { href: "/chat", label: "Chat", short: "C" },
  { href: "/learn", label: "Learn", short: "L" },
  { href: "/quiz", label: "Quiz", short: "Q" },
  { href: "/memory", label: "Memory", short: "M" },
  { href: "/concept-map", label: "Concept Map", short: "G" },
  { href: "/auth", label: "Account", short: "A" },
];

export function Nav() {
  const pathname = usePathname();

  return (
    <aside className="border-b border-slate-200 bg-white md:fixed md:inset-y-0 md:w-64 md:border-b-0 md:border-r">
      <div className="flex h-full flex-col">
        <div className="flex items-center gap-3 px-5 py-5 md:px-7 md:py-8">
          <div className="grid size-10 place-items-center rounded-xl bg-blue-700 font-bold text-white">LF</div>
          <div>
            <p className="font-semibold tracking-tight">LearnFlow</p>
            <p className="text-xs text-slate-500">Core learning loop</p>
          </div>
        </div>
        <nav className="flex gap-2 overflow-x-auto px-4 pb-4 md:flex-col md:px-5">
          {links.map((link) => {
            const active = pathname === link.href;
            return (
              <Link
                key={link.href}
                href={link.href}
                className={`flex shrink-0 items-center gap-3 rounded-xl px-3 py-2.5 text-sm font-medium transition ${
                  active
                    ? "bg-blue-50 text-blue-700"
                    : "text-slate-600 hover:bg-slate-50 hover:text-slate-950"
                }`}
              >
                <span className={`grid size-7 place-items-center rounded-lg text-xs ${active ? "bg-blue-700 text-white" : "bg-slate-100"}`}>
                  {link.short}
                </span>
                {link.label}
              </Link>
            );
          })}
        </nav>
        <div className="mt-auto hidden p-6 md:block">
          <div className="rounded-2xl bg-slate-950 p-4 text-white">
            <p className="text-sm font-medium">Phase 3.5 Alpha</p>
            <p className="mt-1 text-xs leading-5 text-slate-400">Authenticated · Tenant isolated · Production ready</p>
          </div>
        </div>
      </div>
    </aside>
  );
}
