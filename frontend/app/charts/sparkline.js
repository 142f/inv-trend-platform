/** 迷你走势（纯函数）：数值序列 → SVG path 指令。无 DOM、无第三方依赖。 */
export function sparklineModel(values, { width = 32, height = 16, pad = 1.5 } = {}) {
  const clean = (values ?? []).map((value) => {
    if (value === null || value === undefined || value === "") return null;
    const num = Number(value);
    return Number.isFinite(num) ? num : null;
  });
  const points = clean.filter((value) => value !== null);
  if (points.length < 2) return null;
  const min = Math.min(...points);
  const max = Math.max(...points);
  const span = max - min || 1;
  const innerW = Math.max(1, width - pad * 2);
  const innerH = Math.max(1, height - pad * 2);
  const stepX = innerW / (clean.length - 1);
  let d = "";
  let areaD = "";
  let penDown = false;
  let segStartX = null;
  let lastX = null;
  let lastY = null;
  const baselineY = (height - pad).toFixed(2);
  clean.forEach((value, index) => {
    if (value === null) {
      if (penDown && lastX !== null && segStartX !== null) {
        areaD += ` L${lastX} ${baselineY} L${segStartX} ${baselineY} Z`;
      }
      penDown = false;
      segStartX = null;
      return;
    }
    const x = (pad + index * stepX).toFixed(2);
    const y = (height - pad - ((value - min) / span) * innerH).toFixed(2);
    d += `${penDown ? " L" : "M"}${x} ${y}`;
    if (!penDown) {
      segStartX = x;
      areaD += `${areaD ? " " : ""}M${x} ${y}`;
    } else {
      areaD += ` L${x} ${y}`;
    }
    lastX = x;
    lastY = y;
    penDown = true;
  });
  if (penDown && lastX !== null && segStartX !== null) {
    areaD += ` L${lastX} ${baselineY} L${segStartX} ${baselineY} Z`;
  }
  const first = points[0];
  const last = points.at(-1);
  return {
    d, areaD,
    lastPoint: lastX !== null && lastY !== null ? { x: Number(lastX), y: Number(lastY) } : null,
    min, max, first, last,
    direction: last > first ? "up" : last < first ? "down" : "flat",
  };
}

/** 52 周位置：0=最低，100=最高；区间退化或数据不足返回 null。 */
export function rangePosition(closes, highs, lows) {
  const validHighs = (highs ?? []).filter((value) => Number.isFinite(Number(value)) && value !== null).map(Number);
  const validLows = (lows ?? []).filter((value) => Number.isFinite(Number(value)) && value !== null).map(Number);
  const last = Number((closes ?? []).at(-1));
  if (!validHighs.length || !validLows.length || !Number.isFinite(last)) return null;
  const high = Math.max(...validHighs);
  const low = Math.min(...validLows);
  if (!(high > low)) return null;
  return { high, low, position: ((last - low) / (high - low)) * 100 };
}
