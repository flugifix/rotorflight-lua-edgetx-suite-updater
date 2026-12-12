"""Every build workflow tests the code and starts the program it built, on every platform.

The workflows are read as text (no YAML library is needed): each job that runs PyInstaller must
run the unit tests and start the built program with --version on all six legs, after the build
and before anything is packaged or uploaded.

Run from the repository root: python -m unittest discover -s tests
"""

import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WORKFLOWS = os.path.join(HERE, "..", ".github", "workflows")
BUILD_WORKFLOWS = ("pr.yml", "push.yml", "release.yml", "snapshot.yml")

TESTS_STEP = "Run tests"
START_STEP = "Check the built updater starts and reports its version"

JOBS_RE = re.compile(r"^jobs:[ \t]*$", re.MULTILINE)
JOB_RE =re.compile(r"^  ([A-Za-z0-9_-]+):\s*$", re.MULTILINE)
STEP_RE = re.compile(r"^      - name: (.+?)\s*$", re.MULTILINE)


def read_workflow(name):
    with open(os.path.join(WORKFLOWS, name), "r", encoding="utf-8") as f:
        return f.read()


def jobs(text):
    """{job id: job text} for the jobs under the top-level `jobs:` key."""
    body = text[JOBS_RE.search(text).end():]
    marks = list(JOB_RE.finditer(body))
    return {
        m.group(1): body[m.start():marks[i + 1].start() if i + 1 < len(marks) else len(body)]
        for i, m in enumerate(marks)
    }


def steps(job_text):
    """[(step name, step text)] in the order they run."""
    marks = list(STEP_RE.finditer(job_text))
    return [
        (m.group(1), job_text[m.start():marks[i + 1].start() if i + 1 < len(marks) else len(job_text)])
        for i, m in enumerate(marks)
    ]


def build_jobs(name):
    found = {job: steps(text) for job, text in jobs(read_workflow(name)).items() if "PyInstaller" in text}
    if not found:
        raise AssertionError(f"{name}: no job runs PyInstaller")
    return found


class BuildWorkflowTests(unittest.TestCase):
    def each_build_job(self):
        for name in BUILD_WORKFLOWS:
            for job, job_steps in build_jobs(name).items():
                yield f"{name}:{job}", job_steps

    def test_the_matrix_has_all_six_legs(self):
        for name in BUILD_WORKFLOWS:
            text = read_workflow(name)
            for runner in ("windows-latest", "macos-15-intel", "macos-15", "ubuntu-latest", "ubuntu-24.04-arm"):
                with self.subTest(workflow=name, runner=runner):
                    self.assertRegex(text, rf"runner: {re.escape(runner)}\n")
            with self.subTest(workflow=name, leg="windows-x86"):
                self.assertIn("py_arch: x86", text)

    def test_tests_and_start_check_run_on_every_leg(self):
        for where, job_steps in self.each_build_job():
            by_name = dict(job_steps)
            for step in (TESTS_STEP, START_STEP):
                with self.subTest(job=where, step=step):
                    self.assertIn(step, by_name)
                    # An `if:` here is what limited both steps to Linux before.
                    self.assertNotRegex(by_name[step], r"\n\s+if:")

    def test_tests_step_runs_the_whole_suite(self):
        for where, job_steps in self.each_build_job():
            with self.subTest(job=where):
                self.assertIn("python -m unittest discover -s tests", dict(job_steps)[TESTS_STEP])

    def test_start_check_runs_the_binary_each_package_ships(self):
        for where, job_steps in self.each_build_job():
            step = dict(job_steps)[START_STEP]
            with self.subTest(job=where):
                self.assertIn("--version", step)
                self.assertIn('test "${REPORTED}" = "${GIT_VER}"', step)
                self.assertIn("rotorflight-lua-edgetx-suite-updater", step)
                self.assertIn(".exe", step)
                self.assertIn(".app/Contents/MacOS/", step)
                # A Windows pipe can carry a carriage return after the version.
                self.assertIn("tr -d '\\r'", step)
                # A windowed build that fails at start waits on its error dialog.
                self.assertRegex(step, r"\n\s+timeout-minutes: \d+\n")

    def test_checks_sit_between_build_and_packaging(self):
        for where, job_steps in self.each_build_job():
            names = [n for n, _ in job_steps]
            with self.subTest(job=where):
                builds = [i for i, n in enumerate(names) if n.startswith("Build updater")]
                shipping = [i for i, n in enumerate(names) if n.startswith(("Package updater", "Upload"))]
                self.assertTrue(builds and shipping, names)
                for step in (TESTS_STEP, START_STEP):
                    i = names.index(step)
                    self.assertGreater(i, max(builds), f"{step} runs before the build")
                    self.assertLess(i, min(shipping), f"{step} runs after packaging starts")


if __name__ == "__main__":
    unittest.main()
