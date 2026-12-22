"use client";

import type { Schemas } from "@erp/api-client";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useLocale, useTranslations } from "next-intl";
import { useState } from "react";

import { useInstitutionChoice } from "@/components/academics/institution-picker";
import { useAction } from "@/components/tenancy/simple-form";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { api } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import { canAnywhere, localName, useTenantContext } from "@/lib/tenancy/context";

/** Grading schemes: adopt the starting schemes, try a mark, and publish a new version. */
export function SchemesPanel() {
  const t = useTranslations("examinations");
  const queryClient = useQueryClient();
  const { data: context } = useTenantContext();
  const manage = canAnywhere(context, "examinations.scheme.manage");
  const { institution, picker } = useInstitutionChoice();
  const { run, failure } = useAction();
  const schemes = useQuery({
    queryKey: ["examinations", "schemes", institution],
    enabled: Boolean(institution),
    queryFn: () =>
      unwrap(api().GET("/api/v1/examinations/schemes/", { params: { query: { institution } } })),
  });
  return (
    <div className="grid gap-4">
      {picker}
      {failure ? <Alert variant="destructive">{failure}</Alert> : null}
      {manage && institution ? (
        <div>
          <Button
            size="sm"
            onClick={() =>
              void run(async () => {
                await unwrap(
                  api().POST("/api/v1/examinations/schemes/adopt/", { body: { institution } }),
                );
                await queryClient.invalidateQueries({ queryKey: ["examinations", "schemes"] });
              })
            }
          >
            {t("adopt")}
          </Button>
        </div>
      ) : null}
      <p className="text-muted-foreground text-sm">{t("schemesHint")}</p>
      {(schemes.data ?? []).map((s) => (
        <Scheme key={`${s.id}-${s.current_version}`} scheme={s} manage={manage} />
      ))}
    </div>
  );
}

function Scheme({ scheme, manage }: { scheme: Schemas["GradingScheme"]; manage: boolean }) {
  const t = useTranslations("examinations");
  const locale = useLocale();
  const queryClient = useQueryClient();
  const { run, failure } = useAction();
  const current = scheme.versions.find((v) => v.number === scheme.current_version);
  const [text, setText] = useState(() => JSON.stringify(current?.definition ?? {}, null, 2));
  const [marks, setMarks] = useState("80");
  const [result, setResult] = useState<string | null>(null);
  const parsed = (() => {
    try {
      return JSON.parse(text) as Record<string, unknown>;
    } catch {
      return null;
    }
  })();
  return (
    <Card>
      <CardHeader>
        <CardTitle>
          {localName(scheme, locale)} · {t("version", { number: scheme.current_version })}
        </CardTitle>
      </CardHeader>
      <CardContent className="grid gap-3 text-sm">
        {failure ? <Alert variant="destructive">{failure}</Alert> : null}
        <details>
          <summary className="cursor-pointer font-medium">{t("definition")}</summary>
          <textarea
            className="bg-background mt-2 h-64 w-full rounded-md border p-2 font-mono text-xs"
            aria-label={t("definition")}
            readOnly={!manage}
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
          {parsed === null ? <p className="text-destructive">{t("badJson")}</p> : null}
          {manage ? (
            <Button
              size="sm"
              disabled={!parsed}
              onClick={() =>
                void run(async () => {
                  await unwrap(
                    api().POST("/api/v1/examinations/schemes/{scheme_id}/versions/", {
                      params: { path: { scheme_id: scheme.id } },
                      body: { definition: parsed ?? {} },
                    }),
                  );
                  await queryClient.invalidateQueries({ queryKey: ["examinations", "schemes"] });
                })
              }
            >
              {t("saveVersion")}
            </Button>
          ) : null}
        </details>
        <div className="flex flex-wrap items-end gap-3">
          <Field id={`try-${scheme.id}`} label={t("tryMark")}>
            {(aria) => (
              <Input
                className="w-28"
                inputMode="decimal"
                value={marks}
                onChange={(e) => setMarks(e.target.value)}
                {...aria}
              />
            )}
          </Field>
          <Button
            size="sm"
            variant="outline"
            disabled={!parsed || !marks.trim()}
            onClick={() =>
              void run(async () => {
                const out = await unwrap(
                  api().POST("/api/v1/examinations/schemes/preview/", {
                    body: {
                      kind: scheme.kind,
                      definition: parsed ?? {},
                      subjects: [{ subject: "sample", marks, full_marks: "100", optional: false }],
                    },
                  }),
                );
                setResult(
                  [
                    `${out.percentage}%`,
                    out.grade,
                    out.gpa ? `${t("gpa")} ${out.gpa}` : "",
                    out.passed ? t("passed") : t("failed"),
                  ]
                    .filter(Boolean)
                    .join(" · "),
                );
              })
            }
          >
            {t("preview")}
          </Button>
          {result ? <p data-testid="try-result">{result}</p> : null}
        </div>
      </CardContent>
    </Card>
  );
}
