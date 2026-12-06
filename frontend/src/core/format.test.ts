import { describe, expect, it } from "vitest";
import {
  formatAge,
  formatDecimalString,
  formatMoney,
  formatPct,
  formatPrice,
  formatQty,
  formatSignedMoney,
  marketLabel,
  normalizeTicker,
  providerLabel,
} from "./format";

describe("format", () => {
  it("money rounds half-up with grouping", () => {
    expect(formatMoney(10000)).toBe("$10,000.00");
    expect(formatMoney(1.005)).toBe("$1.01");
    expect(formatMoney(-1234.5)).toBe("-$1,234.50");
    expect(formatMoney(null)).toBe("—");
  });
  it("signed money", () => {
    expect(formatSignedMoney(12.4)).toBe("+$12.40");
    expect(formatSignedMoney(-3.1)).toBe("-$3.10");
    expect(formatSignedMoney(0)).toBe("$0.00");
    expect(formatSignedMoney(0.001)).toBe("$0.00");
    expect(formatSignedMoney(-0.001)).toBe("$0.00");
  });
  it("prices", () => {
    expect(formatPrice(190.525)).toBe("190.53");
    expect(formatPrice(0.12345)).toBe("0.1235");
    expect(formatPrice(1234.5)).toBe("1,234.50");
    expect(formatPrice(null)).toBe("—");
  });
  it("percent", () => {
    expect(formatPct(0.7509)).toBe("+0.75%");
    expect(formatPct(-1.005)).toBe("-1.01%");
    expect(formatPct(0)).toBe("0.00%");
    expect(formatPct(-0.001)).toBe("0.00%");
    expect(formatPct(0.33233, 4)).toBe("+0.3323%");
    expect(formatPct(null)).toBe("—");
  });
  it("quantities keep up to 5 decimals", () => {
    expect(formatQty(10)).toBe("10");
    expect(formatQty(0.33333)).toBe("0.33333");
    expect(formatQty(1.5)).toBe("1.5");
    expect(formatQty(1234.1)).toBe("1,234.1");
  });
  it("decimal strings", () => {
    expect(formatDecimalString("3.000030000300")).toBe("3.00");
    expect(formatDecimalString("190.505000000000")).toBe("190.51");
  });
  it("age", () => {
    expect(formatAge(3.4)).toBe("3s ago");
    expect(formatAge(125)).toBe("2m ago");
    expect(formatAge(7200)).toBe("2h ago");
    expect(formatAge(200000)).toBe("2d ago");
    expect(formatAge(null)).toBe("");
  });
  it("labels", () => {
    expect(providerLabel("simulator")).toBe("Simulator");
    expect(providerLabel("yahoo")).toBe("Yahoo");
    expect(providerLabel("massive")).toBe("Massive");
    expect(marketLabel("open", "regular")).toBe("Market open");
    expect(marketLabel("open", "pre")).toBe("Pre-market");
    expect(marketLabel("open", "post")).toBe("After hours");
    expect(marketLabel("closed", null)).toBe("Market closed");
  });
  it("normalizes tickers", () => {
    expect(normalizeTicker(" brk-b ")).toBe("BRK.B");
  });
});
