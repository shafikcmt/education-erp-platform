"use client";

import type { Schemas } from "@erp/api-client";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useLocale, useTranslations } from "next-intl";
import { useState } from "react";

import { ActionDialog, useAction } from "@/components/tenancy/simple-form";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { api } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import { canAnywhere, useTenantContext } from "@/lib/tenancy/context";

import { DocumentButton } from "./document-button";
import { useExamChoice } from "./exam-picker";

type Run = Schemas["ResultRun"];

const published = (run: Run) => Boolean(run.published_at && !run.unpublished_at);

/** Processing runs of an exam: process, compare with the previous run, publish or unpublish,
 * read the results and print report cards, tabulation sheets and transcripts. */
export function ResultsPanel() {
  const t = useTranslations("examinations");
  const queryClient = useQueryClient();
  const { data: context } = useTenantContext();
  const { run: act, failure } = useAction();
  const { exam, picker } = useExamChoice();
  const [chosen, setChosen] = useState("");
  const runs = useQuery({
    queryKey: ["examinations", "runs", exam?.id],
    enabled: Boolean(exam),
    queryFn: () =>
      unwrap(
        api().GET("/api/v1/examinations/exams/{exam_id}/runs/", {
          params: { path: { exam_id: exam?.id ?? "" } },
        }),
      ),
  });
  const current = (runs.data ?? []).find((r) => r.id === chosen) ?? runs.data?.[0];
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["examinations"] });
  const can = (code: string) => canAnywhere(context, `examinations.${code}`);
  return (
    <div className="grid gap-4">
      {picker}
      {failure ? <Alert variant="destructive">{failure}</Alert> : null}
      {exam && can("result.process") ? (
        <div>
          <Button
            onClick={() =>
              void act(async () => {
                const made = await unwrap(
                  api().POST("/api/v1/examinations/exams/{exam_id}/runs/", {
                    params: { path: { exam_id: exam.id } },
                  }),
                );
                setChosen(made.id);
                await refresh();
              })
            }
          >
            {t("process")}
          </Button>
        </div>
      ) : null}
      {runs.data && !runs.data.length ? (
        <p className="text-muted-foreground text-sm">{t("noRuns")}</p>
      ) : null}
      <ul className="flex flex-wrap gap-2" aria-label={t("runs")}>
        {(runs.data ?? []).map((r) => (
          <li key={r.id}>
            <Button
              size="sm"
              variant={r.id === current?.id ? "default" : "outline"}
              onClick={() => setChosen(r.id)}
            >
              {t("runNumber", { number: r.number })}
              {r.draft ? ` · ${t("draft")}` : ""}
              {published(r) ? ` · ${t("published")}` : ""}
            </Button>
          </li>
        ))}
      </ul>
      {current ? (
        <RunView
          key={current.id}
          run={current}
          previous={(runs.data ?? []).find((r) => r.number === current.number - 1)}
          onChanged={refresh}
        />
      ) : null}
    </div>
  );
}

