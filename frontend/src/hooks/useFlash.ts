"use client";

import { useEffect, useRef, useState } from "react";

export type Flash = "up" | "down" | null;

/**
 * Flash when the displayed price differs from the price last displayed
 * (PLAN.md §10). Repeated snapshots with an unchanged price never flash, and
 * `direction`/`change` are deliberately ignored. The highlight is applied
 * instantly, held for `durationMs`, then fades out via a ~500ms CSS transition.
 */
export function useFlash(price: number | null | undefined, durationMs = 250): Flash {
  const last = useRef<number | null>(null);
  const [flash, setFlash] = useState<Flash>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (price === null || price === undefined || !Number.isFinite(price)) return;
    const prev = last.current;
    last.current = price;
    if (prev === null || prev === price) return;
    setFlash(price > prev ? "up" : "down");
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => setFlash(null), durationMs);
  }, [price, durationMs]);

  useEffect(() => () => {
    if (timer.current) clearTimeout(timer.current);
  }, []);

  return flash;
}
