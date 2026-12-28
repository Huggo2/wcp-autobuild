#!/usr/bin/env python3
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

from overlays import PROJECTS, resolve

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
    markers = [line for line in (body or "").splitlines()
               if re.match(r"^(?:<!-- |(?:- )?)Build inputs:", line)]
    if not markers:
        return ""
    match = re.fullmatch(r"(?:<!-- Build inputs: `([a-f0-9]{64})` -->|(?:- )?Build inputs: `([a-f0-9]{64})`)", markers[0])
    if len(markers) != 1 or not match:
        raise SystemExit("Previous nightly has no unique valid build input fingerprint")
    return match[1] or match[2]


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
for name, (project, branch) in PROJECTS.items():
    ref = f"refs/heads/{branch}"
    line = subprocess.check_output(["git", "ls-remote", "--exit-code", f"https://github.com/{project}.git", ref], text=True).strip()
    if not (match := re.fullmatch(rf"([0-9a-f]{{40}})\t{re.escape(ref)}", line)):
        raise SystemExit(f"Invalid upstream revision for {name}")
    refs[name] = match[1]

if {p.name for p in (root / "patches").iterdir()} != set(PROJECTS):
    raise SystemExit("Use patches/fex, patches/dxvk or patches/vkd3d for custom inputs")
overlays = {name: resolve(name, refs[name]) for name in PROJECTS}
stack_inputs = {name: {"prs": [{k: v for k, v in pr.items() if k != "title"} for pr in stack["prs"]],
                       "patches": stack["patches"]} for name, stack in overlays.items()}
recipe = [root / ".github/workflows/build.yml", *sorted((root / "scripts").glob("*"))]
inputs = {"overlays": stack_inputs, "refs": refs, "llvm_mingw": os.environ["LLVM_MINGW_VERSION"],
          "recipe": [[str(p.relative_to(root)), hashlib.sha256(p.read_bytes()).hexdigest()] for p in recipe if p.is_file()]}
fingerprint = hashlib.sha256(json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
print(f"Build inputs: {fingerprint}")
if scheduled and fingerprint == previous:
    print("Upstream revisions, overlays and build recipe are unchanged. Skipping build.")
    output(should_build="false")
else:
    day = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    prefix = f"nightly-{day}-"
    revisions = [int(m[1]) for r in releases
                 if (m := re.fullmatch(re.escape(prefix) + r"([0-9]+)", r["tag_name"]))]
    revision = max(revisions, default=0) + 1
    output(should_build="true", fingerprint=fingerprint, previous_release_id=last["id"] if last else 0,
           day=day, revision=revision, overlays=json.dumps(overlays, separators=(",", ":")), **refs)
