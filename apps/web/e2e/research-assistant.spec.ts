// The reference journey: log in, upload a document, wait for ingestion, ask
// the Research Assistant, approve a tool call, see a cited answer, open the trace.
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const EMAIL = "admin@example.com";
const PASSWORD = "demo-admin-password";

async function expectAccessible(page: Page) {
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations, JSON.stringify(results.violations, null, 2)).toEqual([]);
}

test("research assistant end to end", async ({ page }, testInfo) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Sign in to Agentic" })).toBeVisible();
  await expectAccessible(page);

  await page.getByLabel("Email").fill(EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();

  // Upload a document with a fact that only it contains, and wait for ingestion.
  // Letters only: long digit runs can look like card numbers to the PII guardrail.
  const marker = `Zephyr-${testInfo.project.name}-${Date.now().toString(36)}`;
  await page.getByRole("link", { name: "Documents" }).click();
  await page.getByLabel(/Upload a document/).setInputFiles({
    name: `${marker}.md`,
    mimeType: "text/markdown",
    buffer: Buffer.from(
      `# Project ${marker}\n\nProject ${marker} has a travel budget of 4200 EUR per quarter.\n`,
    ),
  });
  const row = page.getByRole("row", { name: new RegExp(marker) });
  await expect(row.getByText("ready")).toBeVisible({ timeout: 60_000 });
  await expectAccessible(page);

  // Ask the Research Assistant.
  await page.getByRole("link", { name: "Chat", exact: true }).click();
  await page.getByRole("button", { name: "New conversation", exact: true }).click();
  await page
    .getByRole("textbox", { name: "Message" })
    .fill(`What is the travel budget of project ${marker}?`);
  await page.getByRole("button", { name: "Send" }).click();

  // The retrieval tool runs, then the note saving tool waits for approval.
  await expect(page.getByRole("region", { name: "Tool call retrieve" })).toBeVisible();
  const approval = page.getByRole("region", { name: "Tool call save_note" });
  await expect(approval.getByText("This action needs your approval.")).toBeVisible();
  await approval.getByRole("button", { name: "Approve" }).click();

  // A cited answer appears.
  // Scoped to the rendered answer: collapsed tool results contain the text too.
  await expect(
    page
      .locator(".prose-chat")
      .getByText(/4200 EUR/)
      .first(),
  ).toBeVisible({
    timeout: 60_000,
  });
  await expect(page.getByRole("link", { name: "View trace" }).last()).toBeVisible();
  await expectAccessible(page);

  // The trace shows steps, tool calls, tokens and cost.
  await page.getByRole("link", { name: "View trace" }).last().click();
  await expect(page.getByRole("heading", { name: "Run trace" })).toBeVisible();
  await expect(page.getByRole("table", { name: "Steps" })).toBeVisible();
  await expect(page.getByText("retrieve").first()).toBeVisible();
  await expect(page.getByText("save_note").first()).toBeVisible();
  await expect(page.getByText(/Cost \$/)).toBeVisible();
  await expectAccessible(page);
});
