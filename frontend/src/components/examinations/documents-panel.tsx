"use client";

import { useQuery } from "@tanstack/react-query";
import { useLocale, useTranslations } from "next-intl";
import { useState } from "react";

import { useAction } from "@/components/tenancy/simple-form";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { api } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";

import { DocumentButton } from "./document-button";
import { useExamChoice } from "./exam-picker";

/** Admit cards and seat plans of a scheduled exam. */
export function DocumentsPanel() {
  const t = useTranslations("examinations");
  const locale = useLocale() === "bn" ? "bn" : "en";
  const { exam, picker } = useExamChoice();
  const { run, failure } = useAction();
  const [date, setDate] = useState("");
  const [time, setTime] = useState("");
  const [mix, setMix] = useState(true);
  const [chosen, setChosen] = useState<string[]>([]);
  const examId = exam?.id ?? "";
  const rooms = useQuery({
    queryKey: ["examinations", "rooms", examId],
    enabled: Boolean(exam),
    queryFn: () =>
      unwrap(
        api().GET("/api/v1/examinations/exams/{exam_id}/rooms/", {
          params: { path: { exam_id: examId } },
        }),
      ),
  });
  const sitting = { date: date || exam?.start_date || "", start_time: time || null, mix, locale };
  const [plan, setPlan] = useState<{ room: string; name: string; count: number }[]>([]);
  if (!exam) return <div className="grid gap-4">{picker}</div>;
  return (
    <div className="grid gap-4">
      {picker}
      <Card>
        <CardHeader>
          <CardTitle>{t("admitCards")}</CardTitle>
        </CardHeader>
        <CardContent>
          <DocumentButton
            label={t("admitCards")}
            disabled={exam.status === "draft"}
            request={() =>
              unwrap(
                api().POST("/api/v1/examinations/documents/", {
                  body: { kind: "admit_card", exam: examId, locale, mix: true },
                }),
              )
            }
          />
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle>{t("seatPlan")}</CardTitle>
        </CardHeader>
        <CardContent className="grid gap-3">
          {failure ? <Alert variant="destructive">{failure}</Alert> : null}
          <div className="grid gap-3 sm:grid-cols-2">
            <Field id="seat-date" label={t("date")}>
              {(aria) => (
                <Input
                  type="date"
                  value={sitting.date}
                  onChange={(e) => setDate(e.target.value)}
                  {...aria}
                />
              )}
            </Field>
            <Field id="seat-time" label={t("startTime")}>
              {(aria) => (
                <Input
                  type="time"
                  value={time}
                  onChange={(e) => setTime(e.target.value)}
                  {...aria}
                />
              )}
            </Field>
          </div>
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={mix} onChange={(e) => setMix(e.target.checked)} />
            {t("mix")}
          </label>
          <fieldset className="grid gap-1 text-sm">
            <legend className="mb-1 font-medium">{t("rooms")}</legend>
            {rooms.data && !rooms.data.length ? <p>{t("noRooms")}</p> : null}
            {(rooms.data ?? []).map((r) => (
              <label key={r.id} className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={chosen.includes(r.id)}
                  onChange={(e) =>
                    setChosen(
                      e.target.checked ? [...chosen, r.id] : chosen.filter((x) => x !== r.id),
                    )
                  }
                />
                {r.name} ({r.capacity ?? "—"})
              </label>
            ))}
          </fieldset>
          <div className="flex flex-wrap items-center gap-3">
            <Button
              size="sm"
              disabled={!chosen.length || !sitting.date}
              onClick={() =>
                void run(async () => {
                  const made = await unwrap(
                    api().POST("/api/v1/examinations/exams/{exam_id}/seat-plan/", {
                      params: { path: { exam_id: examId } },
                      body: { ...sitting, rooms: chosen },
                    }),
                  );
                  setPlan(made.map((p) => ({ room: p.room, name: p.name, count: p.seats.length })));
                })
              }
            >
              {t("preview")}
            </Button>
            <DocumentButton
              label={t("printSeatPlan")}
              disabled={!chosen.length || !sitting.date}
              request={() =>
                unwrap(
                  api().POST("/api/v1/examinations/documents/", {
                    body: { ...sitting, kind: "seat_plan", exam: examId, rooms: chosen },
                  }),
                )
              }
            />
          </div>
          <ul className="text-sm" data-testid="seat-plan">
            {plan.map((p) => (
              <li key={p.room}>{t("roomCount", { room: p.name, count: p.count })}</li>
            ))}
          </ul>
        </CardContent>
      </Card>
    </div>
  );
}
