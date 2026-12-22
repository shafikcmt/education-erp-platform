import { devices, expect, type Page, test } from "@playwright/test";

import { adminApi, BASE_URL, freshTotp, loadAdmin, totp, trackCspViolations } from "./support";
import { catalog, enrollMfa, joinAndSignIn, label, noSeriousA11yIssues } from "./tenant-flows";

/**
 * Phase 9 M10: one exam through the real stack (worker, object store, PDF rendering). The owner
 * adopts the starting grading schemes, creates and schedules an exam; the subject teacher enters
 * marks on a phone and submits; the owner locks, processes, publishes and prints report cards;
 * the guardian reads the result in the portal and downloads it. Tenant hosts are enabled in this
 * throwaway stack only.
 */
const ENABLED = Boolean(process.env.E2E_TENANT_HOSTS);
const m = catalog("en");
const t = (key: string, values?: Record<string, string>) => label(m, `examinations.${key}`, values);
const PHONE = devices["Pixel 7"];

async function codeAfter(secret: string, afterStep: number): Promise<string> {
  while (Math.floor(Date.now() / 30_000) <= afterStep)
    await new Promise((r) => setTimeout(r, 1_000));
  return totp(secret);
}

/** A same-origin API call from the signed-in page (Node cannot resolve *.localhost). */
async function call(page: Page, method: string, url: string, body?: object) {
  const result = await page.evaluate(
    async ([method, url, body]) => {
      const csrf = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/)?.[1] ?? "";
      const response = await fetch(url as string, {
        method: method as string,
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
        body: body ? JSON.stringify(body) : undefined,
      });
      return { status: response.status, body: await response.text() };
    },
    [method, url, body] as const,
  );
  expect(result.status, `${method} ${url}: ${result.body}`).toBeLessThan(300);
  return result.body ? JSON.parse(result.body) : null;
}

const iso = (offsetDays: number) =>
  new Date(Date.now() + offsetDays * 86_400_000).toISOString().slice(0, 10);

/** Ask for a PDF with the button and check that the finished link serves one. */
async function expectPdf(page: Page, name: string) {
  await page.getByRole("button", { name }).first().click();
  const link = page.getByRole("link", { name: t("download"), exact: true }).first();
  await expect(link).toBeVisible({ timeout: 90_000 });
  const response = await page.context().request.get((await link.getAttribute("href"))!);
  expect((await response.body()).subarray(0, 5).toString()).toBe("%PDF-");
}

