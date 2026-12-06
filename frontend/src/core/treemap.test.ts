import { describe, expect, it } from "vitest";
import { squarify } from "./treemap";

describe("squarify", () => {
  it("fills the rectangle with areas proportional to values", () => {
    const rects = squarify([
      { value: 6, item: "a" },
      { value: 6, item: "b" },
      { value: 4, item: "c" },
      { value: 3, item: "d" },
      { value: 1, item: "e" },
    ]);
    expect(rects).toHaveLength(5);
    const total = rects.reduce((s, r) => s + r.w * r.h, 0);
    expect(total).toBeCloseTo(10000, 6);
    const a = rects.find((r) => r.item === "a")!;
    expect(a.w * a.h).toBeCloseTo(3000, 6);
    for (const r of rects) {
      expect(r.x).toBeGreaterThanOrEqual(-1e-9);
      expect(r.y).toBeGreaterThanOrEqual(-1e-9);
      expect(r.x + r.w).toBeLessThanOrEqual(100 + 1e-9);
      expect(r.y + r.h).toBeLessThanOrEqual(100 + 1e-9);
    }
  });

  it("ignores non-positive values and handles empty input", () => {
    expect(squarify([])).toEqual([]);
    expect(squarify([{ value: 0, item: 1 }])).toEqual([]);
    expect(squarify([{ value: 5, item: 1 }])).toEqual([{ item: 1, x: 0, y: 0, w: 100, h: 100 }]);
  });
});
