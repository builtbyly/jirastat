"""The repository may move to a company org, so it must carry no real site or field IDs."""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ATLASSIAN_HOST = re.compile(r"[\w.-]+\.atlassian\.net")
NUMBERED_CUSTOM_FIELD = re.compile(r"customfield_\d+")
ALLOWED_HOSTS = {"example.atlassian.net"}


def violations(text: str) -> list[str]:
    hosts = [h for h in ATLASSIAN_HOST.findall(text) if h.lower() not in ALLOWED_HOSTS]
    return hosts + NUMBERED_CUSTOM_FIELD.findall(text)


def repository_files() -> list[Path]:
    listed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    return [ROOT / name for name in listed if (ROOT / name).is_file()]


def test_scanner_flags_real_hosts_and_numbered_custom_fields():
    host, field = "acme" + ".atlassian.net", "customfield_" + "10010"

    assert violations(f"site = https://{host}/, team = {field}") == [host, field]
    assert violations("https://example.atlassian.net and customfield_NNNNN") == []


def test_repository_holds_no_company_specific_values():
    found = {}
    for path in repository_files():
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if hits := violations(text):
            found[str(path.relative_to(ROOT))] = hits

    assert found == {}
