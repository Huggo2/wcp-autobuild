#!/usr/bin/env python3
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

root = Path(__file__).resolve().parent.parent
repo = os.environ["GITHUB_REPOSITORY"]
release_rows = subprocess.check_output([
    "gh", "api", f"repos/{repo}/releases?per_page=100", "--paginate", "--jq", ".[] | @json"
], text=True)
releases = [json.loads(row) for row in release_rows.splitlines()]
nightlies = [r for r in releases if not r["draft"] and not r["prerelease"]
             and re.fullmatch(r"nightly-[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]+", r["tag_name"])]


def published_at(r):
    return dt.datetime.strptime(r["published_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)


def output(**values):
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        for name, value in values.items():
            out.write(f"{name}={value}\n")


def previous_fingerprint(body):
    body = body or ""
    lines = re.findall(r"(?mi)^[^\r\n]*Build inputs\b[^\r\n]*", body)
    if not lines:
        return ""
    values = re.findall(r"Build inputs: `([0-9a-f]{64})`", body)
    if len(lines) != 1 or len(values) != 1:
        raise SystemExit("Previous nightly has no unique valid build input fingerprint")
    return values[0]


last = max(nightlies, key=lambda r: (published_at(r), r["id"]), default=None)
scheduled = os.environ["GITHUB_EVENT_NAME"] == "schedule"
previous = ""
if last:
    next_build = published_at(last) + dt.timedelta(hours=6)
    if scheduled and dt.datetime.now(dt.timezone.utc) < next_build:
        print(f"Last release: {last['published_at']}. Skipping until {next_build:%Y-%m-%dT%H:%M:%SZ}.")
        output(should_build="false")
        raise SystemExit(0)
    previous = previous_fingerprint(last.get("body") or "")

refs = {}
for name, project, branch in (("fex", "FEX-Emu/FEX", "main"), ("dxvk", "doitsujin/dxvk", "master"),
                              ("vkd3d", "HansKristian-Work/vkd3d-proton", "master")):
    ref = f"refs/heads/{branch}"
    line = subprocess.check_output(["git", "ls-remote", "--exit-code", f"https://github.com/{project}.git", ref], text=True).strip()
    if not (match := re.fullmatch(rf"([0-9a-f]{{40}})\t{re.escape(ref)}", line)):
        raise SystemExit(f"Invalid upstream revision for {name}")
    refs[name] = match[1]

recipe = [root / ".github/workflows/build.yml", *sorted((root / "scripts").glob("*"))]
inputs = {"refs": refs, "llvm_mingw": os.environ["LLVM_MINGW_VERSION"],
          "recipe": [[str(p.relative_to(root)), hashlib.sha256(p.read_bytes()).hexdigest()] for p in recipe if p.is_file()]}
fingerprint = hashlib.sha256(json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
print(f"Build inputs: {fingerprint}")
if scheduled and fingerprint == previous:
    print("Upstream revisions and build recipe are unchanged. Skipping build.")
    output(should_build="false")
else:
    day = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    prefix = f"nightly-{day}-"
    revisions = [int(m[1]) for r in releases
                 if (m := re.fullmatch(re.escape(prefix) + r"([0-9]+)", r["tag_name"]))]
    revision = max(revisions, default=0) + 1
    output(should_build="true", fingerprint=fingerprint, previous_release_id=last["id"] if last else 0,
           day=day, revision=revision, **refs)
