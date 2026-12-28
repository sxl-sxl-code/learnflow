import { plainScripts } from "./scripts";

export async function downloadReport(title: string, body: string, word: boolean) {
  let blob: Blob;
  if (word) {
    const { Document, HeadingLevel, Paragraph, Packer, TextRun } = await import("docx");
    const paragraphs = plainScripts(body).split("\n").map(line => new Paragraph({
      heading: /^#+ /.test(line) ? HeadingLevel.HEADING_2 : undefined,
      children: line.replace(/^#+ /, "").split("**").map((text, i) => new TextRun({text, bold: i % 2 === 1})),
    }));
    blob = await Packer.toBlob(new Document({ sections: [{ children: [
      new Paragraph({ text: title, heading: HeadingLevel.TITLE }), ...paragraphs,
    ] }] }));
  } else {
    blob = new Blob(["# " + title + "\n\n" + body], { type: "text/markdown;charset=utf-8" });
  }
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = title + (word ? ".docx" : ".md");
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 30000);
}
