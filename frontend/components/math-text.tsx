import katex from "katex";

export function MathText({ text }: { text: string }) {
  return text.split(/(\$\$[\s\S]+?\$\$|\$(?!\s)[^$\n]+?\$|\\\([\s\S]+?\\\)|\\\[[\s\S]+?\\\])/g).map((part, i) => {
    if (!(i % 2)) return part;
    const displayMode = part.startsWith("$$") || part.startsWith("\\[");
    const width = part.startsWith("$") && !displayMode ? 1 : 2;
    const formula = part.slice(width, -width);
    try {
      // Only KaTeX output is inserted. Untrusted HTML and URL commands stay disabled.
      const html = katex.renderToString(formula, { displayMode, trust: false, maxExpand: 500, maxSize: 10 });
      return <span key={i} className={displayMode ? "block overflow-x-auto" : undefined} dangerouslySetInnerHTML={{__html: html}} />;
    } catch {
      return formula.replace(/\\([a-zA-Z]+)/g, "$1").replace(/[{}]/g, "");
    }
  });
}
