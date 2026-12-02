import { expect, test } from "@playwright/test";

test("shows the live API status through the development proxy", async ({ page }) => {
  const health = page.waitForResponse(
    (response) => new URL(response.url()).pathname === "/api/v1/health" && response.ok(),
  );
  await page.goto("/");
  expect(await (await health).json()).toEqual({ status: "ok" });
  await expect(page.getByRole("status")).toHaveText("Connected");
});

test("recovers from a failed connection on retry", async ({ page }) => {
  const route = "**/api/v1/health";
  await page.route(route, (request) => request.abort());
  await page.goto("/");
  await expect(page.getByRole("status")).toHaveText("Unavailable");
  await page.unroute(route);
  await page.getByRole("button", { name: "Check again" }).click();
  await expect(page.getByRole("status")).toHaveText("Connected");
});
