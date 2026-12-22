"use client";

import type { Schemas } from "@erp/api-client";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useTranslations } from "next-intl";
import { useMemo, useState } from "react";

import { ActionDialog, SELECT_CLASS, useAction } from "@/components/tenancy/simple-form";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { api } from "@/lib/api/browser";
import { isApiError, unwrap } from "@/lib/api/errors";
import { cn } from "@/lib/utils";

import { useExamChoice } from "./exam-picker";
import { MARK_STATUSES, type Cell, cellKey, changedMarks, markError } from "./shared";

type Sheet = Schemas["MarksSheet"];
const SHEET_KEY = ["examinations", "sheet"] as const;

/** My papers with marks open, plus every paper of a chosen exam (for moderators). */
export function MarksPanel() {
  const t = useTranslations("examinations");
  const [open, setOpen] = useState("");
  const mine = useQuery({
    queryKey: ["examinations", "mine"],
    queryFn: () => unwrap(api().GET("/api/v1/examinations/papers/mine/")),
  });
  if (open) return <MarksSheetView paperId={open} onClose={() => setOpen("")} />;
  return (
    <div className="grid gap-4">
      <Card>
        <CardHeader>
          <CardTitle>{t("myPapers")}</CardTitle>
        </CardHeader>
        <CardContent>
          {mine.data && !mine.data.length ? (
            <p className="text-muted-foreground text-sm">{t("noPapers")}</p>
          ) : null}
          <ul className="grid gap-2 sm:grid-cols-2" data-testid="my-papers">
            {(mine.data ?? []).map((p) => (
              <li
                key={p.id}
                className="flex items-center justify-between gap-3 rounded-md border p-3"
              >
                <span>
                  <span className="block font-medium">
                    {p.unit_name} · {p.subject_name}
                  </span>
                  <span className="text-muted-foreground text-sm">
                    {p.exam_name} · {t(`states.${p.state}`)}
                  </span>
                </span>
                <Button size="sm" onClick={() => setOpen(p.id)}>
                  {t("openSheet")}
                </Button>
              </li>
            ))}
          </ul>
        </CardContent>
      </Card>
      <ExamPapers onOpen={setOpen} />
    </div>
  );
}

