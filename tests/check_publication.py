"""Run the QGIS Plugins Website validator and security scanner on the release ZIP."""

import argparse
import json
import shutil
import subprocess
import sys
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch
from zipfile import ZipFile

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files import File
from django.core.validators import URLValidator

RULE_GROUPS = ("bandit", "secrets", "flake8", "file_analysis")
TOOL_BY_GROUP = {
    "Bandit Security Analysis": "bandit",
    "Secrets Detection": "detect-secrets",
    "Code Quality (Flake8)": "flake8",
}
SCAN_GROUPS = {*TOOL_BY_GROUP, "File Permissions", "Suspicious Files"}
SCAN_TOOLS = set(TOOL_BY_GROUP.values())
# The website defaults include these selectors, but the pinned Bandit does not
# implement them. Keep sending the complete defaults and surface these warnings.
BANDIT_REGISTRY_WARNINGS = {
    f"[extension_loader]\tWARNING\tUnknown test found in profile: {code}"
    for code in ("B111", "B320")
}


def check_package(archive: Path, validator: ModuleType) -> set[str]:
    """Use the website's validation with a synthetic HTTP response for links."""
    offline_session = SimpleNamespace(
        head=lambda *args, **kwargs: SimpleNamespace(status_code=200)
    )
    with (
        archive.open("rb") as stream,
        patch.object(validator, "_url_check_session", offline_session),
    ):
        metadata = dict(validator.validator(File(stream), is_new=True))

    for field in validator.PLUGIN_REQUIRED_METADATA:
        if not metadata[field]:
            raise ValueError(f"Empty metadata field {field}")
    check_url = URLValidator(schemes=["http", "https"])
    for field in ("tracker", "repository", "homepage"):
        try:
            check_url(metadata[field])
        except ValidationError as error:
            raise ValueError(f"Invalid HTTP(S) metadata URL in {field}") from error

    if (
        metadata["package_name"] != "runoff_model"
        or "multiple_parent_folders" in metadata
    ):
        raise ValueError("Expected a single runoff_model directory in the ZIP")
    if metadata["metadata_source"] != "metadata.txt" or metadata["icon_file"] is None:
        raise ValueError("Expected metadata.txt and its declared icon in the ZIP")

    with ZipFile(archive) as package:
        members = package.namelist()
    if len(set(members)) != len(members):
        raise ValueError("The ZIP contains duplicate paths")
    if any(
        part in ("", ".")
        for name in members
        for part in name.removesuffix("/").split("/")
    ):
        raise ValueError("The ZIP contains noncanonical paths")
    return {name for name in members if name.endswith(".py")}


def load_scanner(plugin_path: Path) -> tuple[ModuleType, list[SimpleNamespace]]:
    """Load the website's default rule data and stub its secrets-rule DB lookup."""
    data_directory = plugin_path / "management" / "commands" / "data"
    rules = []
    for category in RULE_GROUPS:
        data = json.loads(
            (data_directory / f"{category}_rules.json").read_text(encoding="utf-8")
        )
        if not any(rule["enabled"] for rule in data["rules"]):
            raise ValueError(f"No enabled default rules for {category}")
        rules.extend(
            SimpleNamespace(check_category=category, **rule) for rule in data["rules"]
        )

    models = ModuleType("plugins.models")
    secret_codes = [
        rule.check_code for rule in rules if rule.check_category == "secrets"
    ]
    secret_query = Mock()
    secret_query.values_list.return_value = secret_codes
    models.SecurityRule = SimpleNamespace(
        objects=Mock(**{"filter.return_value": secret_query})
    )
    with patch.dict(sys.modules, {"plugins.models": models}):
        scanner = import_module("plugins.security_scanner")
    return scanner, [rule for rule in rules if rule.enabled]


def check_tool_output(
    tool: str,
    result: subprocess.CompletedProcess[str],
    python_files: set[str],
    enabled_secrets: set[str],
    extracted_dir: Path,
) -> None:
    """Require complete tool results before trusting the scanner report."""
    allowed_statuses = (0,) if tool == "detect-secrets" else (0, 1)
    if result.returncode not in allowed_statuses:
        raise ValueError(f"exit status {result.returncode}: {result.stderr.strip()}")
    for line in result.stderr.splitlines():
        if line:
            if tool != "bandit" or line not in BANDIT_REGISTRY_WARNINGS:
                raise ValueError(line)
            print(f"Bandit registry warning: {line.split(': ', 1)[1]} is unavailable")

    data = json.loads(result.stdout)
    expected_paths = {str(extracted_dir / path) for path in python_files}
    if tool == "bandit":
        if data["errors"] or not isinstance(data["results"], list):
            raise ValueError(f"invalid or incomplete Bandit report: {data['errors']}")
        if set(data["metrics"]) - {"_totals"} != expected_paths:
            raise ValueError(
                "Bandit did not report metrics for every packaged Python file"
            )
        has_findings = bool(data["results"])
    elif tool == "flake8":
        if set(data) != expected_paths or not all(
            isinstance(items, list) for items in data.values()
        ):
            raise ValueError(
                "Flake8 did not report results for every packaged Python file"
            )
        has_findings = any(data.values())
    else:
        active_detectors = {plugin["name"] for plugin in data["plugins_used"]}
        if not isinstance(data["results"], dict) or active_detectors != enabled_secrets:
            raise ValueError(
                "detect-secrets did not report results with the default detectors"
            )
        return
    if (result.returncode == 1) != has_findings:
        raise ValueError("exit status does not agree with the JSON findings")


