import { useEffect, useRef } from "react";

/** Decorative topographic contours for the Field Manual cover. */
export function AtlasArt() {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const canvas = ref.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const w = 780,
      h = 315,
      cell = 6,
      cols = w / cell + 1,
      rows = Math.ceil(h / cell) + 1;
    canvas.width = w * 2;
    canvas.height = h * 2;
    ctx.scale(2, 2);
    function elevation(x: number, y: number) {
      const px = x + 21 * Math.sin(y / 39) + 12 * Math.cos(x / 69 + y / 30);
      const py = y + 12 * Math.sin(x / 47) - 13 * Math.sin(y / 53);
      const peak = (cx: number, cy: number, sx: number, sy: number) =>
        Math.exp(-((px - cx) ** 2 / sx ** 2 + (py - cy) ** 2 / sy ** 2));
      return (
        peak(440, 166, 200, 94) +
        0.87 * peak(585, 59, 86, 74) +
        0.78 * peak(720, 267, 122, 84) +
        0.55 * peak(180, 293, 129, 91) +
        0.13 * Math.sin(px / 80 + py / 69)
      );
    }
    const grid = Array.from({ length: rows }, (_, j) =>
      Array.from({ length: cols }, (_, i) => elevation(i * cell, j * cell)),
    );
    for (let n = 0; n < 37; n++) {
      const level = -0.12 + n * 0.037;
      ctx.beginPath();
      for (let j = 0; j < rows - 1; j++)
        for (let i = 0; i < cols - 1; i++) {
          const vals = [
            grid[j][i],
            grid[j][i + 1],
            grid[j + 1][i + 1],
            grid[j + 1][i],
          ];
          const pts = [
            [i * cell, j * cell],
            [(i + 1) * cell, j * cell],
            [(i + 1) * cell, (j + 1) * cell],
            [i * cell, (j + 1) * cell],
          ];
          const cut: number[][] = [];
          for (let e = 0; e < 4; e++) {
            const next = (e + 1) % 4;
            if (vals[e] < level === vals[next] < level) continue;
            const t = (level - vals[e]) / (vals[next] - vals[e]);
            cut.push([
              pts[e][0] + t * (pts[next][0] - pts[e][0]),
              pts[e][1] + t * (pts[next][1] - pts[e][1]),
            ]);
          }
          for (let e = 1; e < cut.length; e += 2) {
            ctx.moveTo(cut[e - 1][0], cut[e - 1][1]);
            ctx.lineTo(cut[e][0], cut[e][1]);
          }
        }
      ctx.strokeStyle = n % 5 === 0 ? "#faac78" : "#bb7856";
      ctx.lineWidth = n % 5 === 0 ? 1.12 : 0.7;
      ctx.stroke();
    }
    [
      [413, 156],
      [583, 64],
      [710, 241],
    ].forEach(([x, y]) => {
      ctx.strokeStyle = "#fabc91";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.arc(x, y, 5, 0, Math.PI * 2);
      ctx.stroke();
      ctx.beginPath();
      ctx.moveTo(x - 9, y);
      ctx.lineTo(x + 9, y);
      ctx.moveTo(x, y - 9);
      ctx.lineTo(x, y + 9);
      ctx.stroke();
    });
  }, []);
  return <canvas aria-hidden="true" ref={ref} className="atlas-contours" />;
}
