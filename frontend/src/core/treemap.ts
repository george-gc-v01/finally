// Squarified treemap layout (Bruls, Huizing & van Wijk) in a unit rectangle.

export interface TreemapInput<T> {
  value: number;
  item: T;
}

export interface TreemapRect<T> {
  item: T;
  x: number;
  y: number;
  w: number;
  h: number;
}

function worst(row: number[], side: number): number {
  const sum = row.reduce((a, b) => a + b, 0);
  const max = Math.max(...row);
  const min = Math.min(...row);
  const s2 = side * side;
  const sum2 = sum * sum;
  return Math.max((s2 * max) / sum2, sum2 / (s2 * min));
}

/** Lay out items (values > 0) into a width × height rectangle (default 100 × 100, i.e. percentages). */
export function squarify<T>(inputs: TreemapInput<T>[], width = 100, height = 100): TreemapRect<T>[] {
  const items = inputs.filter((i) => i.value > 0 && Number.isFinite(i.value)).sort((a, b) => b.value - a.value);
  const total = items.reduce((a, b) => a + b.value, 0);
  if (total <= 0) return [];
  const scale = (width * height) / total;
  const areas = items.map((i) => i.value * scale);
  const out: TreemapRect<T>[] = [];

  let x = 0;
  let y = 0;
  let w = width;
  let h = height;
  let idx = 0;

  while (idx < areas.length) {
    const side = Math.min(w, h);
    const row: number[] = [areas[idx]];
    let next = idx + 1;
    while (next < areas.length && worst([...row, areas[next]], side) <= worst(row, side)) {
      row.push(areas[next]);
      next++;
    }
    const rowSum = row.reduce((a, b) => a + b, 0);
    if (w >= h) {
      // Lay the row out vertically along the left edge.
      const rw = rowSum / h;
      let cy = y;
      row.forEach((a, k) => {
        const rh = a / rw;
        out.push({ item: items[idx + k].item, x, y: cy, w: rw, h: rh });
        cy += rh;
      });
      x += rw;
      w -= rw;
    } else {
      const rh = rowSum / w;
      let cx = x;
      row.forEach((a, k) => {
        const rw = a / rh;
        out.push({ item: items[idx + k].item, x: cx, y, w: rw, h: rh });
        cx += rw;
      });
      y += rh;
      h -= rh;
    }
    idx = next;
  }
  return out;
}