function ExamPapers({ onOpen }: { onOpen: (id: string) => void }) {
  const t = useTranslations("examinations");
  const { exam, picker } = useExamChoice();
  const papers = useQuery({
    queryKey: ["examinations", "papers", exam?.id],
    enabled: Boolean(exam),
    queryFn: () =>
      unwrap(
        api().GET("/api/v1/examinations/exams/{exam_id}/papers/", {
          params: { path: { exam_id: exam?.id ?? "" } },
        }),
      ),
  });
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("allPapers")}</CardTitle>
      </CardHeader>
      <CardContent className="grid gap-3">
        {picker}
        <ul className="grid gap-2">
          {(papers.data ?? []).map((p) => (
            <li
              key={p.id}
              className="flex items-center justify-between gap-3 rounded-md border p-3"
            >
              <span>
                {p.unit_name} · {p.subject_name} · {t(`states.${p.state}`)}
              </span>
              <Button size="sm" variant="outline" onClick={() => onOpen(p.id)}>
                {t("openSheet")}
              </Button>
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  );
}

function initialCells(sheet: Sheet): Record<string, Cell> {
  const out: Record<string, Cell> = {};
  for (const row of sheet.rows) {
    for (const cell of row.cells) {
      out[cellKey(row.student_id, cell.component)] = {
        marks: cell.marks ? String(Number(cell.marks)) : "",
        status: (cell.status ?? "") as Cell["status"],
      };
    }
  }
  return out;
}

export function MarksSheetView({ paperId, onClose }: { paperId: string; onClose: () => void }) {
  const t = useTranslations("examinations");
  const sheet = useQuery({
    queryKey: [...SHEET_KEY, paperId],
    queryFn: () =>
      unwrap(
        api().GET("/api/v1/examinations/papers/{paper_id}/marks/", {
          params: { path: { paper_id: paperId } },
        }),
      ),
    refetchOnWindowFocus: false,
  });
  if (!sheet.data) {
    return (
      <div className="grid gap-2">
        <p className="text-muted-foreground text-sm">{t("loading")}</p>
        <Button variant="outline" size="sm" onClick={onClose}>
          {t("back")}
        </Button>
      </div>
    );
  }
  // A new version from the server (save, reload) remounts the sheet with fresh values.
  return (
    <SheetBody
      key={`${sheet.data.paper.version}-${sheet.dataUpdatedAt}`}
      sheet={sheet.data}
      paperId={paperId}
      onClose={onClose}
      reload={() => sheet.refetch()}
    />
  );
}

function SheetBody({
  sheet,
  paperId,
  onClose,
  reload,
}: {
  sheet: Sheet;
  paperId: string;
  onClose: () => void;
  reload: () => Promise<unknown>;
}) {
  const t = useTranslations("examinations");
  const queryClient = useQueryClient();
  const { run, failure } = useAction();
  const initial = useMemo(() => initialCells(sheet), [sheet]);
  const [cells, setCells] = useState(initial);
  const [reason, setReason] = useState("");
  const [stale, setStale] = useState(false);
  const paper = sheet.paper;
  const submitted = paper.state === "submitted" || paper.state === "moderated";
  const editable = (sheet.can_enter && paper.state === "open") || (sheet.can_moderate && submitted);
  const needsReason = submitted && sheet.can_moderate;
  const entries = changedMarks(initial, cells);
  const invalid = sheet.components.some((c) =>
    sheet.rows.some((r) =>
      markError(cells[cellKey(r.student_id, c.id)]?.marks ?? "", c.full_marks),
    ),
  );
  const path = { paper_id: paperId };

  const act = (action: () => Promise<Sheet>) =>
    run(async () => {
      try {
        const next = await action();
        queryClient.setQueryData([...SHEET_KEY, paperId], next);
        await queryClient.invalidateQueries({ queryKey: ["examinations", "mine"] });
        await queryClient.invalidateQueries({ queryKey: ["examinations", "papers"] });
      } catch (error) {
        if (isApiError(error, "stale_sheet")) {
          setStale(true);
          return;
        }
        throw error;
      }
    });
  const saveNow = async () => {
    if (!entries.length) return sheet;
    return unwrap(
      api().POST("/api/v1/examinations/papers/{paper_id}/marks/save/", {
        params: { path },
        body: { version: paper.version, entries, reason },
      }),
    );
  };
  const submit = () =>
    act(async () => {
      const saved = await saveNow();
      return unwrap(
        api().POST("/api/v1/examinations/papers/{paper_id}/marks/submit/", {
          params: { path },
          body: { version: saved.paper.version },
        }),
      );
    });
  const lock = () =>
    act(async () => {
      const saved = await saveNow();
      return unwrap(
        api().POST("/api/v1/examinations/papers/{paper_id}/marks/lock/", {
          params: { path },
          body: { version: saved.paper.version },
        }),
      );
    });
  const set = (key: string, change: Partial<Cell>) =>
    setCells({ ...cells, [key]: { ...(cells[key] ?? { marks: "", status: "" }), ...change } });
  const nextInput = (from: HTMLInputElement) => {
    const inputs = [...document.querySelectorAll<HTMLInputElement>("input[data-mark]")];
    inputs[inputs.indexOf(from) + 1]?.focus();
  };

  return (
    <Card>
      <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
        <CardTitle>
          {paper.unit_name} · {paper.subject_name}
        </CardTitle>
        <div className="flex items-center gap-2 text-sm">
          <span data-testid="sheet-state">{t(`states.${paper.state}`)}</span>
          <Button variant="outline" size="sm" onClick={onClose}>
            {t("back")}
          </Button>
        </div>
      </CardHeader>
      <CardContent className="grid gap-3 pb-24">
        {failure ? <Alert variant="destructive">{failure}</Alert> : null}
        {stale ? (
          <Alert variant="destructive">
            <div className="flex flex-wrap items-center gap-3">
              <span>{t("stale")}</span>
              <Button size="sm" variant="outline" onClick={() => void reload()}>
                {t("reload")}
              </Button>
            </div>
          </Alert>
        ) : null}
        {needsReason ? (
          <Field id="marks-reason" label={t("reason")} hint={t("reasonHint")}>
            {(aria) => (
              <Input value={reason} onChange={(e) => setReason(e.target.value)} {...aria} />
            )}
          </Field>
        ) : null}
        {!sheet.rows.length ? <p className="text-sm">{t("emptyRoster")}</p> : null}
        <ul className="grid gap-2" aria-label={t("students")}>
          {sheet.rows.map((row) => (
            <li
              key={row.student_id}
              className="grid gap-2 rounded-md border p-3 sm:flex sm:items-end"
            >
              <p className="font-medium sm:w-56">
                <span className="text-muted-foreground me-2 tabular-nums">
                  {row.roll_number || "·"}
                </span>
                {row.name}
              </p>
              {sheet.components.map((c) => {
                const key = cellKey(row.student_id, c.id);
                const cell = cells[key] ?? { marks: "", status: "" };
                const bad = markError(cell.marks, c.full_marks);
                return (
                  <div key={c.id} className="grid gap-1">
                    <span className="text-muted-foreground text-xs">
                      {c.name} / {Number(c.full_marks)}
                    </span>
                    <div className="flex gap-2">
                      <Input
                        data-mark
                        className={cn("w-24", bad ? "border-destructive" : "")}
                        inputMode="decimal"
                        aria-label={t("markOf", { name: row.name, component: c.name })}
                        aria-invalid={bad}
                        disabled={!editable || !["", "present"].includes(cell.status)}
                        value={cell.marks}
                        onChange={(e) =>
                          set(key, {
                            marks: e.target.value,
                            status: e.target.value ? "present" : "",
                          })
                        }
                        onKeyDown={(e) => {
                          if (e.key === "Enter") nextInput(e.currentTarget);
                        }}
                      />
                      <select
                        className={SELECT_CLASS}
                        aria-label={t("statusOf", { name: row.name, component: c.name })}
                        disabled={!editable}
                        value={cell.status}
                        onChange={(e) => {
                          const status = e.target.value as Cell["status"];
                          set(key, {
                            status,
                            marks: ["", "present"].includes(status) ? cell.marks : "",
                          });
                        }}
                      >
                        <option value="">—</option>
                        {MARK_STATUSES.map((s) => (
                          <option key={s} value={s}>
                            {t(`markStatus.${s}`)}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>
                );
              })}
            </li>
          ))}
        </ul>
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <a
            className="underline"
            href={`/api/v1/examinations/papers/${paperId}/marks/csv/`}
            download
          >
            {t("csv")}
          </a>
          {editable ? (
            <label className="flex flex-wrap items-center gap-2">
              {t("importCsv")}
              <input
                type="file"
                accept=".csv,text/csv"
                disabled={needsReason && !reason.trim()}
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  e.target.value = "";
                  if (!file) return;
                  void act(async () =>
                    unwrap(
                      api().POST("/api/v1/examinations/papers/{paper_id}/marks/import/", {
                        params: { path },
                        body: { version: paper.version, csv: await file.text(), reason },
                      }),
                    ),
                  );
                }}
              />
            </label>
          ) : null}
        </div>
        <div className="bg-background fixed inset-x-0 bottom-0 z-10 flex flex-wrap justify-end gap-2 border-t p-3 sm:static sm:border-0 sm:p-0">
          {editable ? (
            <Button
              variant="outline"
              disabled={!entries.length || invalid || (needsReason && !reason.trim())}
              onClick={() => void act(saveNow)}
            >
              {t("save")}
            </Button>
          ) : null}
          {sheet.can_enter && paper.state === "open" ? (
            <Button disabled={invalid} onClick={() => void submit()}>
              {t("submit")}
            </Button>
          ) : null}
          {sheet.can_moderate && submitted ? (
            <Button
              disabled={invalid || (entries.length > 0 && !reason.trim())}
              onClick={() => void lock()}
            >
              {t("lock")}
            </Button>
          ) : null}
          {sheet.can_moderate && paper.state === "locked" ? (
            <UnlockDialog paperId={paperId} />
          ) : null}
        </div>
      </CardContent>
    </Card>
  );
}

function UnlockDialog({ paperId }: { paperId: string }) {
  const t = useTranslations("examinations");
  const queryClient = useQueryClient();
  const [reason, setReason] = useState("");
  return (
    <ActionDialog
      trigger={<Button size="sm">{t("unlock")}</Button>}
      title={t("unlock")}
      submit={t("unlock")}
      disabled={!reason.trim()}
      onSubmit={async () => {
        await unwrap(
          api().POST("/api/v1/examinations/papers/{paper_id}/marks/unlock/", {
            params: { path: { paper_id: paperId } },
            body: { reason },
          }),
        );
        await queryClient.invalidateQueries({ queryKey: SHEET_KEY });
      }}
    >
      <Field id="unlock-reason" label={t("reason")}>
        {(aria) => <Input value={reason} onChange={(e) => setReason(e.target.value)} {...aria} />}
      </Field>
    </ActionDialog>
  );
}
