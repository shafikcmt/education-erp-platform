/** Pure helpers of the examination screens (Phase 9 M9), kept apart so they are unit-tested. */

export const MARK_STATUSES = ["present", "absent", "exempt", "malpractice"] as const;
export type MarkStatus = (typeof MARK_STATUSES)[number];
export type Cell = { marks: string; status: MarkStatus | "" };

export const cellKey = (student: string, component: string) => `${student}|${component}`;

/** A typed mark is a number with at most two decimals between 0 and the full marks. */
export function markError(value: string, fullMarks: string): boolean {
  if (value.trim() === "") return false;
  if (!/^\d+(\.\d{1,2})?$/.test(value.trim())) return true;
  return Number(value) > Number(fullMarks);
}

/** The request entries for the cells that changed. Typing a mark means the student sat the
 * paper; another status clears the mark; a cleared cell is not sent (there is no "unmark"). */
export function changedMarks(initial: Record<string, Cell>, current: Record<string, Cell>) {
  const out: { student: string; component: string; marks?: string; status: MarkStatus }[] = [];
  for (const [key, cell] of Object.entries(current)) {
    const before = initial[key];
    if (before && before.marks === cell.marks && before.status === cell.status) continue;
    const [student = "", component = ""] = key.split("|");
    const status = cell.status || (cell.marks.trim() ? "present" : "");
    if (!status) continue;
    if (status === "present") {
      if (!cell.marks.trim()) continue;
      out.push({ student, component, marks: cell.marks.trim(), status });
    } else {
      out.push({ student, component, status });
    }
  }
  return out;
}

export const NEXT_STATUS: Record<string, string[]> = {
  draft: ["scheduled"],
  scheduled: ["marks_open", "draft"],
  marks_open: ["marks_closed"],
  marks_closed: ["marks_open"],
  processed: [],
  published: [],
};

/** Component codes as the server accepts them: a lowercase letter, then letters, digits or _. */
export const COMPONENT_CODE = /^[a-z][a-z0-9_]{0,31}$/;
