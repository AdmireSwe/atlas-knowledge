"""Run required pytest selections and fail for skipped or expected-failure cases."""

import sys

import pytest


class RequiredTests:
    def __init__(self) -> None:
        self.incomplete: set[str] = set()

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.skipped:
            self.incomplete.add(report.nodeid)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.skipped or hasattr(report, "wasxfail"):
            self.incomplete.add(report.nodeid)


def main() -> int:
    guard = RequiredTests()
    status = pytest.main(["-ra", *sys.argv[1:]], plugins=[guard])
    if guard.incomplete:
        print("Required cases skipped or marked xfail:", file=sys.stderr)
        for node in sorted(guard.incomplete):
            print(node, file=sys.stderr)
        return 1
    return status


if __name__ == "__main__":
    sys.exit(main())
