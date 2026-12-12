"""Trajectories from the commit history of local Go and Flutter repos.

Transcripts are mostly bash; they hold almost no code edits. A small commit
is a worked task instead: its subject is the request, the parent's text at
each hunk is what the agent reads, and the hunks are its edit calls. A commit
qualifies when it only touches .go/.dart files, is small, deletes and renames
nothing, and every edit's oldString occurs exactly once in the parent file,
so the edit would apply as written.
"""
import json
import re
import subprocess

from . import rules

CODE = (".go", ".dart")
SKIP_SUBJECT = re.compile(r"^(merge|revert|bump|wip|fixup!|squash!|release|version|format|fmt|lint|l10n|i18n|"
                          r"chore\(deps\)|deps|update dependencies)\b", re.I)
ASSERTION = re.compile(r"\bt\.(Error|Errorf|Fatal|Fatalf|Fail)\b|\b(assert|require)\.[A-Z]|\bexpect\(|"
                       r"\bexpectLater\(|\bcmp\.Diff\(")


def is_test(p):
    return rules.is_go_test(p) or (p.endswith(".dart") and (p.endswith("_test.dart") or p.startswith("test/")
                                                            or "/test/" in p))


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, errors="replace").stdout


def commits(repo, limit):
    out = git(repo, "log", "--no-merges", "--no-renames", f"-n{limit}", "--format=%x00%H%x01%P%x01%s",
              "--numstat", "--", "*.go", "*.dart")
    for block in out.split("\x00")[1:]:
        head, _, stat = block.partition("\n")
        sha, parents, subject = (head.split("\x01") + ["", ""])[:3]
        files = []
        for line in stat.splitlines():
            parts = line.split("\t")
            if len(parts) == 3:
                files.append((parts[2], parts[0], parts[1]))
        yield sha, parents.split(), subject.strip(), files


def file_hunks(patch):
    """{path: [(old, new), ...]} from a -U3 patch; a new file has one hunk with old ''."""
    out, path, old, new, inside, created = {}, None, [], [], False, set()

    def flush():
        if inside and path:
            out.setdefault(path, []).append(("\n".join(old) + "\n" if old else "", "\n".join(new) + "\n"))

    for line in patch.splitlines():
        if line.startswith("diff --git "):
            flush()
            m = re.match(r"diff --git a/(\S+) b/(\S+)", line)
            path, inside, old, new = (m.group(2) if m else None), False, [], []
        elif line.startswith("new file mode") and path:
            created.add(path)
        elif line.startswith("@@"):
            flush()
            inside, old, new = True, [], []
        elif inside and line[:1] in (" ", "-", "+") and not line.startswith(("--- ", "+++ ")):
            if line[0] != "+":
                old.append(line[1:])
            if line[0] != "-":
                new.append(line[1:])
        elif line.startswith("\\"):
            continue
    flush()
    return out, created


def _call(i, name, args):
    return {"id": f"call_{i}", "type": "function",
            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}


def trajectory(repo, sha, parent, subject, max_lines=200, max_new_file=300):
    """(messages without system, code paths, test paths) or (None, reason)."""
    patch = git(repo, "show", "--no-renames", "-U3", "--format=", sha, "--", "*.go", "*.dart")
    hunks, created = file_hunks(patch)
    if not hunks:
        return None, "empty"
    reads, edits, results = [], [], []
    n = 0
    for path, hs in hunks.items():
        if not path.endswith(CODE):
            return None, "other_file"
        if path in created:
            content = hs[0][1]
            if content.count("\n") > max_new_file:
                return None, "size"
            n += 1
            edits.append(_call(n, "write", {"filePath": path, "content": content}))
            continue
        base = git(repo, "show", f"{parent}:{path}")
        if not base:
            return None, "no_parent_file"
        if rules._generated(base):
            return None, "generated"
        excerpt = []
        for old, new in hs:
            if not old.strip() or base.count(old) != 1:
                return None, "ambiguous_edit"
            if max(old.count("\n"), new.count("\n")) > max_lines:
                return None, "size"
            excerpt.append(old)
            n += 1
            edits.append(_call(n, "edit", {"filePath": path, "oldString": old, "newString": new}))
        n += 1
        reads.append((_call(n, "read", {"filePath": path}), "\n…\n".join(excerpt)))
    if sum(len(json.loads(c["function"]["arguments"]).get("newString", "") or
               json.loads(c["function"]["arguments"]).get("content", "")) for c in edits) > 24000:
        return None, "size"
    msgs = [{"role": "user", "content": subject}]
    if reads:
        msgs.append({"role": "assistant", "content": "", "tool_calls": [c for c, _ in reads]})
        msgs += [{"role": "tool", "tool_call_id": c["id"], "content": text} for c, text in reads]
    msgs.append({"role": "assistant", "content": "", "tool_calls": edits})
    msgs += [{"role": "tool", "tool_call_id": c["id"], "content": "Edit applied successfully."
              if c["function"]["name"] == "edit" else "Wrote file successfully."} for c in edits]
    paths = list(hunks)
    tests = [p for p in paths if is_test(p)]
    code = [p for p in paths if not is_test(p)]
    msgs.append({"role": "assistant", "content": "Hotovo. Změněno: " + ", ".join(f"`{p}`" for p in paths) + "."})
    return (msgs, code, tests), None


def has_asserting_test(edits_msg):
    for c in edits_msg.get("tool_calls") or []:
        a = json.loads(c["function"]["arguments"])
        if is_test(a.get("filePath", "")) and ASSERTION.search(a.get("newString") or a.get("content") or ""):
            return True
    return False


def without_tests(edits):
    """The edit turn with its test file calls removed (tests-added rejected side), or None."""
    keep = [c for c in edits["tool_calls"] if not is_test(json.loads(c["function"]["arguments"])["filePath"])]
    if not keep or len(keep) == len(edits["tool_calls"]):
        return None
    return dict(edits, tool_calls=keep)
