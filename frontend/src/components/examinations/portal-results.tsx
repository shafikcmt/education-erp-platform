"use client";

import { useQuery } from "@tanstack/react-query";
import { useLocale, useTranslations } from "next-intl";

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { api } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import { useTenantContext } from "@/lib/tenancy/context";
import { isEntitled } from "@/lib/tenancy/entitlements";

import { DocumentButton } from "./document-button";

/** A child's (or my own) published results in the portal, with PDF downloads. */
export function PortalResults({ studentId }: { studentId: string }) {
  const t = useTranslations("examinations");
  const locale = useLocale() === "bn" ? "bn" : "en";
  const { data: context } = useTenantContext();
  const enabled = isEntitled(context, "examinations");
  const data = useQuery({
    queryKey: ["examinations", "portal", studentId],
    enabled: enabled && Boolean(studentId),
    retry: false,
    queryFn: () =>
      unwrap(
        api().GET("/api/v1/examinations/portal/students/{student_id}/", {
          params: { path: { student_id: studentId } },
        }),
      ),
  });
  if (!enabled || !data.data) return null;
  const view = data.data;
  const ask = (body: { kind: "report_card" | "transcript"; exam?: string }) =>
    unwrap(
      api().POST("/api/v1/examinations/portal/students/{student_id}/documents/", {
        params: { path: { student_id: studentId } },
        body: { ...body, locale },
      }),
    );
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("portalTitle")}</CardTitle>
      </CardHeader>
      <CardContent className="grid gap-3 text-sm" data-testid="portal-results">
        {!view.results.length ? <p className="text-muted-foreground">{t("noResults")}</p> : null}
        {view.results.map((r) => (
          <div key={r.exam} className="grid gap-2 rounded-md border p-3">
            <p className="font-medium">
              {r.exam_name} · {r.gpa ? `${t("gpa")} ${r.gpa} · ` : ""}
              {r.grade ? `${r.grade} · ` : ""}
              {r.passed ? t("passed") : t("failed")}
            </p>
            <ul className="grid gap-1">
              {r.subjects.map((s) => (
                <li key={s.subject} className="flex justify-between gap-3">
                  <span>{s.name}</span>
                  <span className="tabular-nums">
                    {Number(s.marks)}/{Number(s.full_marks)} {s.letter}
                  </span>
                </li>
              ))}
            </ul>
            <DocumentButton
              label={t("reportCard")}
              request={() => ask({ kind: "report_card", exam: r.exam })}
            />
          </div>
        ))}
        {view.results.length ? (
          <DocumentButton label={t("transcript")} request={() => ask({ kind: "transcript" })} />
        ) : null}
        {view.cgpa ? <p className="font-medium">{t("cgpa", { value: view.cgpa })}</p> : null}
      </CardContent>
    </Card>
  );
}
