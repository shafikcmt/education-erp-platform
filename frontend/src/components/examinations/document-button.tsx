"use client";

import type { Schemas } from "@erp/api-client";
import { useQuery } from "@tanstack/react-query";
import { useTranslations } from "next-intl";
import { useState } from "react";

import { useAction } from "@/components/tenancy/simple-form";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";

type Queued = Schemas["GeneratedDocument"];

/** Asks for a PDF, polls until the worker has made it, then offers the download. */
export function DocumentButton({
  label,
  request,
  disabled,
}: {
  label: string;
  request: () => Promise<Queued>;
  disabled?: boolean;
}) {
  const t = useTranslations("examinations");
  const { run, failure } = useAction();
  const [id, setId] = useState("");
  const state = useQuery({
    queryKey: ["files", "document", id],
    enabled: Boolean(id),
    queryFn: () =>
      unwrap(
        api().GET("/api/v1/files/documents/{document_id}/", {
          params: { path: { document_id: id } },
        }),
      ),
    refetchInterval: (query) => (query.state.data?.status === "queued" ? 1500 : false),
  });
  const data = id ? state.data : undefined;
  return (
    <span className="inline-flex flex-wrap items-center gap-2">
      <Button
        type="button"
        size="sm"
        variant="outline"
        disabled={disabled || data?.status === "queued"}
        onClick={() => void run(async () => setId((await request()).id))}
      >
        {label}
      </Button>
      {data?.status === "queued" ? (
        <span role="status" className="text-muted-foreground text-xs">
          {t("preparing")}
        </span>
      ) : null}
      {data?.status === "ready" && data.url ? (
        <a className="text-sm font-medium underline" href={data.url}>
          {t("download")}
        </a>
      ) : null}
      {data?.status === "failed" ? (
        <span role="alert" className="text-destructive text-xs">
          {t("documentFailed")}
        </span>
      ) : null}
      {failure ? (
        <span role="alert" className="text-destructive text-xs">
          {failure}
        </span>
      ) : null}
    </span>
  );
}
