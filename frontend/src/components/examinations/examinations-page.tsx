"use client";

import { useTranslations } from "next-intl";
import { useState } from "react";

import { Tabs } from "@/components/admissions/shared";
import { PageHeader } from "@/components/app/page-header";
import { canAnywhere, useTenantContext } from "@/lib/tenancy/context";

import { DocumentsPanel } from "./documents-panel";
import { ExamsPanel } from "./exams-panel";
import { MarksPanel } from "./marks-panel";
import { ResultsPanel } from "./results-panel";
import { SchemesPanel } from "./schemes-panel";

type Tab = "marks" | "exams" | "results" | "documents" | "schemes";

export const EXAM_KEY = ["examinations"] as const;

/** Examinations (Phase 9 M9): marks entry, exam setup, results, printable documents and grading
 * schemes. Each tab shows only with its permission; the server decides what each contains. */
export function ExaminationsPage() {
  const t = useTranslations("examinations");
  const { data: context } = useTenantContext();
  const has = (code: string) => canAnywhere(context, `examinations.${code}`);
  const tabs: Tab[] = [];
  if (has("marks.enter") || has("marks.view") || has("marks.moderate")) tabs.push("marks");
  if (has("exam.view") || has("exam.manage")) tabs.push("exams");
  if (has("result.view") || has("result.process") || has("result.publish")) tabs.push("results");
  if (has("document.generate")) tabs.push("documents");
  if (has("scheme.manage") || has("exam.manage")) tabs.push("schemes");
  const [active, setActive] = useState<Tab | null>(null);
  const current: Tab = active ?? tabs[0] ?? "exams";
  return (
    <>
      <PageHeader title={t("title")} description={t("subtitle")} />
      {tabs.length > 1 ? (
        <Tabs
          label={t("title")}
          tabs={tabs}
          current={current}
          onChange={setActive}
          name={(key) => t(`tabs.${key}`)}
        />
      ) : null}
      {current === "marks" ? <MarksPanel /> : null}
      {current === "exams" ? <ExamsPanel /> : null}
      {current === "results" ? <ResultsPanel /> : null}
      {current === "documents" ? <DocumentsPanel /> : null}
      {current === "schemes" ? <SchemesPanel /> : null}
    </>
  );
}
