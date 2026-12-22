"use client";

import type { Schemas } from "@erp/api-client";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useLocale, useTranslations } from "next-intl";
import { useState } from "react";

import { ActionDialog, SELECT_CLASS, useAction } from "@/components/tenancy/simple-form";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { api } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import { localName } from "@/lib/tenancy/context";

import { useExamChoice } from "./exam-picker";
import { COMPONENT_CODE, NEXT_STATUS } from "./shared";

const KINDS = ["term", "final", "class_test", "model_test", "composite"] as const;
type Detail = Schemas["ExamDetail"];

/** Exam setup: create an exam, set its components (or, for a composite, its source exams), add
 * and schedule papers, and move it through its states. */
export function ExamsPanel() {
  const t = useTranslations("examinations");
  const { institution, exam, exams, picker, choose } = useExamChoice();
  const detail = useQuery({
    queryKey: ["examinations", "exam", exam?.id],
    enabled: Boolean(exam),
    queryFn: () =>
      unwrap(
        api().GET("/api/v1/examinations/exams/{exam_id}/", {
          params: { path: { exam_id: exam?.id ?? "" } },
        }),
      ),
  });
  return (
    <div className="grid gap-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        {picker}
        {institution ? <CreateExam institution={institution} onCreated={choose} /> : null}
      </div>
      {exams && !exams.length ? (
        <p className="text-muted-foreground text-sm">{t("noExams")}</p>
      ) : null}
      {detail.data ? (
        <ExamDetailView key={detail.data.exam.id} detail={detail.data} exams={exams ?? []} />
      ) : null}
    </div>
  );
}

function CreateExam({
  institution,
  onCreated,
}: {
  institution: string;
  onCreated: (id: string) => void;
}) {
  const t = useTranslations("examinations");
  const locale = useLocale();
  const queryClient = useQueryClient();
  const years = useQuery({
    queryKey: ["academics", "years", institution],
    queryFn: () =>
      unwrap(api().GET("/api/v1/academics/years/", { params: { query: { institution } } })),
  });
  const units = useQuery({
    queryKey: ["academics", "units", institution],
    queryFn: () =>
      unwrap(api().GET("/api/v1/academics/units/", { params: { query: { institution } } })),
  });
  const schemes = useQuery({
    queryKey: ["examinations", "schemes", institution],
    queryFn: () =>
      unwrap(api().GET("/api/v1/examinations/schemes/", { params: { query: { institution } } })),
  });
  const [form, setForm] = useState({
    year: "",
    code: "",
    name: "",
    kind: "term" as (typeof KINDS)[number],
    scheme: "",
    start: "",
  });
  const [chosen, setChosen] = useState<string[]>([]);
  const year = form.year || years.data?.[0]?.id || "";
  const scheme = form.scheme || schemes.data?.[0]?.id || "";
  return (
    <ActionDialog
      trigger={<Button size="sm">{t("newExam")}</Button>}
      title={t("newExam")}
      submit={t("create")}
      disabled={!year || !form.code || !form.name || !form.start || !chosen.length}
      onSubmit={async () => {
        const created = await unwrap(
          api().POST("/api/v1/examinations/exams/", {
            body: {
              institution,
              year,
              code: form.code,
              name: form.name,
              kind: form.kind,
              scheme: scheme || null,
              start_date: form.start,
              units: chosen,
            },
          }),
        );
        await queryClient.invalidateQueries({ queryKey: ["examinations", "exams"] });
        onCreated(created.exam.id);
      }}
    >
      <Field id="exam-year" label={t("year")}>
        {(aria) => (
          <select
            className={SELECT_CLASS}
            value={year}
            onChange={(e) => setForm({ ...form, year: e.target.value })}
            {...aria}
          >
            {(years.data ?? []).map((y) => (
              <option key={y.id} value={y.id}>
                {localName(y, locale)}
              </option>
            ))}
          </select>
        )}
      </Field>
      <Field id="exam-code" label={t("code")}>
        {(aria) => (
          <Input
            value={form.code}
            onChange={(e) => setForm({ ...form, code: e.target.value })}
            {...aria}
          />
        )}
      </Field>
      <Field id="exam-name" label={t("name")}>
        {(aria) => (
          <Input
            value={form.name}
            onChange={(e) => setForm({ ...form, name: e.target.value })}
            {...aria}
          />
        )}
      </Field>
      <Field id="exam-kind" label={t("kind")}>
        {(aria) => (
          <select
            className={SELECT_CLASS}
            value={form.kind}
            onChange={(e) => setForm({ ...form, kind: e.target.value as (typeof KINDS)[number] })}
            {...aria}
          >
            {KINDS.map((k) => (
              <option key={k} value={k}>
                {t(`kinds.${k}`)}
              </option>
            ))}
          </select>
        )}
      </Field>
      <Field id="exam-scheme" label={t("scheme")}>
        {(aria) => (
          <select
            className={SELECT_CLASS}
            value={scheme}
            onChange={(e) => setForm({ ...form, scheme: e.target.value })}
            {...aria}
          >
            {(schemes.data ?? []).map((s) => (
              <option key={s.id} value={s.id}>
                {localName(s, locale)}
              </option>
            ))}
          </select>
        )}
      </Field>
      <Field id="exam-start" label={t("startDate")}>
        {(aria) => (
          <Input
            type="date"
            value={form.start}
            onChange={(e) => setForm({ ...form, start: e.target.value })}
            {...aria}
          />
        )}
      </Field>
      <fieldset className="grid max-h-40 gap-1 overflow-y-auto text-sm">
        <legend className="mb-1 font-medium">{t("classes")}</legend>
        {(units.data ?? []).map((u) => (
          <label key={u.id} className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={chosen.includes(u.id)}
              onChange={(e) =>
                setChosen(e.target.checked ? [...chosen, u.id] : chosen.filter((x) => x !== u.id))
              }
            />
            {localName(u, locale)}
          </label>
        ))}
      </fieldset>
    </ActionDialog>
  );
}

