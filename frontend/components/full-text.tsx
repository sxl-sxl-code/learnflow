import type { Paper } from "@/lib/research";
import { primaryButton } from "./ui";

export function FullText({ paper, prominent = false }: { paper: Paper; prominent?: boolean }) {
  const pdf = paper.pdf?.startsWith("https://") ? paper.pdf : null;
  const landing = paper.landing?.startsWith("https://") ? paper.landing : null;
  const doi = paper.doi?.startsWith("https://doi.org/") ? paper.doi : null;
  const href = pdf || landing || doi || "https://openalex.org/" + paper.id;
  const label = pdf ? "打开原文 PDF" : landing || doi ? "前往论文页查找 PDF" : "去 OpenAlex 查找全文";
  const button = (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      className={
        prominent
          ? primaryButton + " w-full shrink-0 gap-2 sm:w-auto"
          : "inline-flex items-center gap-2 rounded-xl border border-blue-200 bg-blue-50 px-4 py-2.5 text-sm font-semibold text-blue-800 hover:bg-blue-100"
      }
    >
      <svg
        aria-hidden="true"
        width="18"
        height="18"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
      >
        <path d={pdf ? "M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5" : "M14 4h6v6M20 4 10 14M10 5H4v15h15v-6"} />
      </svg>
      {label}
    </a>
  );
  if (!prominent) return button;
  return (
    <section
      aria-label="获取论文全文"
      className="flex flex-col gap-4 rounded-2xl border border-blue-200 bg-blue-50 p-5 sm:flex-row sm:items-center"
    >
      {button}
      <div>
        <h2 className="text-sm font-semibold text-blue-950">
          {paper.abstract ? "当前仅有摘要" : "当前仅有题录"}，上传 PDF 后可精读全文
        </h2>
        <p className="mt-1 text-sm leading-6 text-slate-600">
          {pdf
            ? "在新页面中用下载按钮保存 PDF，再回到这里上传或关联文件。"
            : landing || doi
              ? "暂无开放 PDF 直链。请在论文页查找“PDF”或“Download PDF”，部分论文需要学校账号访问。"
              : "暂无 PDF 直链或 DOI。可在 OpenAlex 查看收录来源，或用论文标题在学校图书馆检索。"}
        </p>
      </div>
    </section>
  );
}
