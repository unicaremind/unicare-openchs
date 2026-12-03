import { expect, test } from "@playwright/test";

test("browser submits to the real Python engine and shows bound trace evidence", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("DIP · 3.0", { exact: true })).toBeVisible();
  await page.getByLabel("主要诊断编码", { exact: false }).fill("A09.0");
  const responsePromise = page.waitForResponse("**/api/group");
  await page.getByRole("button", { name: "开始研究分组" }).click();
  const response = await responsePromise;
  expect(response.status()).toBe(200);
  const result = await response.json();
  expect(result.execution_mode).toBe("research");
  expect(result.group).toBe("synthetic-group");
  expect(result.trace.length).toBeGreaterThan(0);
  await expect(page.getByRole("heading", { name: "synthetic-group", exact: true })).toBeVisible();
  await page.evaluate(() => window.scrollTo({ top: 0, behavior: "instant" }));
  await page.screenshot({ path: "test-results/workbench-desktop.png", fullPage: true });
  await page.getByRole("tab", { name: "执行路径" }).click();
  await page.locator(".trace-event summary").first().click();
  await expect(page.locator(".source-hash").first()).toBeVisible();
  await page.evaluate(() => window.scrollTo({ top: 0, behavior: "instant" }));
  await page.screenshot({ path: "test-results/workbench-trace.png", fullPage: true });
  await page.getByLabel("年龄（周岁）", { exact: true }).fill("12");
  await expect(page.getByRole("heading", { name: "等待病例分组" })).toBeVisible();
});

test("mobile layout and backend outage remain usable without fabricated results", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route("**/api/package", route => route.fulfill({
    status: 503, contentType: "application/json", body: JSON.stringify({ error: "offline" }),
  }));
  await page.goto("/");
  await expect(page.getByRole("alert").filter({ hasText: "无法读取规则包" })).toBeVisible();
  await expect(page.getByRole("button", { name: "开始研究分组" })).toBeDisabled();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: "test-results/workbench-mobile.png", fullPage: true });
});
