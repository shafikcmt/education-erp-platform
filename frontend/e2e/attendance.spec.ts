import { devices, expect, type Page, test } from "@playwright/test";

import { adminApi, BASE_URL, freshTotp, loadAdmin, totp, trackCspViolations } from "./support";
import { catalog, enrollMfa, joinAndSignIn, label, noSeriousA11yIssues } from "./tenant-flows";

/**
 * Phase 8 M9: attendance through the real stack (worker, mail) on a phone. A school owner sets
 * up a section with two students and a class teacher; the class teacher opens today's register
 * on a mobile viewport, marks one student absent and submits; the absent student's guardian
 * gets the in-app alert, sees the day in the portal and requests leave; the class teacher
 * approves it; the owner reads the daily report and its CSV. Tenant hosts are enabled in this
 * throwaway stack only.
 */
const ENABLED = Boolean(process.env.E2E_TENANT_HOSTS);
const m = catalog("en");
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

test.describe("attendance on a phone: register, alert, leave and reports", () => {
  test.skip(!ENABLED, "tenant hosts are disabled in this stack (set E2E_TENANT_HOSTS=1)");

  test("class teacher marks on a phone → guardian alerted, requests leave → approved → report", async ({
    page,
    browser,
  }, info) => {
    test.skip(info.project.name !== "desktop-chromium", "one journey per run");
    test.setTimeout(420_000);
    const run = Date.now().toString(36);
    const org = { slug: `at${run}`, name: `Attendance ${run}` };
    const ownerEmail = `owner-at-${run}@example.test`;
    const teacherEmail = `teacher-at-${run}@example.test`;
    const guardianEmail = `guardian-at-${run}@example.test`;

    // 1. Platform: a school with the attendance module.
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
    for (const code of ["academics", "students", "staff", "parent_portal", "attendance"]) {
      await post(`/api/v1/platform/tenants/${tenant.id}/subscription/overrides/`, {
        module: code,
        kind: "grant",
        reason: "E2E pilot for the attendance journey",
      });
    }
    await api.dispose();

    // 2. The owner joins, enrols MFA, steps up and sets the section up through the API (the
    //    screens for this were tested in Phases 6 and 7).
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
    const classTeacher = roles.find((r) => r.code === "class_teacher")!;
    await call(page, "POST", "/api/v1/invitations/", {
      email: teacherEmail, role: classTeacher.id, scope_type: "institution", institution: inst,
    }); // prettier-ignore

    // 3. The class teacher joins on a phone; the owner links her staff profile and makes her
    //    the class teacher of Six A.
    const teacherContext = await browser.newContext({ ...PHONE });
    const teacher = await teacherContext.newPage();
    const teacherCsp = await trackCspViolations(teacher);
    await joinAndSignIn(teacher, org.slug, teacherEmail, org.name);
    await expect(teacher).toHaveURL(/\/en\/dashboard$/);
    const members = (await call(page, "GET", "/api/v1/members/")) as {
      id: string;
      email: string;
    }[];
    const teacherMember = members.find((x) => x.email === teacherEmail)!;
    const profile = await call(page, "POST", "/api/v1/staff/", {
      institution: inst, values: { name: "Nila Akter" }, number: "T-1",
      links: { membership: teacherMember.id },
    }); // prettier-ignore
    await call(page, "POST", "/api/v1/staff/advisors/", {
      year: year.id, unit: sixA.id, staff: profile.id,
    }); // prettier-ignore

    // The guardian joins on a phone too: alerts go to guardians with a login at submit time.
    const guardianContext = await browser.newContext({ ...PHONE });
    const guardian = await guardianContext.newPage();
    const guardianCsp = await trackCspViolations(guardian);
    await joinAndSignIn(guardian, org.slug, guardianEmail, org.name);
    await expect(guardian).toHaveURL(/\/en\/dashboard$/);
    // 4. On the phone: Today → take the register → Bo absent → submit.
    await teacher.reload();
    await teacher.goto(teacher.url().replace(/\/dashboard$/, "/attendance"));
    await expect(teacher.getByTestId("due-list")).toContainText("Six A");
    await noSeriousA11yIssues(teacher);
    await teacher.getByRole("button", { name: label(m, "attendance.take") }).click();
    const bo = teacher.getByRole("button", { name: /^Bo Karim: / });
    await expect(bo).toHaveAccessibleName(`Bo Karim: ${label(m, "attendance.status.present")}`);
    await bo.click();
    await expect(bo).toHaveAccessibleName(`Bo Karim: ${label(m, "attendance.status.absent")}`);
    await expect(teacher.getByTestId("register-counts")).toContainText(
      `${label(m, "attendance.status.absent")} 1`,
    );
    await noSeriousA11yIssues(teacher);
    await teacher.getByRole("button", { name: label(m, "attendance.submit") }).click();
    await expect(teacher.getByTestId("register-state")).toHaveText(
      label(m, "attendance.states.submitted"),
    );

    // 5. The guardian (joined before the register) gets the alert, sees the day, asks for leave.
    await expect
      .poll(
        async () =>
          (
            (await call(guardian, "GET", "/api/v1/notifications/")) as {
              items: { kind: string }[];
            }
          ).items.map((n) => n.kind),
        { timeout: 60_000 },
      )
      .toContain("attendance.absence");
    await guardian.goto(guardian.url().replace(/\/dashboard$/, "/portal"));
    await expect(guardian.getByTestId("portal-days")).toContainText(
      label(m, "attendance.status.absent"),
    );
    await expect(guardian.getByTestId("portal-percent")).toContainText("0.00%");
    await expect(guardian.getByText("Ana Rahman")).toHaveCount(0); // not her child
    await noSeriousA11yIssues(guardian);
    await guardian.getByRole("button", { name: label(m, "attendance.requestLeave") }).click();
    let dialog = guardian.getByRole("dialog");
    await dialog.getByLabel(label(m, "attendance.from")).fill(iso(1));
    await dialog.getByLabel(label(m, "attendance.to")).fill(iso(2));
    await dialog.getByLabel(label(m, "attendance.reason")).fill("Family wedding");
    await dialog.getByRole("button", { name: label(m, "attendance.send") }).click();
    await expect(dialog).toBeHidden();

    // 6. The class teacher approves the request.
    await teacher.goto(teacher.url().replace(/\/attendance.*$/, "/attendance"));
    await teacher.getByRole("tab", { name: label(m, "attendance.tabs.leave") }).click();
    const leaveList = teacher.getByTestId("leave-list");
    await expect(leaveList).toContainText("Bo Karim");
    await leaveList.getByRole("button", { name: label(m, "attendance.decide") }).click();
    dialog = teacher.getByRole("dialog");
    await dialog.getByRole("button", { name: label(m, "attendance.approve") }).click();
    await expect(leaveList).toContainText(label(m, "attendance.leaveStates.approved"));
    await noSeriousA11yIssues(teacher);

    // 7. The owner reads the daily report (a CSV download link too).
    await page.goto(page.url().replace(/\/[^/]+$/, "/attendance"));
    await page.getByRole("tab", { name: label(m, "attendance.tabs.reports") }).click();
    const report = page.getByTestId("daily-report");
    await expect(report).toContainText("Six A");
    await expect(report).toContainText(label(m, "attendance.states.submitted"));
    const csvLink = page.getByRole("link", { name: label(m, "attendance.csv") }).first();
    const href = (await csvLink.getAttribute("href"))!;
    const text = await page.evaluate(async (url) => (await fetch(url)).text(), href);
    expect(text).toContain("unit_name,state,marked,absent");
    await noSeriousA11yIssues(page);

    expect(await teacherCsp()).toEqual([]);
    expect(await guardianCsp()).toEqual([]);
    expect(await csp()).toEqual([]);
    await teacherContext.close();
    await guardianContext.close();
  });
});