function RunView({
  run,
  previous,
  onChanged,
}: {
  run: Run;
  previous?: Run;
  onChanged: () => Promise<unknown>;
}) {
  const t = useTranslations("examinations");
  const locale = useLocale() === "bn" ? "bn" : "en";
  const { data: context } = useTenantContext();
  const can = (code: string) => canAnywhere(context, `examinations.${code}`);
  const [reason, setReason] = useState("");
  const detail = useQuery({
    queryKey: ["examinations", "run", run.id],
    queryFn: () =>
      unwrap(
        api().GET("/api/v1/examinations/runs/{run_id}/", {
          params: { path: { run_id: run.id } },
        }),
      ),
  });
  const changes = useQuery({
    queryKey: ["examinations", "compare", run.id, previous?.id],
    enabled: Boolean(previous) && can("result.process"),
    queryFn: () =>
      unwrap(
        api().GET("/api/v1/examinations/runs/{run_id}/compare/", {
          params: { path: { run_id: previous?.id ?? "" }, query: { with: run.id } },
        }),
      ),
  });
  const path = { run_id: run.id };
  const summary = (values: Schemas["RunChange"]["before"]) =>
    values
      ? [
          Number(values.total),
          values.gpa ? `${t("gpa")} ${values.gpa}` : "",
          values.grade,
          values.passed ? t("passed") : t("failed"),
          values.eligible ? "" : t("notEligible"),
        ]
          .filter((part) => part !== "")
          .join(" · ")
      : "—";
  const document = (body: Omit<Schemas["DocumentRequestRequest"], "mix">) =>
    unwrap(api().POST("/api/v1/examinations/documents/", { body: { ...body, mix: true } }));
  return (
    <Card>
      <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
        <CardTitle>{t("runNumber", { number: run.number })}</CardTitle>
        <div className="flex flex-wrap gap-2">
          {can("result.publish") && !run.draft && !run.stale && !published(run) ? (
            <ActionDialog
              trigger={<Button size="sm">{t("publish")}</Button>}
              title={t("publish")}
              description={t("publishHint")}
              submit={t("publish")}
              onSubmit={async () => {
                await unwrap(
                  api().POST("/api/v1/examinations/runs/{run_id}/publish/", { params: { path } }),
                );
                await onChanged();
              }}
            >
              <></>
            </ActionDialog>
          ) : null}
          {can("result.publish") && published(run) ? (
            <ActionDialog
              trigger={
                <Button size="sm" variant="outline">
                  {t("unpublish")}
                </Button>
              }
              title={t("unpublish")}
              submit={t("unpublish")}
              disabled={!reason.trim()}
              onSubmit={async () => {
                await unwrap(
                  api().POST("/api/v1/examinations/runs/{run_id}/unpublish/", {
                    params: { path },
                    body: { reason },
                  }),
                );
                await onChanged();
              }}
            >
              <Field id="unpublish-reason" label={t("reason")}>
                {(aria) => (
                  <Input value={reason} onChange={(e) => setReason(e.target.value)} {...aria} />
                )}
              </Field>
            </ActionDialog>
          ) : null}
        </div>
      </CardHeader>
      <CardContent className="grid gap-3 text-sm">
        {run.draft ? <Alert variant="warning">{t("draftHint")}</Alert> : null}
        {run.stale ? <Alert variant="warning">{t("staleRun")}</Alert> : null}
        {changes.data ? (
          <div className="grid gap-1" data-testid="run-changes">
            <p>{t("changes", { count: changes.data.length })}</p>
            <ul className="text-muted-foreground grid gap-1">
              {changes.data.map((c) => (
                <li key={c.student}>
                  {detail.data?.results.find((r) => r.student === c.student)?.name ?? t("notInRun")}
                  : {summary(c.before)} → {summary(c.after)}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        {can("document.generate") ? (
          <div className="flex flex-wrap gap-3">
            <DocumentButton
              label={t("reportCards")}
              request={() => document({ kind: "report_card", run: run.id, locale })}
            />
            <DocumentButton
              label={t("tabulation")}
              request={() => document({ kind: "tabulation_sheet", run: run.id, locale })}
            />
            <a
              className="self-center underline"
              href={`/api/v1/examinations/runs/${run.id}/tabulation.csv`}
              download
            >
              {t("csv")}
            </a>
          </div>
        ) : null}
        <ul className="grid gap-2" data-testid="results">
          {(detail.data?.results ?? []).map((r) => (
            <li
              key={r.id}
              className="flex flex-wrap items-center justify-between gap-2 rounded-md border p-3"
            >
              <span>
                <span className="font-medium">{r.name}</span> · {t("total")} {Number(r.total)} ·{" "}
                {r.gpa ? `${t("gpa")} ${r.gpa} · ` : ""}
                {r.grade ? `${r.grade} · ` : ""}
                {r.passed ? t("passed") : t("failed")}
                {r.eligible ? "" : ` · ${t("notEligible")}`}
              </span>
              {can("document.generate") ? (
                <DocumentButton
                  label={t("transcript")}
                  request={() => document({ kind: "transcript", student: r.student, locale })}
                />
              ) : null}
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  );
}
