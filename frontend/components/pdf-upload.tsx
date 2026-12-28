"use client";
import { useFolders } from "@/components/folders";
import { useState } from "react";
import { useRouter } from "next/navigation";
import { api } from "@/lib/api";
import { errorText, type Entry } from "@/lib/research";
import { primaryButton, secondaryButton, ErrorBanner } from "./ui";

export function Upload({ onReady, defaultFolder, paperId }: { paperId?: string; defaultFolder?: string; onReady?: (item: Entry) => void | Promise<void> }) {
  const [progress, setProgress] = useState("");
  const [error, setError] = useState("");
  const { choose } = useFolders();
  const router = useRouter();
  async function upload(file: File) {
    setError("");
    const folder = paperId ? "" : await choose("上传到", defaultFolder);
    if (folder === undefined) return;
    setProgress("正在上传…");
    try {
      let row = await api.uploadPdf(file, {
        paperId, folder,
        display_name: "Researcher",
        title: file.name.replace(/\.pdf$/i, "").slice(0, 300),
      });
      setProgress("解析并索引中…");
      for (let i = 0; i < 75 && row.ingestion_status === "processing"; i++) {
        await new Promise((resolve) => setTimeout(resolve, 2000));
        row = await api.resource(row.id);
      }
      if (row.ingestion_status !== "completed")
        throw new Error(row.last_ingestion_error || "仍在处理，请稍后到知识库查看。");
      if (onReady) await onReady(row);
      else router.push("/reader?id=" + row.id);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setProgress("");
    }
  }
  return (
    <div className="space-y-2">
      <label
        className={
          (onReady ? secondaryButton : primaryButton) + " relative cursor-pointer focus-within:ring-2"
        }
      >
        {progress || (paperId ? "上传并关联 PDF" : "＋ 上传 PDF")}
        <input
          type="file"
          className="absolute inset-0 w-full cursor-pointer opacity-0"
          accept=".pdf,application/pdf"
          disabled={!!progress}
          onChange={(e) => {
            const file = e.currentTarget.files?.[0];
            e.currentTarget.value = "";
            if (file) void upload(file);
          }}
        />
      </label>
      {error && <ErrorBanner message={error} />}
    </div>
  );
}
