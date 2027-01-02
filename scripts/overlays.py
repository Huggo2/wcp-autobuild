"""Resolve configured pull requests once and prepare a pinned WCP source checkout."""
import hashlib
import html
import json
import os
from pathlib import Path
import re
import subprocess as sp
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PROJECTS = {"fex": ("FEX-Emu/FEX", "main"), "dxvk": ("doitsujin/dxvk", "master"),
            "vkd3d": ("HansKristian-Work/vkd3d-proton", "master")}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{40}", value)


def config(component):
    directory = ROOT / "patches" / component
    for p in (directory.parent, directory):
        require(p.is_dir() and not p.is_symlink(), f"expected a directory: {p}")
    listing = directory / "prs.txt"
    require(listing.is_file() and not listing.is_symlink(), f"expected a regular file: {listing}")
    numbers, patches = [], []
    for line in listing.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or re.match(r"^#(?:\s|$)", line):
            continue
        match = re.fullmatch(r"#?([1-9][0-9]*)(?:\s+#.*)?", line)
        require(match, f"{listing}: expected a PR number, got {line!r}")
        number = int(match[1])
        require(number not in numbers, f"{listing}: duplicate PR #{number}")
        numbers.append(number)
    for p in sorted(directory.iterdir()):
        if p == listing:
            continue
        require(p.is_file() and not p.is_symlink() and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._+ -]*\.patch", p.name),
                f"{directory}: expected prs.txt or a regular *.patch file, got {p.name!r}")
        patches.append([p.name, hashlib.sha256(p.read_bytes()).hexdigest()])
    return numbers, patches


def resolve(component, upstream):
    project, branch = PROJECTS[component]
    numbers, patches = config(component)
    prs = []
    for n in numbers:
        pr = json.loads(sp.check_output(["gh", "api", f"repos/{project}/pulls/{n}"]))
        require(pr["number"] == n and pr["base"]["repo"]["full_name"].lower() == project.lower()
                and pr["base"]["ref"] == branch, f"#{n}: expected target {project}:{branch}")
        require(pr["state"] in ("open", "closed") and isinstance(pr["merged"], bool)
                and (not pr["merged"] or pr["state"] == "closed"), f"#{n}: invalid state")
        state = "merged" if pr["merged"] else pr["state"]
        if state == "open":
            # Open PRs may be based on an older upstream tip; the merge attempt below is the real check.
            pass
        head, merge = pr["head"]["sha"], pr["merge_commit_sha"] if pr["merged"] else None
        require(sha(head) and (merge is None or sha(merge)), f"#{n}: invalid commit")
        require(isinstance(pr["title"], str) and pr["title"].strip(), f"#{n}: missing title")
        prs.append(dict(number=n, state=state, head=head, merge=merge, title=" ".join(pr["title"].split())))
    return {"prs": prs, "patches": patches}


