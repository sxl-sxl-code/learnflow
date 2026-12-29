import type { Metadata } from "next";
import type { ReactNode } from "react";

import { Nav } from "@/components/nav";
import { ScrollIndicators } from "@/components/scroll-indicators";
import "katex/dist/katex.min.css";
import "./globals.css";

export const metadata: Metadata = {
  title: "LearnFlow Research · 科研助手",
  description: "发现研究热点，精读文献，构建个人科研知识库",
};

export default function RootLayout({ children }: Readonly<{ children: ReactNode }>) {
  return (
    <html lang="zh-CN">
      <body>
        <ScrollIndicators />
        <Nav />
        <main className="workspace-shell pb-12 pt-6 sm:pt-9">
          <div className="min-w-0">{children}</div>
        </main>
      </body>
    </html>
  );
}
