"use client";

import { useEffect } from "react";

export function ScrollIndicators() {
  useEffect(() => {
    const timers = new Map<Element, number>();
    function onScroll(event: Event) {
      const element = event.target === document ? document.documentElement : event.target;
      if (!(element instanceof Element)) return;
      if (!timers.has(element)) element.setAttribute("data-scrolling", "");
      window.clearTimeout(timers.get(element));
      timers.set(element, window.setTimeout(() => {
        element.removeAttribute("data-scrolling");
        timers.delete(element);
      }, 850));
    }
    document.addEventListener("scroll", onScroll, { capture: true, passive: true });
    return () => {
      document.removeEventListener("scroll", onScroll, true);
      timers.forEach((timer, element) => {
        window.clearTimeout(timer);
        element.removeAttribute("data-scrolling");
      });
    };
  }, []);
  return null;
}