def check_security(
    archive: Path,
    scanner_module: ModuleType,
    rules: list[SimpleNamespace],
    python_files: set[str],
) -> None:
    scanner = scanner_module.PluginSecurityScanner(str(archive), enabled_rules=rules)
    enabled_secrets = {
        rule.check_code for rule in rules if rule.check_category == "secrets"
    }
    completed = set()
    failed_tools = set()
    errors = []
    run = subprocess.run

    with TemporaryDirectory() as working_directory:

        def run_tool(
            command: list[str], **kwargs: Any
        ) -> subprocess.CompletedProcess[str]:
            tool = command[0]
            kwargs.setdefault("cwd", working_directory)
            if not kwargs.get("capture_output"):
                kwargs["stderr"] = subprocess.PIPE
            try:
                if tool not in SCAN_TOOLS or tool in completed:
                    raise ValueError("unexpected scanner command or fallback")
                result = run(command, **kwargs)
                check_tool_output(
                    tool,
                    result,
                    python_files,
                    enabled_secrets,
                    Path(scanner.extracted_dir),
                )
                completed.add(tool)
                return result
            except Exception as error:
                # The website scanner catches tool failures. Preserve them here
                # so they cannot be reported as successful preflight checks.
                failed_tools.add(tool)
                errors.append(f"{tool}: {error}")
                raise

        try:
            with patch.object(scanner_module.subprocess, "run", run_tool):
                report = scanner.scan()
        finally:
            if scanner.extracted_dir is not None:
                shutil.rmtree(scanner.extracted_dir)

    if completed != SCAN_TOOLS:
        errors.append(
            f"Missing successful tool reports: {', '.join(sorted(SCAN_TOOLS - completed))}"
        )
    checks = report["checks"]
    if (
        len(checks) != len(SCAN_GROUPS)
        or {check["name"] for check in checks} != SCAN_GROUPS
    ):
        errors.append("Expected all five website security scanner checks")
    if report["config_files"]:
        errors.append(
            f"Packaged scanner overrides: {', '.join(report['config_files'])}"
        )

    for check in checks:
        name = check["name"]
        tool = TOOL_BY_GROUP.get(name)
        if check["passed"] is not True or check["issues_found"] or check["details"]:
            errors.append(f"{name} failed ({check['issues_found']} findings)")
            for detail in check["details"]:
                location = (
                    f"{detail.get('file', 'unknown file')}:{detail.get('line', 0)}"
                )
                code = (
                    detail.get("type")
                    or detail.get("code")
                    or detail.get("rule_code", "")
                )
                errors.append(f"  {location} {code} {detail['message']}")
        elif tool is None or tool in completed - failed_tools:
            print(f"Passed {name}")
    if errors:
        raise ValueError("\n".join(errors))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="the exact plugin ZIP to validate")
    parser.add_argument(
        "--validator",
        type=Path,
        required=True,
        help="checkout of the QGIS Plugins Website",
    )
    args = parser.parse_args()

    app_path = args.validator.resolve() / "qgis-app"
    plugin_path = app_path / "plugins"
    if not (plugin_path / "validator.py").is_file():
        parser.exit(1, f"QGIS Plugins Website checkout missing at {args.validator}\n")
    settings.configure(USE_I18N=False)
    # Import the upstream modules without bootstrapping the Celery web app.
    plugins = ModuleType("plugins")
    plugins.__path__ = [str(plugin_path)]
    try:
        with patch.dict(sys.modules, {"plugins": plugins}):
            website_validator = import_module("plugins.validator")
            archive = args.archive.resolve()
            python_files = check_package(archive, website_validator)
            print(
                "Passed QGIS website metadata and ZIP validation (offline URL format checks)"
            )
            scanner, rules = load_scanner(plugin_path)
            check_security(archive, scanner, rules, python_files)
    except (ImportError, OSError, ValueError, ValidationError) as error:
        parser.exit(1, f"QGIS publication preflight failed: {error}\n")


if __name__ == "__main__":
    main()
