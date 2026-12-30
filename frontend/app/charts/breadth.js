/** 涨跌家数（纯函数）。只统计有限的 change_pct；缺失单列，不补零、不计入比例。 */

export function summarizeBreadth(rows) {
  const counts = { up: 0, down: 0, flat: 0, unknown: 0 };
  for (const row of rows ?? []) {
    const raw = row?.change_pct;
    const num = Number(raw);
    if (raw === null || raw === undefined || raw === "" || !Number.isFinite(num)) {
      counts.unknown += 1;
      continue;
    }
    if (num > 0) counts.up += 1;
    else if (num < 0) counts.down += 1;
    else counts.flat += 1;
  }
  const known = counts.up + counts.down + counts.flat;
  const pct = (count) => (known ? (count / known) * 100 : 0);
  return {
    ...counts,
    known,
    total: known + counts.unknown,
    upPct: pct(counts.up),
    downPct: pct(counts.down),
    flatPct: pct(counts.flat),
  };
}