function ExamDetailView({ detail, exams }: { detail: Detail; exams: Schemas["Exam"][] }) {
  const t = useTranslations("examinations");
  const queryClient = useQueryClient();
  const { run, failure } = useAction();
  const exam = detail.exam;
  const composite = exam.kind === "composite";
  const path = { exam_id: exam.id };
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["examinations"] });
  const next = NEXT_STATUS[exam.status] ?? [];
  return (
    <Card>
      <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
        <CardTitle>
          {exam.name} · <span data-testid="exam-status">{t(`statuses.${exam.status}`)}</span>
        </CardTitle>
        {detail.can_manage ? (
          <div className="flex flex-wrap gap-2">
            {next
              .filter((to) => !composite || ["draft", "scheduled"].includes(to))
              .map((to) => (
                <Button
                  key={to}
                  size="sm"
                  variant="outline"
                  onClick={() =>
                    void run(async () => {
                      await unwrap(
                        api().POST("/api/v1/examinations/exams/{exam_id}/transition/", {
                          params: { path },
                          body: { to: to as "scheduled" },
                        }),
                      );
                      await refresh();
                    })
                  }
                >
                  {t(`moveTo.${to as "draft"}`)}
                </Button>
              ))}
          </div>
        ) : null}
      </CardHeader>
      <CardContent className="grid gap-4">
        {failure ? <Alert variant="destructive">{failure}</Alert> : null}
        {composite ? (
          <Parts detail={detail} exams={exams} onSaved={refresh} />
        ) : (
          <Components detail={detail} onSaved={refresh} />
        )}
        {!composite ? <Papers detail={detail} /> : null}
      </CardContent>
    </Card>
  );
}

