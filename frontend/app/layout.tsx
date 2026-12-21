import type { Metadata } from "next";
import type { ReactNode } from "react";

import { Nav } from "@/components/nav";
import "./globals.css";

export const metadata: Metadata = {
  title: "LearnFlow Research · 科研助手",
  description: "发现研究热点，精读文献，构建个人科研知识库",
};

export default function RootLayout({ children }: Readonly<{ children: ReactNode }>) {
  return (
    <html lang="zh-CN">
      <body>
        <Nav />
        <main className="min-h-screen px-4 py-8 sm:px-8 md:ml-64 md:px-10 md:py-10">
          <div className="mx-auto max-w-6xl">{children}</div>
        </main>
      </body>
    </html>
  );
}
