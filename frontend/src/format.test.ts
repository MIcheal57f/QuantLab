import { describe, expect, it } from "vitest";
import {
  formatCompactMoney,
  formatDate,
  formatMoney,
  formatNumber,
  formatPercent,
  shortHash,
  signedClass,
} from "./format";

describe("dashboard formatters", () => {
  it("keeps the backend fen unit explicit at the display boundary", () => {
    expect(formatMoney(123_456)).toContain("1,234.56");
    expect(formatCompactMoney(12_345_600)).toBe("12.3万");
  });

  it("formats ratios, dates, identifiers, and signed tones deterministically", () => {
    expect(formatPercent(-0.03916254)).toBe("-3.92%");
    expect(formatNumber(62_600)).toBe("62,600");
    expect(formatDate("2026-07-29T01:00:00+08:00")).toBe("2026-07-29");
    expect(shortHash("79bcc94b733818d1")).toBe("79bcc94b7");
    expect(signedClass(1)).toBe("is-positive");
    expect(signedClass(-1)).toBe("is-negative");
    expect(signedClass(0)).toBe("is-neutral");
  });
});