test.describe("examinations: marks on a phone, publication, report card and portal", () => {
  test.skip(!ENABLED, "tenant hosts are disabled in this stack (set E2E_TENANT_HOSTS=1)");

  test("exam set up → marks entered on a phone → locked, published → portal result", async ({
    page,
    browser,
  }, info) => {
    test.skip(info.project.name !== "desktop-chromium", "one journey per run");
    test.setTimeout(420_000);
    const run = Date.now().toString(36);
    const org = { slug: `ex${run}`, name: `Exams ${run}` };
    const ownerEmail = `owner-ex-${run}@example.test`;
    const teacherEmail = `teacher-ex-${run}@example.test`;
    const guardianEmail = `guardian-ex-${run}@example.test`;

    // 1. Platform: a school with the examinations module.
    const { api, post } = await adminApi();
    const admin = loadAdmin();
    for (let attempt = 0; attempt < 3; attempt++) {
      const csrf = (await api.storageState()).cookies.find((c) => c.name === "csrftoken")?.value;
      const response = await api.post("/api/v1/auth/step-up/", {
        data: { password: admin.password, code: await freshTotp(admin.secret) },
        headers: { "X-CSRFToken": csrf ?? "", Referer: BASE_URL },
      });
      if (response.ok()) break;
    }
    const tenant = (await post("/api/v1/platform/tenants/", {
      slug: org.slug, name: org.name, owner_email: ownerEmail, default_locale: "en",
      locales: ["en", "bn"], timezone: "Asia/Dhaka", currency: "BDT", country: "BD",
      institution: { institution_type: "school", code: "main", name: `School ${run}` },
    })) as { id: string }; // prettier-ignore
    for (const code of ["academics", "students", "staff", "parent_portal", "examinations"]) {
      await post(`/api/v1/platform/tenants/${tenant.id}/subscription/overrides/`, {
        module: code,
        kind: "grant",
        reason: "E2E pilot for the examination journey",
      });
    }
    await api.dispose();

    // 2. The owner joins and sets the section and its subject up through the API.
    const csp = await trackCspViolations(page);
    const password = await joinAndSignIn(page, org.slug, ownerEmail, org.name);
    const enrolledStep = Math.floor(Date.now() / 30_000);
    const secret = await enrollMfa(page, password);
    await call(page, "POST", "/api/v1/auth/step-up/", {
      password,
      code: await codeAfter(secret, enrolledStep),
    });
    const [institution] = (await call(page, "GET", "/api/v1/institutions/")) as { id: string }[];
    const inst = institution!.id;
    const setup = await call(page, "GET", `/api/v1/academics/setup/?institution=${inst}`);
    const [topLevel, leafLevel] = setup.levels as string[];
    const year = await call(page, "POST", "/api/v1/academics/years/", {
      institution: inst, code: `Y${run}`, name: "2027", start_date: iso(-30), end_date: iso(300),
    }); // prettier-ignore
    const six = await call(page, "POST", "/api/v1/academics/units/", {
      institution: inst, level_key: topLevel, code: "6", name: "Six",
    }); // prettier-ignore
    const sixA = await call(page, "POST", "/api/v1/academics/units/", {
      institution: inst, level_key: leafLevel, code: "6A", name: "Six A", parent: six.id,
    }); // prettier-ignore
    const subject = await call(page, "POST", "/api/v1/academics/subjects/", {
      institution: inst, code: "MATH", name: "Mathematics",
    }); // prettier-ignore
    const offering = await call(page, "POST", "/api/v1/academics/offerings/", {
      year: year.id, unit: sixA.id, subject: subject.id,
    }); // prettier-ignore
    const kids: Record<string, string> = {};
    for (const [name, number, roll] of <const>[
      ["Ana Rahman", "N-1", "1"],
      ["Bo Karim", "N-2", "2"],
    ]) {
      const student = await call(page, "POST", "/api/v1/students/", {
        institution: inst, values: { name }, number,
      }); // prettier-ignore
      await call(page, "POST", `/api/v1/students/${student.id}/enrollments/`, {
        year: year.id, unit: sixA.id, roll_number: roll, start_date: iso(-7),
      }); // prettier-ignore
      kids[name] = student.id;
    }
    const link = await call(page, "POST", `/api/v1/students/${kids["Bo Karim"]}/guardians/`, {
      values: { name: "Rina Karim", phone: "01711000101", email: guardianEmail },
      relation: "mother", is_primary: true,
    }); // prettier-ignore
    await call(page, "POST", `/api/v1/guardians/${link.guardian.id}/invite/`);
    const roles = (await call(page, "GET", "/api/v1/roles/")) as { id: string; code: string }[];
    await call(page, "POST", "/api/v1/invitations/", {
      email: teacherEmail, role: roles.find((r) => r.code === "teacher")!.id,
      scope_type: "institution", institution: inst,
    }); // prettier-ignore

    const teacherContext = await browser.newContext({ ...PHONE });
    const teacher = await teacherContext.newPage();
    const teacherCsp = await trackCspViolations(teacher);
    await joinAndSignIn(teacher, org.slug, teacherEmail, org.name);
    await expect(teacher).toHaveURL(/\/en\/dashboard$/);
    const members = (await call(page, "GET", "/api/v1/members/")) as {
      id: string;
      email: string;
    }[];
    await call(page, "POST", `/api/v1/academics/offerings/${offering.id}/teachers/`, {
      membership: members.find((x) => x.email === teacherEmail)!.id,
    });
    const guardianContext = await browser.newContext({ ...PHONE });
    const guardian = await guardianContext.newPage();
    const guardianCsp = await trackCspViolations(guardian);
    await joinAndSignIn(guardian, org.slug, guardianEmail, org.name);
    await expect(guardian).toHaveURL(/\/en\/dashboard$/);

    // 3. The owner: grading schemes, a new exam, its component and paper, marks open.
    await page.goto(page.url().replace(/\/[^/]+$/, "/examinations"));
    await page.getByRole("tab", { name: t("tabs.schemes") }).click();
    await page.getByRole("button", { name: t("adopt") }).click();
    await expect(page.getByLabel(t("tryMark")).first()).toBeVisible();
    await page
      .getByRole("button", { name: t("preview") })
      .first()
      .click();
    await expect(page.getByTestId("try-result")).toContainText("80");
    await noSeriousA11yIssues(page);
    await page.getByRole("tab", { name: t("tabs.exams") }).click();
    await page.getByRole("button", { name: t("newExam") }).click();
    const dialog = page.getByRole("dialog");
    await noSeriousA11yIssues(page);
    await dialog.getByLabel(t("code")).fill("T1");
    await dialog.getByLabel(t("name"), { exact: true }).fill("First Term");
    await dialog.getByLabel(t("startDate")).fill(iso(5));
    await dialog.getByLabel("Six A").check();
    await dialog.getByRole("button", { name: t("create") }).click();
    await expect(dialog).toBeHidden();
    const components = page.getByRole("region", { name: t("components") });
    if (!(await components.getByLabel(t("component.code")).count())) {
      await components.getByRole("button", { name: t("addComponent") }).click();
      await components.getByLabel(t("component.code")).fill("th");
      await components.getByLabel(t("component.name")).fill("Theory");
    }
    await components.getByRole("button", { name: t("saveComponents") }).click();
    await page.getByRole("button", { name: t("addPapers") }).click();
    await expect(page.getByRole("region", { name: t("papers") })).toContainText("Mathematics");
    await page.getByRole("button", { name: t("moveTo.scheduled") }).click();
    await expect(page.getByTestId("exam-status")).toHaveText(t("statuses.scheduled"));
    await page.getByRole("button", { name: t("moveTo.marks_open") }).click();
    await expect(page.getByTestId("exam-status")).toHaveText(t("statuses.marks_open"));
    await noSeriousA11yIssues(page);

    // 4. The teacher enters marks on a phone and submits.
    await teacher.goto(teacher.url().replace(/\/dashboard$/, "/examinations"));
    await expect(teacher.getByTestId("my-papers")).toContainText("Mathematics");
    await teacher
      .getByTestId("my-papers")
      .getByRole("button", { name: t("openSheet") })
      .click();
    await teacher.getByLabel(/^Mark of Ana Rahman/).fill("81");
    await teacher.getByLabel(/^Mark of Bo Karim/).fill("101");
    await expect(teacher.getByRole("button", { name: t("submit") })).toBeDisabled();
    await teacher.getByLabel(/^Mark of Bo Karim/).fill("64");
    await noSeriousA11yIssues(teacher);
    await teacher.getByRole("button", { name: t("submit") }).click();
    await expect(teacher.getByTestId("sheet-state")).toHaveText(t("states.submitted"));

    // 5. The owner locks the sheet, processes and publishes, then prints report cards.
    await page.getByRole("tab", { name: t("tabs.marks") }).click();
    await page.getByRole("button", { name: t("openSheet") }).click();
    await page.getByRole("button", { name: t("lock"), exact: true }).click();
    await expect(page.getByTestId("sheet-state")).toHaveText(t("states.locked"));
    await page.getByRole("tab", { name: t("tabs.exams") }).click();
    await page.getByRole("button", { name: t("moveTo.marks_closed") }).click();
    await expect(page.getByTestId("exam-status")).toHaveText(t("statuses.marks_closed"));
    await page.getByRole("tab", { name: t("tabs.results") }).click();
    await page.getByRole("button", { name: t("process") }).click();
    await expect(page.getByTestId("results")).toContainText("Ana Rahman");
    // A processed but unpublished result stays invisible to the family.
    await guardian.goto(guardian.url().replace(/\/dashboard$/, "/portal"));
    await expect(guardian.getByTestId("portal-results")).toContainText(t("noResults"));
    await page.getByRole("button", { name: t("publish"), exact: true }).click();
    await page
      .getByRole("dialog")
      .getByRole("button", { name: t("publish") })
      .click();
    await expect(page.getByRole("button", { name: t("unpublish") })).toBeVisible();
    await noSeriousA11yIssues(page);
    await expectPdf(page, t("reportCards"));

    // 6. The guardian sees the child's result only, and downloads the report card.
    await guardian.reload();
    const results = guardian.getByTestId("portal-results");
    await expect(results).toContainText("First Term");
    await expect(results).toContainText("64/100");
    await expect(guardian.getByText("Ana Rahman")).toHaveCount(0);
    await noSeriousA11yIssues(guardian);
    await expectPdf(guardian, t("reportCard"));

    expect(await teacherCsp()).toEqual([]);
    expect(await guardianCsp()).toEqual([]);
    expect(await csp()).toEqual([]);
    await teacherContext.close();
    await guardianContext.close();
  });
});
