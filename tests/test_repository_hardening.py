import re
import tomllib
import unittest
from pathlib import Path
from typing import Any

import yaml
from packaging.requirements import Requirement
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[1]
PINNED_USE_RE = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")


def locked_requirements(text: str) -> list[str]:
    """Validate each logical pip requirement, not a global count of hash lines."""
    requirements = []
    pending = ""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        continued = line.endswith("\\")
        pending += " " + (line[:-1].strip() if continued else line)
        if continued:
            continue
        entry, pending = pending.strip(), ""
        if entry == "-r action-py311-linux-x86_64.txt":
            continue  # The included runtime lock is validated separately.
        if not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.-]*==[A-Za-z0-9][A-Za-z0-9.!+_-]*"
            r"(?:\s+--hash=sha256:[0-9a-f]{64})+",
            entry,
        ):
            raise ValueError(f"Requirement must be exactly pinned with SHA-256 hashes: {entry}")
        requirements.append(entry)
    if pending or not requirements:
        raise ValueError("Incomplete or empty dependency lock")
    return requirements


def nested_uses(value: Any) -> list[str]:
    if isinstance(value, dict):
        values = []
        for key, item in value.items():
            if key == "uses" and isinstance(item, str):
                values.append(item)
            values.extend(nested_uses(item))
        return values
    if isinstance(value, list):
        values = []
        for item in value:
            values.extend(nested_uses(item))
        return values
    return []


