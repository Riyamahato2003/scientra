import { expect, test } from "@playwright/test";

test("empty run state does not substitute researcher data", async ({ page }) => {
  await page.goto("/showcase");
  await expect(page.getByText("Awaiting an executed research run")).toBeVisible();
  await expect(page.getByText("No verified research artifacts loaded.")).toBeVisible();
  await expect(page.getByText("No authorized replay artifact is available.")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Gouranga Maharana" })).toHaveCount(0);
});

test("showcase does not substitute a legacy researcher when no replay artifact is configured", async ({ page }) => {
  await page.goto("/showcase");
  await expect(page.getByText("No authorized replay artifact is available.")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Gouranga Maharana" })).toHaveCount(0);
  await expect(page.getByRole("status")).toHaveCount(0);
});

test("local workspace distinguishes replay from live data", async ({ page }) => {
  await page.goto("/showcase");
  await expect(page.getByText("Local · replay only")).toBeVisible();
  await expect(page.getByRole("button", { name: "Opportunities", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Market intelligence", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Documented market coverage" })).toBeVisible();
  await page.getByRole("button", { name: "Compliance", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Compliance comparison · synthetic fixture" })).toBeVisible();
});
