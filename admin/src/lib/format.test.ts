import { describe, expect, test } from "vitest";
import { formatDats, parseAmount, validateReason } from "./format";

describe("formatDats", () => {
  test("форматирование целых DATS без float", () => {
    expect(formatDats(0)).toBe("0.00");
    expect(formatDats(100)).toBe("1.00");
    expect(formatDats(12_345)).toBe("123.45");
    expect(formatDats(-205)).toBe("-2.05");
  });
});

describe("validateReason", () => {
  test("причина короче 5 символов невалидна", () => {
    expect(validateReason("")).toBe(false);
    expect(validateReason("   ")).toBe(false);
    expect(validateReason("abc")).toBe(false);
    expect(validateReason("abcd")).toBe(false);
  });

  test("причина от 5 символов (с учётом trim) валидна", () => {
    expect(validateReason("abcde")).toBe(true);
    expect(validateReason("  компенсация  ")).toBe(true);
    expect(validateReason("x".repeat(5))).toBe(true);
  });
});

describe("parseAmount", () => {
  test("целые числа со знаком", () => {
    expect(parseAmount("100")).toBe(100);
    expect(parseAmount("-50")).toBe(-50);
    expect(parseAmount(" 42 ")).toBe(42);
    expect(parseAmount("0")).toBe(0);
  });

  test("отклоняет дробные, пустые и мусорные значения", () => {
    expect(parseAmount("")).toBeNull();
    expect(parseAmount("1.5")).toBeNull();
    expect(parseAmount("10e3")).toBeNull();
    expect(parseAmount("abc")).toBeNull();
    expect(parseAmount("123456789012345678901234567890")).toBeNull();
  });
});
