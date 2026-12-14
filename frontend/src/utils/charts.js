// Decides which charts are meaningful for a result set. Charts are only offered when the data supports them.
export function analyzeResult(columns, rows) {
  const numericCols = [];
  columns.forEach((_, i) => {
    const values = rows.map((r) => r[i]).filter((v) => v !== null && v !== undefined);
    if (values.length > 0 && values.every((v) => typeof v === "number" && Number.isFinite(v))) numericCols.push(i);
  });
  const labelCol = columns.findIndex((_, i) => !numericCols.includes(i));
  const labelIndex = labelCol === -1 ? 0 : labelCol;
  const valueCols = numericCols.filter((i) => i !== labelIndex);
  const count = rows.length;
  const hasValues = valueCols.length > 0;
  const bar = !hasValues ? "No numeric column to plot." : count < 1 ? "No rows." : count > 60 ? "Too many rows (more than 60) for a readable chart." : null;
  const line = !hasValues ? "No numeric column to plot." : count < 3 ? "A line chart needs at least 3 rows." : count > 200 ? "Too many rows for a line chart." : null;
  const pieValues = hasValues ? rows.map((r) => r[valueCols[0]]) : [];
  const pie = !hasValues
    ? "No numeric column to plot."
    : count < 2 || count > 12
    ? "A pie chart needs between 2 and 12 rows."
    : pieValues.some((v) => v === null || v < 0)
    ? "A pie chart needs non-negative values."
    : pieValues.reduce((a, b) => a + b, 0) <= 0
    ? "All values are zero."
    : null;
  return { numericCols, labelIndex, valueCols, reasons: { bar, line, pie }, numericOnlyForSummary: numericCols };
}

export function buildChartData(columns, rows, labelIndex, valueIdxs, limit = 200) {
  return rows.slice(0, limit).map((r) => {
    const point = { name: r[labelIndex] === null || r[labelIndex] === undefined ? "NULL" : String(r[labelIndex]) };
    valueIdxs.forEach((i) => {
      point[columns[i]] = r[i];
    });
    return point;
  });
}

export function summarize(columns, rows, numericCols) {
  return numericCols.slice(0, 4).map((i) => {
    const vals = rows.map((r) => r[i]).filter((v) => typeof v === "number");
    const sum = vals.reduce((a, b) => a + b, 0);
    return { column: columns[i], sum, avg: vals.length ? sum / vals.length : 0, min: Math.min(...vals), max: Math.max(...vals) };
  });
}

export const CHART_COLORS = ["#6366f1", "#06b6d4", "#f59e0b", "#10b981", "#ef4444", "#8b5cf6", "#ec4899", "#14b8a6", "#f97316", "#84cc16", "#0ea5e9", "#a855f7"];
