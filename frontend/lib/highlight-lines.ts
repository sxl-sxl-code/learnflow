import type { Highlight } from "./research";

type Rect = Highlight["rects"][number];

// PDF.js selections include both the transformed span and its text range.
// Group by vertical midpoint, then join word gaps without crossing column gutters.
export function highlightLines(rects: Rect[]): Rect[] {
  const lines: Rect[] = [];
  const center = (r: Rect) => r[1] + r[3] / 2;
  const sorted = [...rects].sort((a, b) => center(a) - center(b));
  for (let i = 0; i < sorted.length;) {
    const first = sorted[i++];
    const row = [first];
    while (i < sorted.length && center(sorted[i]) - center(first) <= 0.35 * Math.min(first[3], sorted[i][3])) {
      row.push(sorted[i++]);
    }
    row.sort((a, b) => a[0] - b[0]);
    let current: Rect | undefined;
    for (const [x, y, w, h] of row) {
      if (!current || x - current[0] - current[2] > Math.min(0.014, 0.7 * Math.max(current[3], h))) {
        current = [x, y, w, h];
        lines.push(current);
        continue;
      }
      const bottom = Math.max(current[1] + current[3], y + h);
      current[1] = Math.min(current[1], y);
      current[2] = Math.max(current[2], x + w - current[0]);
      current[3] = bottom - current[1];
    }
  }
  return lines;
}
