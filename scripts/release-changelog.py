import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from overlays import PROJECTS

LABELS = {"fex": "FEXCore", "dxvk": "DXVK", "vkd3d": "VKD3D-Proton"}


def component(body, name):
    match = re.search(r"^### " + re.escape(LABELS[name]) + r"\s*$\n(.*?)(?=^### |\Z)", body, re.M | re.S)
    section = match[1] if match else ""
    project = re.escape(PROJECTS[name][0])
    revision = re.search(r"^[-*] Source: .*?\(https://github\.com/" + project +
                         r"/commit/([a-f0-9]{40})\)", section, re.M)
    overlays = [line for line in section.splitlines()
                if re.match(r"^- (PR |Patch |Clean upstream )", line)]
    return (revision[1] if revision else None), overlays


def overlay_hashes(plan):
    return {name: hashlib.sha256(json.dumps(
        {"prs": [{k: v for k, v in pr.items() if k != "title"} for pr in stack["prs"]],
         "patches": stack["patches"]}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        for name, stack in plan.items()}


def prior_hashes(body):
    match = re.search(r"^<!-- Overlay inputs: (\{[^\n]+\}) -->$", body, re.M)
    return json.loads(match[1]) if match else {}


def api(*args):
    return json.loads(subprocess.check_output(["gh", "api", *args], text=True))


def upstream_changes(name, old, new):
    if old is None:
        return "No previous upstream revision available."
    if old == new:
        return "Unchanged since previous build."
    project = PROJECTS[name][0]
    compare = f"https://github.com/{project}/compare/{old}...{new}"
    link = f"[\x60{old[:7]}\x60 → \x60{new[:7]}\x60]({compare})"
    try:
        comparison = api(f"repos/{project}/compare/{old}...{new}?per_page=1")
        status = comparison["status"]
        if status != "ahead":
            return f"Upstream history changed: {link} ({status})."
        count = comparison["total_commits"]
        if not isinstance(count, int) or count < 1:
            raise ValueError("invalid upstream commit count")
        return f"Updated since previous build: {link} ({count} commit{'s' if count != 1 else ''})."
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError):
        return f"Updated since previous build: {link}."


def changelog(previous, current, plan):
    old_hashes = prior_hashes(previous)
    hashes = overlay_hashes(plan)
    summaries = {}
    for name, label in LABELS.items():
        old, old_overlays = component(previous, name)
        new, new_overlays = component(current, name)
        if new is None:
            raise ValueError(f"{label}: missing current upstream revision")
        summary = upstream_changes(name, old, new)
        if old == new:
            if name not in old_hashes and not any(line.startswith("- Clean upstream ") for line in new_overlays):
                summary = "Upstream unchanged since previous build."
        if old is not None and (old_overlays != new_overlays or
                                name in old_hashes and old_hashes[name] != hashes[name]):
            if old == new:
                summary = "Upstream unchanged; custom PRs or patches changed."
            else:
                summary += " Custom PRs or patches changed."
        summaries[label] = summary

    lines = []
    label = None
    for line in current.splitlines():
        if line.startswith("### "):
            label = line[4:]
        lines.append(line)
        if line.startswith("- Upstream commit:") and label in summaries:
            lines.append("- " + summaries.pop(label))
    if summaries:
        raise ValueError("missing component section in release notes")
    return "\n".join(lines).rstrip() + "\n\n<!-- Overlay inputs: " + json.dumps(hashes, separators=(",", ":")) + " -->\n"



if __name__ == "__main__":
    notes = Path(sys.argv[1])
    previous_id = os.environ["PREVIOUS_RELEASE_ID"]
    previous = api(f"repos/{os.environ['GITHUB_REPOSITORY']}/releases/{previous_id}").get("body") or "" if previous_id != "0" else ""
    current = notes.read_text(encoding="utf-8")
    plan = json.loads(os.environ["WCP_OVERLAYS_JSON"])
    notes.write_text(changelog(previous, current, plan), encoding="utf-8")
