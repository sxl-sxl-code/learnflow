// Native dialogs and plain Word runs cannot display KaTeX markup.
export function plainScripts(text: string) {
  return text.replace(/\$([_^])(?:\{([0-9+-]+)\}|([0-9]))\$/g, (_, op, group, digit) => {
    const glyphs = op === "^" ? "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻" : "₀₁₂₃₄₅₆₇₈₉₊₋";
    return [...(group || digit)].map(c => glyphs["0123456789+-".indexOf(c)]).join("");
  });
}