function Components({ detail, onSaved }: { detail: Detail; onSaved: () => Promise<unknown> }) {
  const t = useTranslations("examinations");
  const { run, failure } = useAction();
  const start = () =>
    detail.components
      .filter((c) => !c.subject)
      .map((c) => ({
        code: c.code,
        name: c.name,
        full: String(Number(c.full_marks)),
        pass: c.pass_marks ? String(Number(c.pass_marks)) : "",
      }));
  const [rows, setRows] = useState(start);
  const editable = detail.can_manage && ["draft", "scheduled"].includes(detail.exam.status);
  const set = (index: number, change: Partial<(typeof rows)[number]>) =>
    setRows(rows.map((r, i) => (i === index ? { ...r, ...change } : r)));
  return (
    <section className="grid gap-2" aria-label={t("components")}>
      <h3 className="font-medium">{t("components")}</h3>
      {failure ? <Alert variant="destructive">{failure}</Alert> : null}
      {rows.map((row, index) => (
        <div key={index} className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          {(["code", "name", "full", "pass"] as const).map((field) => (
            <Input
              key={field}
              aria-label={t(`component.${field}`)}
              placeholder={t(`component.${field}`)}
              disabled={!editable}
              value={row[field]}
              onChange={(e) =>
                set(index, {
                  [field]: field === "code" ? e.target.value.toLowerCase() : e.target.value,
                })
              }
            />
          ))}
        </div>
      ))}
      {editable ? <p className="text-muted-foreground text-xs">{t("codeHint")}</p> : null}
      {editable ? (
        <div className="flex gap-2">
          <Button
            size="sm"
            variant="outline"
            onClick={() => setRows([...rows, { code: "", name: "", full: "100", pass: "" }])}
          >
            {t("addComponent")}
          </Button>
          <Button
            size="sm"
            disabled={
              !rows.length || rows.some((r) => !COMPONENT_CODE.test(r.code) || !r.name || !r.full)
            }
            onClick={() =>
              void run(async () => {
                await unwrap(
                  api().PUT("/api/v1/examinations/exams/{exam_id}/components/", {
                    params: { path: { exam_id: detail.exam.id } },
                    body: {
                      components: rows.map((r, order) => ({
                        code: r.code,
                        name: r.name,
                        full_marks: r.full,
                        pass_marks: r.pass || null,
                        order,
                      })),
                    },
                  }),
                );
                await onSaved();
              })
            }
          >
            {t("saveComponents")}
          </Button>
        </div>
      ) : null}
    </section>
  );
}

function Parts({
  detail,
  exams,
  onSaved,
}: {
  detail: Detail;
  exams: Schemas["Exam"][];
  onSaved: () => Promise<unknown>;
}) {
  const t = useTranslations("examinations");
  const { run, failure } = useAction();
  const sources = exams.filter((e) => e.kind !== "composite" && e.year === detail.exam.year);
  const [weights, setWeights] = useState<Record<string, string>>(() =>
    Object.fromEntries(detail.parts.map((p) => [p.source, String(Number(p.weight))])),
  );
  const editable = detail.can_manage && detail.exam.status === "draft";
  return (
    <section className="grid gap-2" aria-label={t("parts")}>
      <h3 className="font-medium">{t("parts")}</h3>
      {failure ? <Alert variant="destructive">{failure}</Alert> : null}
      {sources.map((e) => (
        <label key={e.id} className="flex items-center justify-between gap-3 text-sm">
          {e.name}
          <Input
            className="w-24"
            inputMode="decimal"
            aria-label={t("weightOf", { name: e.name })}
            disabled={!editable}
            value={weights[e.id] ?? ""}
            onChange={(event) => setWeights({ ...weights, [e.id]: event.target.value })}
          />
        </label>
      ))}
      {editable ? (
        <Button
          size="sm"
          onClick={() =>
            void run(async () => {
              await unwrap(
                api().PUT("/api/v1/examinations/exams/{exam_id}/parts/", {
                  params: { path: { exam_id: detail.exam.id } },
                  body: {
                    parts: Object.entries(weights)
                      .filter(([, weight]) => weight.trim())
                      .map(([source_exam, weight]) => ({ source_exam, weight })),
                  },
                }),
              );
              await onSaved();
            })
          }
        >
          {t("saveParts")}
        </Button>
      ) : null}
    </section>
  );
}