class RepositoryHardeningTests(unittest.TestCase):
    def test_distribution_and_cli_names_are_explicit(self):
        pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(pyproject["project"]["name"], "omniflow-ci")
        self.assertEqual(pyproject["project"]["scripts"]["omniflow"], "omniflow.cli:main")

    def test_all_first_party_workflow_actions_are_pinned_by_sha(self):
        workflow_paths = sorted((ROOT / ".github/workflows").glob("*.yml"))
        workflow_paths.extend(sorted((ROOT / ".github/workflow-examples").glob("*.yml")))
        for path in workflow_paths:
            payload = yaml.safe_load(path.read_text(encoding="utf-8"))
            for use in nested_uses(payload):
                if use == "exploreomni/OmniFlow@<pinned-commit-sha>":
                    continue
                if use.startswith("./"):
                    continue
                self.assertRegex(use, PINNED_USE_RE, msg=f"Unpinned action in {path}: {use}")

    def test_composite_action_does_not_interpolate_inputs_inside_shell_scripts(self):
        action = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
        scripts = [step.get("run", "") for step in action["runs"]["steps"]]
        self.assertFalse(any("${{ inputs." in script for script in scripts))
        self.assertTrue(any("--skip-reason" in script for script in scripts))
        self.assertTrue(any("omniflow route --auto" in script for script in scripts))
        self.assertTrue(any("omniflow repair ai --auto" in script for script in scripts))
        self.assertTrue(any("omniflow dbt sync --auto" in script for script in scripts))

    def test_example_workflow_uses_trusted_history_and_uploads_only_public_evidence(self):
        text = (ROOT / ".github/workflow-examples/omniflow.yml").read_text(encoding="utf-8")
        self.assertIn("fetch-depth: 0", text)
        self.assertIn("persist-credentials: false", text)
        self.assertIn("timeout-minutes: 30", text)
        self.assertIn("cancel-in-progress: true", text)
        self.assertIn("pull_request_target:", text)
        self.assertIn("actions: read", text)
        self.assertIn("security-events: write", text)
        self.assertNotIn("ref: ${{ github.event.pull_request.head", text)
        self.assertIn("Route fork pull request without Omni secret", text)
        self.assertNotIn("skip-reason: Fork pull requests", text)
        self.assertIn("omni-api-key: ${{ secrets.OMNI_API_KEY }}", text)
        self.assertNotIn("env:\n          OMNI_API_KEY:", text)
        self.assertIn("python -I -m omniflow.github.report_publisher", text)
        publisher = (ROOT / "src/omniflow/github/report_publisher.py").read_text(encoding="utf-8")
        self.assertIn('get("login") == "github-actions[bot]"', publisher)
        self.assertIn('get("type") == "Bot"', publisher)
        self.assertIn("OMNIFLOW_REPORT_DIR: .omniflow", text)
        self.assertIn("${{ env.OMNIFLOW_REPORT_DIR }}/public/report.json", text)
        self.assertIn("vars.OMNIFLOW_UPLOAD_SARIF == 'true'", text)
        self.assertIn("continue-on-error: true", text)
        self.assertNotIn(".omniflow/restricted/", text)

    def test_every_checkout_disables_persisted_credentials(self):
        paths = sorted((ROOT / ".github/workflows").glob("*.yml"))
        paths.extend(sorted((ROOT / ".github/workflow-examples").glob("*.yml")))
        for path in paths:
            payload = yaml.safe_load(path.read_text(encoding="utf-8"))
            for job in payload.get("jobs", {}).values():
                for step in job.get("steps", []):
                    if str(step.get("uses", "")).startswith("actions/checkout@"):
                        self.assertFalse(step.get("with", {}).get("persist-credentials"), msg=str(path))

    def test_legacy_package_and_packaging_shims_are_absent(self):
        self.assertFalse((ROOT / "setup.py").exists())
        self.assertFalse((ROOT / "setup.cfg").exists())
        self.assertFalse((ROOT / "src/omni_content_validator").exists())
        tracked_text = "\n".join(
            path.read_text(encoding="utf-8", errors="ignore")
            for path in ROOT.rglob("*")
            if path.is_file()
            and ".git" not in path.parts
            and "tests" not in path.parts
            and "build" not in path.parts
            and "dist" not in path.parts
            and "egg-info" not in path.as_posix()
        )
        self.assertNotIn("omni-content-validator", tracked_text)
        self.assertNotIn(".omni-content-validator.yml", tracked_text)

    def test_release_is_audited_and_has_explicit_repository_context(self):
        text = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", text)
        self.assertIn("--require-hashes --only-binary=:all:", text)
        self.assertIn("requirements/release-py311-linux-x86_64.txt", text)
        self.assertIn("scripts/verify_release_candidate.py", text)
        self.assertIn("release-evidence.json", text)
        self.assertIn("--prerelease", text)
        self.assertIn("name: Signed release preflight", text)
        self.assertIn("github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main'", text)
        self.assertIn("name: omniflow-signed-release-preflight-${{ github.sha }}", text)
        self.assertIn("if: startsWith(github.ref, 'refs/tags/v')", text)
        self.assertIn("name: github-release", text)
        self.assertIn("GH_REPO: ${{ github.repository }}", text)
        self.assertNotIn("publish-pypi", text)
        self.assertNotIn("gh-action-pypi-publish", text)

    def test_sbom_generation_cannot_publish_release_assets(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))
        build = workflow["jobs"]["build"]
        self.assertEqual(build["permissions"]["contents"], "read")
        sbom = next(step for step in build["steps"] if step.get("uses", "").startswith("anchore/sbom-action@"))
        self.assertIs(sbom["with"].get("upload-release-assets"), False)
        self.assertEqual(sbom["with"]["output-file"], "dist/omniflow.spdx.json")
        publish = workflow["jobs"]["publish-github"]
        self.assertEqual(publish["if"], "startsWith(github.ref, 'refs/tags/v')")
        self.assertEqual(publish["environment"]["name"], "github-release")
        self.assertEqual(publish["permissions"]["contents"], "write")

    def test_build_and_ci_use_patched_setuptools(self):
        pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        requirements = [Requirement(value) for value in pyproject["build-system"]["requires"]]
        setuptools = next(value for value in requirements if value.name == "setuptools")
        lock = (ROOT / "requirements/action-py311-linux-x86_64.txt").read_text(encoding="utf-8")
        locked = next(entry for entry in locked_requirements(lock) if entry.startswith("setuptools=="))
        pin = Requirement(locked.split(" --hash=", 1)[0])
        locked_version = Version(next(iter(pin.specifier)).version)
        security_floor = Version("84.1.0")
        self.assertGreaterEqual(locked_version, security_floor)
        self.assertIsNone(setuptools.url)
        self.assertIsNone(setuptools.marker)
        self.assertFalse(setuptools.extras)
        # Keep the patched floor even for non-locked builds and restrict the approved major.
        self.assertEqual(
            {(bound.operator, Version(bound.version)) for bound in setuptools.specifier},
            {(">=", security_floor), ("<", Version(str(locked_version.major + 1)))},
        )
        self.assertIn(locked_version, setuptools.specifier)
        self.assertNotIn(Version("84.0.0"), setuptools.specifier)

        for relative in (
            ".github/workflows/dependency-scan.yml",
            ".github/workflows/test.yml",
            "README.md",
            "CONTRIBUTING.md",
            "docs/TESTING.md",
        ):
            text = (ROOT / relative).read_text(encoding="utf-8")
            bootstrap = re.findall(r"setuptools[^\s\"']*", text)
            self.assertTrue(bootstrap, msg=relative)
            for value in bootstrap:
                self.assertEqual(Requirement(value), pin, msg=f"Bootstrap differs from hash lock: {relative}")

    def test_project_dependency_floor_covers_non_locked_urllib3_installs(self):
        pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        requirements = [Requirement(value) for value in pyproject["project"]["dependencies"]]
        urllib3 = next(value for value in requirements if value.name == "urllib3")
        self.assertNotIn(Version("2.8.0"), urllib3.specifier)
        self.assertIn(Version("2.8.1"), urllib3.specifier)
        self.assertEqual(urllib3, Requirement("urllib3>=2.8.1,<3"))
        lock = (ROOT / "requirements/action-py311-linux-x86_64.txt").read_text(encoding="utf-8")
        locked = next(entry for entry in locked_requirements(lock) if entry.startswith("urllib3=="))
        pin = Requirement(locked.split(" --hash=", 1)[0])
        self.assertIn(Version(next(iter(pin.specifier)).version), urllib3.specifier)

    def test_dependency_scan_audits_runtime_and_release_locks(self):
        text = (ROOT / ".github/workflows/dependency-scan.yml").read_text(encoding="utf-8")
        for relative in ("requirements/action-py311-linux-x86_64.txt", "requirements/release-py311-linux-x86_64.txt"):
            self.assertIn(f"python -m pip_audit --requirement {relative}", text)

    def test_action_install_is_hash_locked_and_token_is_runtime_only(self):
        action = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
        self.assertNotIn("version", action["inputs"])
        self.assertIn("omni-api-key", action["inputs"])
        self.assertIn("repair-api-key", action["inputs"])
        self.assertIn("sync-api-key", action["inputs"])
        self.assertEqual(action["inputs"]["mode"]["default"], "validate")
        install = next(step for step in action["runs"]["steps"] if step["name"] == "Install OmniFlow")
        route = next(step for step in action["runs"]["steps"] if step["name"] == "Route OmniFlow run")
        run = next(step for step in action["runs"]["steps"] if step["name"] == "Run OmniFlow")
        repair = next(step for step in action["runs"]["steps"] if step["name"] == "Run OmniFlow AI repair")
        sync = next(step for step in action["runs"]["steps"] if step["name"] == "Synchronize dbt metadata into Omni")
        self.assertIn("--require-hashes", install["run"])
        self.assertIn("--only-binary=:all:", install["run"])
        self.assertIn("--no-deps --no-build-isolation", install["run"])
        self.assertIn("PIP_NO_INDEX=1", install["run"])
        self.assertNotIn("OMNI_API_KEY", install.get("env", {}))
        self.assertNotIn("OMNI_API_KEY", route.get("env", {}))
        self.assertIn("steps.route.outputs.should_run == 'true'", run["if"])
        self.assertEqual(run["env"]["OMNI_API_KEY"], "${{ inputs['omni-api-key'] }}")
        self.assertNotIn("OMNI_API_KEY", repair["env"])
        self.assertEqual(
            repair["env"]["OMNIFLOW_REPAIR_API_KEY"],
            "${{ inputs['repair-api-key'] }}",
        )
        self.assertNotIn("OMNIFLOW_REPAIR_API_KEY", install.get("env", {}))
        self.assertNotIn("OMNI_API_KEY", sync["env"])
        self.assertNotIn("OMNIFLOW_REPAIR_API_KEY", sync["env"])
        self.assertEqual(
            sync["env"]["OMNIFLOW_SYNC_API_KEY"],
            "${{ inputs['sync-api-key'] }}",
        )
        self.assertNotIn("OMNIFLOW_SYNC_API_KEY", install.get("env", {}))
        self.assertNotIn("omniflow-ci==", (ROOT / "action.yml").read_text(encoding="utf-8"))

    def test_ai_repair_workflow_is_manual_protected_and_same_repository_only(self):
        text = (ROOT / ".github/workflow-examples/omniflow-ai-repair.yml").read_text(encoding="utf-8")
        self.assertIn("pull_request_target:", text)
        self.assertIn("types: [labeled]", text)
        self.assertIn("github.event.label.name == 'omniflow-ai-repair'", text)
        self.assertIn("head.repo.full_name == github.repository", text)
        self.assertIn("environment: omniflow-ai-repair", text)
        self.assertIn("cancel-in-progress: false", text)
        self.assertIn("persist-credentials: false", text)
        self.assertNotIn("ref: ${{ github.event.pull_request.head", text)
        self.assertIn("mode: repair", text)
        self.assertIn("repair-api-key: ${{ secrets.OMNIFLOW_REPAIR_API_KEY }}", text)
        self.assertNotIn("OMNI_API_KEY", text)
        self.assertNotIn(".omniflow/restricted/", text)

    def test_dbt_sync_workflow_is_post_deployment_protected_and_loop_bounded(self):
        text = (ROOT / ".github/workflow-examples/omniflow-dbt-sync.yml").read_text(encoding="utf-8")
        self.assertIn("branches: [main]", text)
        self.assertIn("workflow_dispatch:", text)
        self.assertIn("environment: omniflow-production", text)
        self.assertIn("Deploy dbt to production", text)
        self.assertLess(text.index("Deploy dbt to production"), text.index("Synchronize dbt metadata into Omni"))
        self.assertIn("mode: dbt-sync", text)
        self.assertIn("sync-api-key: ${{ secrets.OMNIFLOW_SYNC_API_KEY }}", text)
        self.assertIn("models/**", text)
        self.assertNotIn("omni/**", text)
        self.assertIn("persist-credentials: false", text)
        self.assertIn("OMNIFLOW_REPORT_DIR: .omniflow", text)
        self.assertIn("${{ env.OMNIFLOW_REPORT_DIR }}/public/dbt-sync.json", text)
        self.assertNotIn(".omniflow/restricted/", text)

    def test_action_and_release_locks_pin_every_requirement_with_sha256(self):
        for relative in (
            "requirements/action-py311-linux-x86_64.txt",
            "requirements/release-py311-linux-x86_64.txt",
        ):
            text = (ROOT / relative).read_text(encoding="utf-8")
            self.assertTrue(locked_requirements(text), msg=relative)

    def test_lock_accepts_multiple_hashes_but_never_masks_an_unhashed_requirement(self):
        hashed = f"one==1.0 --hash=sha256:{'a' * 64} --hash=sha256:{'b' * 64}"
        self.assertEqual(len(locked_requirements(hashed)), 1)
        for invalid in (f"{hashed}\ntwo==2.0", "one>=1.0", "one==1.0 --hash=sha256:invalid"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                locked_requirements(invalid)

    def test_security_critical_files_have_codeowners(self):
        text = (ROOT / ".github/CODEOWNERS").read_text(encoding="utf-8")
        for path in ("/.github/", "/action.yml", "/requirements/", "/pyproject.toml", "/SECURITY.md"):
            self.assertIn(path, text)

    def test_actions_security_scanner_is_enabled(self):
        text = (ROOT / ".github/workflows/actions-security.yml").read_text(encoding="utf-8")
        self.assertIn("zizmorcore/zizmor-action@", text)
        self.assertIn("version: 1.29.0", text)
        self.assertIn("advanced-security: false", text)

    def test_codeql_init_and_analyze_use_the_same_revision(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/sast.yml").read_text(encoding="utf-8"))
        actions = dict(use.split("@", 1) for use in nested_uses(workflow["jobs"]["codeql"]))
        self.assertEqual(actions["github/codeql-action/init"], actions["github/codeql-action/analyze"])

    def test_simulator_uses_deterministic_base_branch(self):
        text = (ROOT / "scripts/simulate_alpha.py").read_text(encoding="utf-8")
        self.assertIn('["git", "init", "-q", "--initial-branch=main"]', text)


if __name__ == "__main__":
    unittest.main()
