"use client";

import { useQuery } from "@tanstack/react-query";
import { useLocale, useTranslations } from "next-intl";
import { useState } from "react";

import { useInstitutionChoice } from "@/components/academics/institution-picker";
import { SELECT_CLASS } from "@/components/tenancy/simple-form";
import { Field } from "@/components/ui/field";
import { api } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import { localName } from "@/lib/tenancy/context";

/** Institution and exam selectors shared by the panels (the newest exam by default). */
export function useExamChoice() {
  const t = useTranslations("examinations");
  const locale = useLocale();
  const { institution, picker: institutionPicker } = useInstitutionChoice();
  const exams = useQuery({
    queryKey: ["examinations", "exams", institution],
    enabled: Boolean(institution),
    queryFn: () =>
      unwrap(api().GET("/api/v1/examinations/exams/", { params: { query: { institution } } })),
  });
  const [chosen, setChosen] = useState("");
  const exam = (exams.data ?? []).find((e) => e.id === chosen) ?? exams.data?.[0];
  const picker = (
    <div className="grid gap-3 sm:grid-cols-2">
      {institutionPicker}
      <Field id="exam-choice" label={t("exam")}>
        {(aria) => (
          <select
            className={SELECT_CLASS}
            value={exam?.id ?? ""}
            onChange={(e) => setChosen(e.target.value)}
            {...aria}
          >
            {(exams.data ?? []).map((e) => (
              <option key={e.id} value={e.id}>
                {localName(e, locale)} · {t(`statuses.${e.status}`)}
              </option>
            ))}
          </select>
        )}
      </Field>
    </div>
  );
  return { institution, exam, exams: exams.data, picker, choose: setChosen };
}