function Papers({ detail }: { detail: Detail }) {
  const t = useTranslations("examinations");
  const queryClient = useQueryClient();
  const { run, failure } = useAction();
  const exam = detail.exam;
  const papers = useQuery({
    queryKey: ["examinations", "papers", exam.id],
    queryFn: () =>
      unwrap(
        api().GET("/api/v1/examinations/exams/{exam_id}/papers/", {
          params: { path: { exam_id: exam.id } },
        }),
      ),
  });
  return (
    <section className="grid gap-2" aria-label={t("papers")}>
      <h3 className="font-medium">{t("papers")}</h3>
      {failure ? <Alert variant="destructive">{failure}</Alert> : null}
      <ul className="grid gap-2">
        {(papers.data ?? []).map((p) => (
          <li
            key={p.id}
            className="flex flex-wrap items-center justify-between gap-2 rounded-md border p-3 text-sm"
          >
            <span>
              {p.unit_name} · {p.subject_name} · {p.date ?? t("notScheduled")}{" "}
              {p.start_time?.slice(0, 5) ?? ""}
            </span>
            {detail.can_manage ? <Schedule paper={p} /> : null}
          </li>
        ))}
      </ul>
      {detail.can_manage && ["draft", "scheduled"].includes(exam.status) ? (
        <Button
          size="sm"
          variant="outline"
          onClick={() =>
            void run(async () => {
              await unwrap(
                api().POST("/api/v1/examinations/exams/{exam_id}/papers/", {
                  params: { path: { exam_id: exam.id } },
                  body: {},
                }),
              );
              await queryClient.invalidateQueries({ queryKey: ["examinations"] });
            })
          }
        >
          {t("addPapers")}
        </Button>
      ) : null}
    </section>
  );
}

function Schedule({ paper }: { paper: Schemas["ExamPaper"] }) {
  const t = useTranslations("examinations");
  const queryClient = useQueryClient();
  const [date, setDate] = useState(paper.date ?? "");
  const [time, setTime] = useState(paper.start_time?.slice(0, 5) ?? "");
  const [minutes, setMinutes] = useState(String(paper.duration_minutes ?? ""));
  return (
    <ActionDialog
      trigger={
        <Button size="sm" variant="outline">
          {t("schedule")}
        </Button>
      }
      title={`${paper.unit_name} · ${paper.subject_name}`}
      submit={t("save")}
      onSubmit={async () => {
        await unwrap(
          api().PATCH("/api/v1/examinations/papers/{paper_id}/", {
            params: { path: { paper_id: paper.id } },
            body: {
              date: date || null,
              start_time: time || null,
              duration_minutes: minutes ? Number(minutes) : null,
            },
          }),
        );
        await queryClient.invalidateQueries({ queryKey: ["examinations", "papers"] });
      }}
    >
      <Field id="paper-date" label={t("date")}>
        {(aria) => (
          <Input type="date" value={date} onChange={(e) => setDate(e.target.value)} {...aria} />
        )}
      </Field>
      <Field id="paper-time" label={t("startTime")}>
        {(aria) => (
          <Input type="time" value={time} onChange={(e) => setTime(e.target.value)} {...aria} />
        )}
      </Field>
      <Field id="paper-minutes" label={t("minutes")}>
        {(aria) => (
          <Input
            type="number"
            min={1}
            max={720}
            value={minutes}
            onChange={(e) => setMinutes(e.target.value)}
            {...aria}
          />
        )}
      </Field>
    </ActionDialog>
  );
}
