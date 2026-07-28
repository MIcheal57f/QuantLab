export function formatMoney(fen: number, maximumFractionDigits = 2): string {
  return new Intl.NumberFormat("zh-CN", {
    style: "currency",
    currency: "CNY",
    maximumFractionDigits,
  }).format(fen / 100);
}

export function formatCompactMoney(fen: number): string {
  const yuan = fen / 100;
  if (Math.abs(yuan) >= 10_000) {
    return `${new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 1 }).format(yuan / 10_000)}万`;
  }
  return formatMoney(fen, 0);
}

export function formatPercent(value: number, digits = 2): string {
  return `${(value * 100).toFixed(digits)}%`;
}

export function formatNumber(value: number): string {
  return new Intl.NumberFormat("zh-CN").format(value);
}

export function formatDate(value: string): string {
  return value.slice(0, 10);
}

export function shortHash(value: string, length = 9): string {
  return value.slice(0, length);
}

export function signedClass(value: number): string {
  if (value > 0) return "is-positive";
  if (value < 0) return "is-negative";
  return "is-neutral";
}