def prepare(component, source, upstream, plan):
    project, _ = PROJECTS[component]
    numbers, patches = config(component)
    require([pr["number"] for pr in plan["prs"]] == numbers and plan["patches"] == patches,
            "Overlay configuration changed after planning; re-run the workflow")
    env = dict(os.environ, LC_ALL="C", GIT_TERMINAL_PROMPT="0", GIT_MERGE_AUTOEDIT="no",
               GIT_AUTHOR_NAME="WCP autobuild", GIT_AUTHOR_EMAIL="wcp-autobuild@localhost",
               GIT_COMMITTER_NAME="WCP autobuild", GIT_COMMITTER_EMAIL="wcp-autobuild@localhost")

    def git(*args, check=True, data=None):
        p = sp.run(["git", "-C", source, *args], env=env, input=data, capture_output=True)
        if check and p.returncode:
            sys.stderr.buffer.write(p.stderr)
            raise ValueError(f"git {args[0]} failed ({p.returncode})")
        return p

    def rev(ref):
        return git("rev-parse", "--verify", ref).stdout.decode().strip()

    def clean():
        require(not git("status", "--porcelain").stdout, "unexpected changes in source checkout")

    def ancestor(a, b):
        p = git("merge-base", "--is-ancestor", a, b, check=False)
        require(p.returncode in (0, 1), f"cannot check ancestry of {a} and {b}")
        return p.returncode == 0

    require(sha(upstream) and rev("HEAD") == upstream, "checkout is not the planned upstream commit")
    clean()
    if not numbers and not patches:
        label = {"fex": "FEX", "dxvk": "DXVK", "vkd3d": "VKD3D-Proton"}[component]
        return f"- Clean upstream {label}, no patches.\n"
    lines = []
    date = git("show", "-s", "--format=%cI", upstream).stdout.decode().strip()
    env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    for pr in plan["prs"]:
        n, head, state = pr["number"], pr["head"], pr["state"]
        require(sha(head) and state in ("merged", "closed", "open"), f"#{n}: invalid plan")
        if state == "closed":
            status = "closed-unmerged-skipped"
        elif state == "merged":
            proofs = [v for v in (pr["merge"], head) if v is not None]
            require(all(sha(v) for v in proofs) and any(
                git("cat-file", "-e", f"{v}^{{commit}}", check=False).returncode == 0 and ancestor(v, upstream)
                for v in proofs), f"#{n}: merge not in pinned upstream; re-run the workflow")
            status = "merged-in-upstream"
        else:
            git("fetch", "--no-tags", "origin", f"refs/pull/{n}/head")
            require(rev("FETCH_HEAD") == head, f"#{n}: head changed after planning; re-run the workflow")
            if ancestor(head, upstream):
                status = "merged-in-upstream"
            elif ancestor(head, "HEAD"):
                status = "included-by-earlier-pr"
            else:
                before = rev("HEAD")
                merged = git("merge", "--no-ff", "--no-commit", head, check=False)
                if merged.returncode:
                    sys.stderr.buffer.write(merged.stdout + merged.stderr)
                    require(merged.returncode == 1 and git("ls-files", "-u").stdout,
                            f"#{n}: merge failed without a resolvable index conflict")
                    git("merge", "--abort")
                    require(rev("HEAD") == before, f"#{n}: could not restore HEAD")
                    status = "conflict-skipped"
                elif rev("HEAD^{tree}") == git("write-tree").stdout.decode().strip():
                    git("merge", "--abort")
                    status = "already-applied"
                else:
                    git("commit", "-m", f"Merge {project}#{n} ({head})")
                    status = "merged-for-build"
        clean()
        print(f"{component} PR #{n}: {status}", flush=True)
        title = html.escape(" ".join(pr["title"].split()))
        lines.append(f"- PR [#{n}](https://github.com/{project}/pull/{n}) <code>{title}</code>: {status}.")
    for name, digest in patches:
        patch = ROOT / "patches" / component / name
        before = rev("HEAD")
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            data = patch.read_bytes()
            require(hashlib.sha256(data).hexdigest() == digest, f"patch changed: {name}")
            diff = patch
            mail = re.match(rb"^(?:From |(?:From|Date|Subject|Message-ID):)", data, re.I)
            if mail:
                count = git("mailsplit", "-b", f"-o{d}", "--", str(patch)).stdout.strip()
                require(count == b"1", f"{name}: expected one commit per patch")
                diff = d / "diff"
                git("mailinfo", str(d / "message"), str(diff), data=(d / "0001").read_bytes())
            require(git("apply", "--numstat", "--", str(diff)).stdout, f"{name}: empty or invalid patch")

            def applicable(*direction):
                p = git("apply", "--check", "--index", *direction, "--", str(diff), check=False)
                if not p.returncode:
                    return True
                errors = p.stderr.decode(errors="replace").splitlines()
                ordinary = (r"error: (patch failed: .+:[0-9]+|.+: (patch does not apply|does not exist in index|"
                            r"already exists in index|already exists in working directory|wrong type)|"
                            r"the patch applies to .+, which does not match the current contents\.|"
                            r"the patch applies to an empty .+ but it is not empty)")
                require(p.returncode == 1 and errors and all(re.fullmatch(ordinary, e) for e in errors),
                        f"{name}: unexpected git apply error: {errors}")
                return False

            forward, reverse = applicable(), applicable("--reverse")
            if forward and not reverse:
                if mail:
                    git("am", "--no-3way", "--", str(patch))
                else:
                    git("apply", "--index", "--", str(diff))
                    git("commit", "-m", f"Apply {name}")
                status = "applied"
            else:
                status = "ambiguous-skipped" if forward else "already-applied" if reverse else "conflict-skipped"
                require(rev("HEAD") == before, f"{name}: unexpected change after skip")
        clean()
        print(f"{component} {name}: {status}", flush=True)
        lines.append(f"- Patch `{name}`: {status}.")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    try:
        component, source, upstream, notes = sys.argv[1:]
        raw = os.environ.get("WCP_OVERLAYS_JSON")
        plan = resolve(component, upstream) if raw is None else json.loads(raw)
        Path(notes).write_text(prepare(component, source, upstream, plan), encoding="utf-8")
    except (OSError, ValueError, KeyError, sp.CalledProcessError) as e:
        sys.exit(f"overlays: {e}")
