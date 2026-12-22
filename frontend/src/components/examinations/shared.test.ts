import { describe, expect, it } from "vitest";

import { cellKey, changedMarks, markError } from "./shared";

describe("marks helpers", () => {
  it("accepts only numbers within the full marks", () => {
    expect(markError("", "100")).toBe(false);
    expect(markError("72.5", "100")).toBe(false);
    expect(markError("101", "100")).toBe(true);
    expect(markError("-1", "100")).toBe(true);
    expect(markError("1.234", "100")).toBe(true);
    expect(markError("abc", "100")).toBe(true);
  });

  it("sends only changed cells, with the right status", () => {
    const [a, b, c] = [cellKey("s1", "c"), cellKey("s2", "c"), cellKey("s3", "c")];
    const initial = {
      [a]: { marks: "50", status: "present" as const },
      [b]: { marks: "", status: "" as const },
      [c]: { marks: "", status: "" as const },
    };
    const current = {
      [a]: { marks: "50", status: "present" as const },
      [b]: { marks: "61", status: "" as const },
      [c]: { marks: "", status: "absent" as const },
    };
    expect(changedMarks(initial, current)).toEqual([
      { student: "s2", component: "c", marks: "61", status: "present" },
      { student: "s3", component: "c", status: "absent" },
    ]);
  });
});
