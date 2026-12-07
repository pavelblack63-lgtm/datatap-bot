import { describe, expect, test } from "vitest";
import { DATS_SCALE, formatDats } from "./dats";

describe("formatDats", () => {
  test("целые суммы", () => {
    expect(formatDats(0)).toBe("0.00");
    expect(formatDats(DATS_SCALE)).toBe("1.00");
    expect(formatDats(12_345)).toBe("123.45");
  });

  test("дробная часть дополняется нулями", () => {
    expect(formatDats(5)).toBe("0.05");
    expect(formatDats(150)).toBe("1.50");
    expect(formatDats(99)).toBe("0.99");
  });

  test("отрицательные суммы (корректировки админа)", () => {
    expect(formatDats(-205)).toBe("-2.05");
    expect(formatDats(-1)).toBe("-0.01");
  });

  test("нецелые входы округляются вниз (защита от float-мусора)", () => {
    expect(formatDats(199.99)).toBe("1.99");
    expect(formatDats(-10.5)).toBe("-0.10");
  });
});
