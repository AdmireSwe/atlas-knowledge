import type { FullConfig, Reporter, Suite } from "@playwright/test/reporter";

export default class RequiredJourneys implements Reporter {
  private suite?: Suite;

  onBegin(_config: FullConfig, suite: Suite) {
    this.suite = suite;
  }

  async onEnd() {
    const unverified = this.suite
      ?.allTests()
      .filter(
        (test) =>
          test.expectedStatus !== "passed" ||
          !test.results.some((result) => result.status === "passed"),
      );
    if (!this.suite?.allTests().length || unverified?.length) {
      console.error(
        "Required workspace journeys did not pass:",
        unverified?.map((t) => t.title),
      );
      return { status: "failed" as const };
    }
  }
}
