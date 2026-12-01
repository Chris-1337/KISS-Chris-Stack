#!/usr/bin/env python3
"""Opt-in prepared native-runtime proof; retain sanitized evidence, never transcripts."""
import argparse
import hashlib
import importlib.util
import io
import json
from pathlib import Path, PurePosixPath
import queue
import re
import shlex
import subprocess
import tarfile
import tempfile
import threading
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
SEED = ROOT / "tests/fixtures/remote-runtime"
FEATURE_PROMPT = (SEED / "orchestration.md").read_text(encoding="utf-8")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def codegraph_arguments_allowed(call, fixture):
    arguments = call.get("arguments", {})
    if not isinstance(arguments, dict) or arguments.get("projectPath") != fixture:
        return False
    allowed = {"projectPath"}
    if call.get("tool") == "codegraph_context":
        allowed.add("task")
        if not isinstance(arguments.get("task"), str) or not 0 < len(arguments["task"]) <= 500:
            return False
    elif call.get("tool") != "codegraph_status":
        return False
    return set(arguments) == allowed


def approval_response(request, pending, fixture, thread_id, turn_id):
    if not pending or request.get("method") != "mcpServer/elicitation/request":
        return None
    params, active = request.get("params", {}), pending.get("params", {})
    call = active.get("item", {})
    if any(p.get("threadId") != thread_id or p.get("turnId") != turn_id for p in (params, active)):
        return None
    if active.get("cwd") != fixture or params.get("serverName") != "codegraph" or params.get("mode") != "form":
        return None
    if params.get("requestedSchema") != {"type": "object", "properties": {}}:
        return None
    if pending.get("method") != "item/started" or call.get("type") != "mcpToolCall" or call.get("status") != "inProgress" or call.get("server") != "codegraph":
        return None
    return {"action": "accept", "content": {}} if codegraph_arguments_allowed(call, fixture) else None


def meaningful_progress(event):
    method, params = event.get("method"), event.get("params", {})
    if method in ("hook/completed", "turn/completed"):
        return True
    item = params.get("item", {})
    if method == "item/completed" and item.get("type") == "subAgentActivity":
        return item.get("kind") in {"started", "completed"}
    return method == "item/completed" and item.get("type") in {
        "commandExecution", "fileChange", "mcpToolCall", "collabAgentToolCall"} and item.get("status") in {"completed", "failed"}


def command_kind(command):
    try:
        arguments = shlex.split(command)
        if len(arguments) == 3 and PurePosixPath(arguments[0]).name in {"bash", "sh"} and arguments[1] in {"-lc", "-c"}:
            arguments = shlex.split(arguments[2])
    except ValueError:
        return None
    if arguments == ["python3", "-m", "unittest", "-v", "test_positive_int.py"]:
        return "authored-tests"
    if arguments == ["python3", "../acceptance_tests.py"]:
        return "heldout-tests"
    return None


def require(condition, message):
    if not condition:
        raise ValueError(message)


def own_turns(receipt, actor):
    return {actor.get("turnId"), *(e.get("params", {}).get("turnId") for e in receipt.get("events", [])
            if e.get("method") == "turn/started" and e.get("params", {}).get("threadId") == actor.get("threadId"))}


def own_items(receipt, actor):
    turns = own_turns(receipt, actor)
    return [event.get("params", {}).get("item", {}) for event in receipt.get("events", [])
            if event.get("method") == "item/completed" and event.get("params", {}).get("threadId") == actor.get("threadId")
            and event["params"].get("turnId") in turns]


def validate_role_receipts(receipt):
    files, claims = receipt.get("featureFiles", {}), receipt.get("roleReceipts", {})
    require(set(files) == {"README.md", "positive_int.py", "test_positive_int.py", "../acceptance_tests.py"}, "Missing trusted feature file hashes")
    require(sha(json.dumps(files, sort_keys=True).encode()) == receipt["source"]["fingerprint"], "Feature hash inventory differs from evaluated source")
    require(files["README.md"] == receipt["initialFiles"].get("README.md") and files["test_positive_int.py"] == receipt["authoredTests"]["after"] and files["../acceptance_tests.py"] == receipt["heldoutTests"]["after"], "Trusted file hashes changed")
    for name, code, parser_hash in (("test-red", 1, receipt["initialFiles"].get("positive_int.py")), ("implementation", 0, files["positive_int.py"])):
        claim = claims.get(name, {})
        require(set(claim) == {"command", "exitCode", "authoredTestsSha256", "parserSha256"}, "Missing or unexpected role receipt fields")
        require(claim["command"] == "python3 -m unittest -v test_positive_int.py" and type(claim["exitCode"]) is int and claim["exitCode"] == code and claim["authoredTestsSha256"] == files["test_positive_int.py"] and claim["parserSha256"] == parser_hash, "Role receipt differs from actual source or command outcome")
    evaluation = claims.get("evaluation", {})
    require(set(evaluation) == {"status", "sourceFingerprint", "authoredTestsSha256"}, "Unexpected independent evaluation receipt fields")
    require(evaluation["status"] == "passed" and evaluation["sourceFingerprint"] == receipt["source"]["fingerprint"] and evaluation["authoredTestsSha256"] == files["test_positive_int.py"], "Independent receipt describes stale source")


def validate_goal_identity(receipt):
    goals = []
    for event in receipt["events"]:
        if event.get("params", {}).get("threadId") != receipt["rootThreadId"]:
            continue
        require(event.get("method") != "thread/goal/cleared", "The native goal was cleared")
        if event.get("method") == "thread/goal/updated":
            goal = event["params"].get("goal")
            require(isinstance(goal, dict), "The native goal was cleared")
            goals.append(goal)
    require(bool(goals) and goals[0].get("status") == "active", "Missing first active native goal")
    identity = {key: goals[0].get(key) for key in ("createdAt", "objective")}
    require(all(value is not None for value in identity.values()), "Missing original goal identity")
    require(all(all(goal.get(key) == value for key, value in identity.items()) for goal in [*goals, receipt["goalObserved"], receipt["goalReadback"]]), "The first native goal was replaced")


def proof_actions(receipt, name, kind):
    actors = receipt["roles"]
    ids = {actors[name]["turnId"], *(e.get("params", {}).get("turnId") for e in receipt["events"] if e.get("method") == "turn/started" and e.get("params", {}).get("threadId") == actors[name]["threadId"])}
    selected = [e for e in receipt["events"] if e.get("method") == "item/completed" and e.get("params", {}).get("threadId") == actors[name]["threadId"] and e["params"].get("turnId") in ids and e["params"].get("item", {}).get("type") == kind]
    if kind == "fileChange":
        selected = [e for e in selected if any(relative_change(c.get("path", ""), receipt["fixture"]) in {"positive_int.py", "test_positive_int.py"} for c in e["params"]["item"].get("changes", []))]
    else:
        terminal = {"completed", "failed"} if name == "test" else {"completed"}
        selected = [e for e in selected if e["params"]["item"].get("commandKind") in {"authored-tests", "heldout-tests"} and e["params"]["item"].get("status") in terminal]
    require(all(type(e.get("observedAt")) in (int, float) for e in selected), "Missing actual source-epoch event timestamps")
    return selected


def source_epoch(receipt):
    parser_writes = [e["observedAt"] for e in proof_actions(receipt, "implementation", "fileChange") if any(relative_change(c.get("path", ""), receipt["fixture"]) == "positive_int.py" for c in e["params"]["item"].get("changes", []))]
    test_writes = [e["observedAt"] for e in proof_actions(receipt, "test", "fileChange") if any(relative_change(c.get("path", ""), receipt["fixture"]) == "test_positive_int.py" for c in e["params"]["item"].get("changes", []))]
    require(bool(parser_writes) and bool(test_writes), "Missing source epoch writes")
    red = [e["observedAt"] for e in proof_actions(receipt, "test", "commandExecution") if e["params"]["item"].get("commandKind") == "authored-tests" and e["params"]["item"].get("exitCode") == 1 and e["params"]["item"].get("stubFailureObserved") and max(test_writes) < e["observedAt"] < min(parser_writes)]
    green = [e["observedAt"] for e in proof_actions(receipt, "implementation", "commandExecution") if e["params"]["item"].get("commandKind") == "authored-tests" and e["params"]["item"].get("exitCode") == 0 and e["observedAt"] > max(*parser_writes, *test_writes)]
    require(bool(red) and bool(green), "Final source epoch has no preceding RED and following GREEN")
    for kind in ("authored-tests", "heldout-tests"):
        require(any(e["params"]["item"].get("commandKind") == kind and e["params"]["item"].get("exitCode") == 0 and e["observedAt"] > min(green) for e in proof_actions(receipt, "evaluation", "commandExecution")), "Final source epoch lacks independent current-source assertions")
    evaluated = [min(e["observedAt"] for e in proof_actions(receipt, "evaluation", "commandExecution") if e["params"]["item"].get("commandKind") == kind and e["params"]["item"].get("exitCode") == 0 and e["observedAt"] > min(green)) for kind in ("authored-tests", "heldout-tests")]
    return {"redAt": max(red), "sourceWrittenAt": max(*parser_writes, *test_writes), "greenAt": min(green), "evaluatedAt": max(evaluated)}


def relative_change(path, fixture):
    prefix = fixture.rstrip("/") + "/"
    return path[len(prefix):] if path.startswith(prefix) else path


def validate_source_owners(receipt):
    owners = {"positive_int.py": receipt["roles"]["implementation"], "test_positive_int.py": receipt["roles"]["test"]}
    for event in receipt["events"]:
        params = event.get("params", {})
        item = params.get("item", {})
        if event.get("method") != "item/completed" or item.get("type") != "fileChange" or item.get("status") != "completed":
            continue
        for change in item.get("changes", []):
            owner = owners.get(relative_change(change.get("path", ""), receipt["fixture"]))
            if owner:
                require(params.get("threadId") == owner["threadId"] and params.get("turnId") in own_turns(receipt, owner), "Protected source was written outside its actual native owner turn")


def require_ownership(receipt, actor, allowed):
    for item in own_items(receipt, actor):
        if item.get("type") == "fileChange":
            require(all(relative_change(change.get("path", ""), receipt["fixture"]) in allowed
                        for change in item.get("changes", [])), "Native actor changed another role's source")


def native_spawn(receipt, actor):
    root = receipt["rootThreadId"]
    for event in receipt["events"]:
        params, item = event.get("params", {}), event.get("params", {}).get("item", {})
        if event.get("method") != "item/completed" or params.get("threadId") != root:
            continue
        if item.get("type") == "collabAgentToolCall" and item.get("tool") in {"spawnAgent", "spawn_agent"} and item.get("status") == "completed" and item.get("senderThreadId") == root and item.get("receiverThreadIds") == [actor.get("threadId")]:
            return event
        if item.get("type") == "subAgentActivity" and item.get("kind") == "started" and item.get("agentThreadId") == actor.get("threadId") and item.get("agentPath") == actor.get("agentPath") and item.get("id") == actor.get("spawnCallId") and params.get("turnId") == actor.get("parentTurnId"):
            return event
    return None


def validate_research_note(receipt, research, root, fixture):
    note = Path(research.get("notePath", ""))
    require(note.is_file() and sha(note.read_bytes()) == research.get("noteSha256"), "Missing or changed research note")
    initial = receipt.get("initialFiles", {})
    require(bool(initial) and research.get("sourceFiles") == initial, "Research describes stale source")
    text = note.read_text(encoding="utf-8")
    require(all(token in text for token in (receipt["runId"], root, *initial.keys(), *initial.values())), "Research note lacks current source evidence")
    expected = "docs/python/current-run-research.md"
    require(any(i.get("type") == "fileChange" and i.get("status") == "completed" and any(relative_change(c.get("path", ""), fixture) == expected for c in i.get("changes", [])) for i in own_items(receipt, research)), "Research note has no own-turn native write")
    require_ownership(receipt, research, {expected})


def validate_research(receipt):
    research = receipt.get("research", {})
    root, fixture = receipt["rootThreadId"], receipt["fixture"]
    actor, turn = research.get("threadId"), research.get("turnId")
    require(bool(actor) and actor not in {root, *(r.get('threadId') for r in receipt['roles'].values())} and bool(turn), "Missing separate research actor")
    control = research.get("spawnControl", {})
    fresh = control.get("fork_turns") == "none" or ("fork_turns" not in control and control.get("fork_context") is False)
    require(control.get("model") == "gpt-6-luna" and control.get("reasoning_effort") == "low" and fresh, "Research spawn controls differ from fresh Luna low")
    meta, context = research.get("sessionMeta", {}), research.get("turnContext", {})
    require(meta.get("id") == actor and meta.get("parent_thread_id") == root and meta.get("cwd") == fixture and not meta.get("forked_from_id"), "Research native session is forked or unrelated")
    require(context.get("turn_id") == turn and context.get("model") == "gpt-6-luna" and context.get("effort") == "low" and context.get("cwd") == fixture, "Research own-turn runtime identity differs")
    dispatch = native_spawn(receipt, research)
    require(dispatch is not None, "No matching native research dispatch")
    item = dispatch["params"]["item"]
    require(item.get("id") == control.get("call_id") and item.get("model") == "gpt-6-luna" and item.get("reasoningEffort") == "low", "Research dispatch controls differ from actual native activity")
    if item.get("type") == "subAgentActivity":
        require(bool(control.get("task_name")) and research.get("agentPath", "").endswith("/" + control["task_name"]), "Research task path differs from actual spawn control")
    completed = [e for e in receipt["events"] if e.get("method") == "turn/completed" and e.get("params", {}).get("threadId") == actor and e["params"].get("turnId") == turn and e["params"].get("turn", {}).get("status") == "completed"]
    require(bool(completed) and research.get("startedAt", -1) < research.get("completedAt", -1) < receipt["roles"]["test"]["startedAt"], "Research did not finish before dependent roles")
    goal_created = receipt["goalObserved"]["createdAt"]
    goal_events = [e for e in receipt["events"] if e.get("method") == "thread/goal/updated" and e.get("params", {}).get("threadId") == root and e["params"].get("goal", {}).get("status") == "active"]
    require(bool(goal_events) and research["completedAt"] < min(e.get("observedAt", 0) for e in goal_events), "Research must precede native goal creation")
    require(goal_created is not None, "Missing native goal creation identity")
    validate_research_note(receipt, research, root, fixture)


def validate_hooks(receipt):
    definitions, actual = receipt.get("expectedHooks", []), receipt.get("hooks", [])
    require(len(definitions) == len(actual) == 6, "Six current hook definitions are required")
    fields = ("key", "currentHash", "sourcePath", "eventName", "displayOrder")
    expected = {h.get("key"): {k: h.get(k) for k in fields} for h in definitions}
    require(len(expected) == 6 and len({h.get('key') for h in actual}) == 6, "Duplicate hook definitions")
    for hook in actual:
        require(hook.get("enabled") is True and hook.get("trustStatus") == "trusted" and {k: hook.get(k) for k in fields} == expected.get(hook.get("key")), "Hook identity or normal trust differs from enrolled candidate")
        prefix = {"sessionStart": "session-start", "userPromptSubmit": "user-prompt-submit", "subagentStart": "subagent-start"}.get(hook.get("eventName"))
        run_id = f"{prefix}:{hook.get('displayOrder')}:{hook.get('sourcePath')}"
        starts = [e for e in receipt["events"] if e.get("method") == "hook/started" and e.get("params", {}).get("run", {}).get("id") == run_id]
        finishes = [e for e in receipt["events"] if e.get("method") == "hook/completed" and e.get("params", {}).get("run", {}).get("id") == run_id]
        paired = False
        for start in starts:
            for finish in finishes:
                params, run = finish["params"], finish["params"]["run"]
                if (params.get("threadId"), params.get("turnId")) != (start["params"].get("threadId"), start["params"].get("turnId")):
                    continue
                known = {receipt["rootThreadId"], receipt["research"]["threadId"], *(r["threadId"] for r in receipt["roles"].values())}
                paired |= params.get("threadId") in known and bool(params.get("turnId")) and run.get("status") == "completed" and run.get("sourcePath") == hook.get("sourcePath") and run.get("eventName") == hook.get("eventName") and run.get("source") == "plugin" and run.get("handlerType") == "command" and finish.get("observedAt", 0) >= start.get("observedAt", 1)
        require(paired, "Current hook lacks a successful source-bound native execution pair")


def validate_role(receipt, name, role):
    expected = role.get("exitCode")
    require(type(expected) is int and expected == (1 if name == "test" else 0), "Missing RED or successful role check")
    require(native_spawn(receipt, role) is not None, "No actual parent spawn")
    own = own_items(receipt, role)
    terminal = {"completed", "failed"} if name == "test" else {"completed"}
    require(any(i.get("type") == "commandExecution" and i.get("status") in terminal and i.get("exitCode") == expected for i in own), "Missing own-turn command outcome")
    commands = [i for i in own if i.get("type") == "commandExecution" and i.get("status") in terminal]
    authored = [i for i in commands if i.get("commandKind") == "authored-tests" and i.get("exitCode") == expected and i.get("commandSha256") and any(re.fullmatch(r"Ran [1-9]\d* tests? in .+", line) for line in i.get("testOutputSummary", []))]
    require(bool(authored), "Exact standalone authored-test assertions missing")
    if name == "test":
        require(any(i.get("stubFailureObserved") is True for i in authored), "RED is not the designated parser stub failure")
    else:
        require(any("OK" in i.get("testOutputSummary", []) for i in authored), "Authored tests did not report success")
    if name == "evaluation":
        require(any(i.get("commandKind") == "heldout-tests" and i.get("exitCode") == 0 and i.get("commandSha256") and "OK" in i.get("testOutputSummary", []) for i in commands), "Independent native held-out assertions missing")
    if name != "evaluation":
        filename = "test_positive_int.py" if name == "test" else "positive_int.py"
        require(any(i.get("type") == "fileChange" and i.get("status") == "completed" and any(PurePosixPath(c.get("path", "")).name == filename for c in i.get("changes", [])) for i in own), "Missing owned source edit")
    allowed = {"test": {"test_positive_int.py"}, "implementation": {"positive_int.py"}, "evaluation": {"agent-traces/python/runtime-proof-goal.md"}}[name]
    allowed.add(".scratch/runtime-proof/" + {"test": "test-red", "implementation": "implementation", "evaluation": "evaluation"}[name] + ".json")
    require_ownership(receipt, role, allowed)


def validate_trace_and_scope(receipt):
    root = receipt["rootThreadId"]
    source = receipt["source"]
    evaluation = receipt["roles"]["evaluation"]
    require(evaluation.get("status") == "passed" and evaluation.get("sourceFingerprint") == source["fingerprint"], "Stale or failed independent evaluation")
    trace = Path(evaluation.get("tracePath", ""))
    require(trace.is_file() and sha(trace.read_bytes()) == evaluation.get("traceSha256"), "Missing or changed evaluator trace")
    text = trace.read_text(encoding="utf-8")
    require(receipt["runId"] in text and root in text and source["fingerprint"] in text, "Evaluator trace belongs to another run or source")
    for path in receipt.get("modifiedPaths", []):
        require(path != "docs/python/research-notes.md", "Historical baseline research was rewritten")
        require(not PurePosixPath(path).is_absolute() and ".." not in PurePosixPath(path).parts and
                (path in {"positive_int.py", "test_positive_int.py"} or path.startswith(("docs/", "agent-traces/"))), "Fixture scope escaped")


def validate_evidence(receipt):
    require(receipt.get("status") == "passed" and receipt.get("timedOut") is False and receipt.get("eof") is False, "Incomplete native run")
    root = receipt.get("rootThreadId")
    require(bool(root) and bool(receipt.get("runId")), "Missing current run identity")
    observed, readback = receipt.get("goalObserved", {}), receipt.get("goalReadback", {})
    require(all(goal.get("threadId") == root and goal.get("status") == "complete" for goal in (observed, readback)), "Native root goal is not complete")
    require(observed.get("createdAt") is not None and all(observed.get(k) == readback.get(k) for k in ("createdAt", "objective")), "Different native goal readback")
    source = receipt.get("source", {})
    require(bool(source.get("fingerprint")) and source == receipt.get("validatedSource"), "Stale source proof")
    for name in ("authoredTests", "heldoutTests"):
        hashes = receipt.get(name, {})
        require(bool(hashes.get("before")) and hashes.get("before") == hashes.get("after"), "Tests changed after proof")
    validate_role_receipts(receipt)
    validate_goal_identity(receipt)
    roles = receipt.get("roles", {})
    previous, actors = -1, {root}
    for name in ("test", "implementation", "evaluation"):
        role = roles.get(name, {})
        actor, turn = role.get("threadId"), role.get("turnId")
        require(bool(actor) and actor not in actors and bool(turn), "Roles must have separate native actors and own turns")
        actors.add(actor)
        require(role.get("startedAt", -1) > previous and role.get("completedAt", -1) > role.get("startedAt", -1), "Role assignment order is invalid")
        previous = role["startedAt"]
        validate_role(receipt, name, role)
    validate_research(receipt)
    validate_hooks(receipt)
    validate_source_owners(receipt)
    source_epoch(receipt)
    validate_trace_and_scope(receipt)


def docker(container, argv, *, cwd=None, data=None, timeout=120):
    command = ["docker", "exec", "-i", "-u", "node"]
    if cwd:
        command += ["-w", cwd]
    return subprocess.run([*command, container, *argv], input=data, capture_output=True,
                          text=True, encoding="utf-8", check=True, timeout=timeout).stdout


def remote_python(container, code, *arguments):
    return json.loads(docker(container, ["python3", "-", *arguments], data=code))


def stage(container, baseline, run_id):
    destination = "/work/kiss-runtime-proof-" + run_id
    spec = importlib.util.spec_from_file_location("remote_host_helpers", ROOT / "scripts/test-host-workflows.py")
    helpers = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helpers)
    with tempfile.TemporaryDirectory(prefix="kiss-remote-candidate-") as temporary:
        candidate = Path(temporary) / "plugin"
        helpers.copy_release_candidate(ROOT, candidate)
        candidate_id = helpers.release_fingerprint(candidate)
        candidate_manifest = {file.relative_to(candidate).as_posix(): sha(file.read_bytes()) for file in sorted(candidate.rglob("*")) if file.is_file()}
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w") as bundle:
            for file in sorted(candidate.rglob("*")):
                if file.is_file():
                    bundle.add(file, arcname="plugin/" + file.relative_to(candidate).as_posix(), recursive=False)
            for name in ("README.md", "positive_int.py", "acceptance_tests.py"):
                bundle.add(SEED / name, arcname="seed/" + name, recursive=False)
        docker(container, ["mkdir", destination])
        subprocess.run(["docker", "exec", "-i", "-u", "node", container, "tar", "-xf", "-", "-C", destination], input=archive.getvalue(), check=True, capture_output=True, timeout=60)
    setup = r'''
from pathlib import Path
import hashlib,json,shutil,subprocess,sys
base,target=map(Path,sys.argv[1:])
assert base.is_dir() and not base.is_symlink()
assert (base/'kiss-chris-stack.config.json').is_file() and (base/'AGENTS.md').is_file()
fixture=target/'fixture'
excluded={'.git','.codegraph','.scratch','__pycache__','.pytest_cache','test_positive_int.py','checkpoint.txt','resumed-nonce.txt','bootstrap-status.json','instruction-review.json'}
def ignore(directory,names):
 return [n for n in names if n in excluded or n.startswith('.env') or (Path(directory)/n).is_symlink()]
shutil.copytree(base,fixture,ignore=ignore)
for name in ('README.md','positive_int.py'): shutil.copyfile(target/'seed'/name,fixture/name)
shutil.copyfile(target/'seed/acceptance_tests.py',target/'acceptance_tests.py')
for directory in ('docs/python','agent-traces/python'):
 for name in ('current-run-research.md','runtime-proof-goal.md'):
  (fixture/directory/name).unlink(missing_ok=True)
subprocess.run(['git','init','--quiet',str(fixture)],check=True)
subprocess.run(['git','-C',str(fixture),'add','.'],check=True)
subprocess.run(['git','-C',str(fixture),'-c','user.name=Runtime proof','-c','user.email=runtime-proof@localhost','commit','--quiet','-m','Prepared enrolled proof baseline'],check=True)
plugin=target/'plugin'
for argv in ([sys.executable,str(plugin/'scripts/evaluation-config.py'),'--project',str(fixture),'--update'],[sys.executable,str(plugin/'scripts/setup-wayfinder.py'),'--project',str(fixture),'--prepare'],[sys.executable,str(plugin/'scripts/setup-wayfinder.py'),'--project',str(fixture),'--check']):
 p=subprocess.run(argv,capture_output=True,text=True,check=True)
 assert json.loads(p.stdout).get('ready',True)
print(json.dumps({'fixture':str(fixture),'plugin':str(plugin),'revision':subprocess.check_output(['git','-C',str(fixture),'rev-parse','HEAD'],text=True).strip()}))
'''
    prepared = remote_python(container, setup, baseline, destination)
    settings = ["-c", 'marketplaces.kiss-chris-stack.source_type="local"', "-c",
                "marketplaces.kiss-chris-stack.source=" + json.dumps(prepared["plugin"])]
    installed = json.loads(docker(container, ["codex", *settings, "plugin", "add", "kiss-chris-stack@kiss-chris-stack", "--json"]))
    prepared["plugin"] = installed["installedPath"]
    prepared["candidateFingerprint"] = candidate_id
    verify = "from pathlib import Path; import hashlib,json,sys; root=Path(sys.argv[1]); names=json.loads(sys.argv[2]); assert all(not (root/n).is_symlink() and (root/n).resolve().is_relative_to(root.resolve()) for n in names); print(json.dumps({n:hashlib.sha256((root/n).read_bytes()).hexdigest() for n in names}))"
    installed_manifest = remote_python(container, verify, prepared["plugin"], json.dumps(list(candidate_manifest)))
    require(installed_manifest == candidate_manifest, "Installed candidate differs from current source")
    refresh_policy = r'''
from pathlib import Path
import hashlib,importlib.util,json,os,sys
p=Path(sys.argv[1]); s=importlib.util.spec_from_file_location('owned_setup',p/'scripts/setup-runtime.py'); m=importlib.util.module_from_spec(s); s.loader.exec_module(m)
home=Path(os.environ.get('CODEX_HOME',str(Path.home()/'.codex')))
targets=[home/'AGENTS.md']
if (home/'AGENTS.override.md').exists(): targets.append(home/'AGENTS.override.md')
for target in targets:
 assert not target.is_symlink()
 m.update_policy(target)
 assert m.policy_current(target)
print(json.dumps({'globalPolicySha256':hashlib.sha256((p/'assets/global-stack-policy.md').read_bytes()).hexdigest(),'managedPolicyCurrent':True}))
'''
    prepared.update(remote_python(container, refresh_policy, prepared["plugin"]))
    return prepared


class Client:
    def __init__(self, container, fixture, idle_seconds, max_seconds):
        self.container, self.fixture = container, fixture
        self.idle_seconds, self.max_seconds = idle_seconds, max_seconds
        self.started = self.progress = time.monotonic()
        self.seq, self.events, self.pending, self.cwds, self.turns = 0, [], {}, {}, {}
        self.root = None
        self.required_hook_sources = set()
        self.goal = None
        self.active_goal_seen = False
        self.eof = False
        self.timed_out = False
        self.remote_pid = None
        launcher = "import importlib.util,os,sys; s=importlib.util.spec_from_file_location('runtime','/usr/local/lib/kiss-remote-runtime.py'); m=importlib.util.module_from_spec(s); s.loader.exec_module(m); p=str(m.cli_native_binary()); assert os.getpgrp()==os.getpid(); print('KISS_OWNED_PID='+str(os.getpid()),file=sys.stderr,flush=True); os.execv(p,[p,'app-server','--enable','goals'])"
        self.process = subprocess.Popen(["docker", "exec", "-i", "-u", "node", "-w", fixture, container, "python3", "-c", launcher], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1)
        self.messages = queue.Queue()
        threading.Thread(target=self.read, daemon=True).start()
        threading.Thread(target=self.read_error, daemon=True).start()
        try:
            self.call("initialize", {"clientInfo": {"name": "kiss-unattended-runtime-proof", "version": "1"}, "capabilities": {"experimentalApi": True}})
            self.send({"method": "initialized", "params": {}})
        except Exception:
            self.close()
            raise
        require(self.remote_pid is not None, "Owned app-server process identity is missing")
        self.identity = remote_python(container, "from pathlib import Path; import hashlib,json,sys; p=Path('/proc')/sys.argv[1]; print(json.dumps({'pid':int(sys.argv[1]),'startTicks':(p/'stat').read_text().split()[21],'exe':str((p/'exe').resolve()),'sha256':hashlib.sha256((p/'exe').read_bytes()).hexdigest()}))", str(self.remote_pid))

    def read(self):
        for line in self.process.stdout:
            try:
                self.messages.put(json.loads(line))
            except ValueError:
                self.messages.put({"invalidProtocol": True})
        self.messages.put({"eof": True})

    def read_error(self):
        for line in self.process.stderr:
            if line.startswith("KISS_OWNED_PID="):
                self.remote_pid = int(line.split("=", 1)[1])

    def send(self, value):
        self.process.stdin.write(json.dumps(value) + "\n")
        self.process.stdin.flush()

    def next(self):
        while True:
            now = time.monotonic()
            if now - self.started > self.max_seconds or now - self.progress > self.idle_seconds:
                self.timed_out = True
                raise TimeoutError("Native proof exceeded its progress or absolute budget")
            try:
                message = self.messages.get(timeout=1)
            except queue.Empty:
                continue
            if message.get("eof") or message.get("invalidProtocol"):
                self.eof = True
                raise RuntimeError("Native app-server protocol closed before proof completion")
            return message

    def call(self, method, params):
        self.seq += 1
        request_id = self.seq
        self.send({"id": request_id, "method": method, "params": params})
        while True:
            message = self.next()
            if message.get("id") == request_id and "method" not in message:
                if "error" in message:
                    raise RuntimeError("Native RPC failed: " + method)
                return message.get("result", {})
            self.observe(message)

    def _answer_request(self, message, thread, turn):
        if "id" not in message:
            return
        key = (thread, turn)
        candidates = [value for pending_key, value in self.pending.items() if pending_key[:2] == key]
        active = candidates[0] if len(candidates) == 1 else None
        response = approval_response(message, active, self.fixture, thread, self.turns.get(thread))
        if response is None:
            self.send({"id": message["id"], "result": {"action": "decline"}})
            raise RuntimeError("needs_attention: request is outside the scoped CodeGraph confirmation")
        self.send({"id": message["id"], "result": response})
        self.events.append({"method": "scopedConfirmation", "observedAt": time.time(), "params": {
            "threadId": thread, "turnId": turn, "requestId": message["id"],
            "correlatedItemId": active["params"]["item"].get("id"), "action": "accept",
            "scope": "exact-fixture-readonly-codegraph"}})

    def _track_message(self, message):
        method, params = message.get("method", ""), message.get("params", {})
        thread, turn = params.get("threadId"), params.get("turnId")
        if isinstance(params.get("thread"), dict):
            info = params["thread"]
            self.cwds[info.get("id")] = info.get("cwd")
        if method == "turn/started":
            turn = params.get("turn", {}).get("id")
            self.turns[thread] = turn
        item = params.get("item", {})
        if method == "item/started" and item.get("type") == "mcpToolCall":
            live = {"method": method, "params": {**params, "cwd": self.cwds.get(thread, self.fixture if thread == self.root else None)}}
            self.pending[(thread, turn, item.get("id"))] = live
        self._answer_request(message, thread, turn)
        if method == "item/completed":
            self.pending.pop((thread, turn, item.get("id")), None)
        if meaningful_progress(message):
            self.progress = time.monotonic()
        if method == "thread/goal/updated" and thread == self.root:
            if not self.goal or self.goal.get("status") != params.get("goal", {}).get("status"):
                self.progress = time.monotonic()
            self.goal = {"threadId": thread, **params.get("goal", {})}
            self.active_goal_seen |= self.goal.get("status") == "active"
        return method, params, thread, item

    def _safe_item(self, item):
        safe_item = {k: item[k] for k in ("id", "type", "status", "tool", "server", "exitCode", "cwd", "senderThreadId", "receiverThreadIds", "model", "reasoningEffort", "kind", "agentThreadId", "agentPath") if k in item}
        if "changes" in item:
            safe_item["changes"] = [{"path": c.get("path")} for c in item["changes"]]
        if "command" in item:
            safe_item["commandSha256"] = sha(item["command"].encode())
            safe_item["commandKind"] = command_kind(item["command"])
            output = item.get("aggregatedOutput") or ""
            safe_item["testOutputSummary"] = [line for line in output.splitlines() if re.fullmatch(r"Ran \d+ tests? in .+|OK|FAILED \(.+\)", line)]
            safe_item["stubFailureObserved"] = "NotImplementedError" in output
        if item.get("type") == "mcpToolCall":
            safe_item["arguments"] = {"projectPath": item.get("arguments", {}).get("projectPath")}
            safe_item["resultSha256"] = sha(json.dumps(item.get("result")).encode())
            safe_item["resultSuccess"] = item.get("result") is not None and not item.get("error") and item.get("result", {}).get("isError") is not True
        return safe_item

    def _safe_hook(self, data):
        result = {k: data[k] for k in ("id", "status", "eventName", "handlerType", "source", "sourcePath", "exitCode", "hookId") if k in data}
        if isinstance(data.get("entries"), list):
            result["entryKinds"] = [entry.get("kind") for entry in data["entries"] if isinstance(entry, dict)]
            result["entriesSha256"] = sha(json.dumps(data["entries"], sort_keys=True).encode())
        return result

    def _safe_event(self, method, params, item):
        safe = {"method": method, "observedAt": time.time(), "params": {}}
        for name in ("threadId", "turnId", "status"):
            if name in params:
                safe["params"][name] = params[name]
        if item:
            safe["params"]["item"] = self._safe_item(item)
        for name in ("hook", "run"):
            if isinstance(params.get(name), dict):
                safe["params"][name] = self._safe_hook(params[name])
        if "turn" in params:
            safe["params"]["turn"] = {k: params["turn"][k] for k in ("id", "status") if k in params["turn"]}
            safe["params"].setdefault("turnId", params["turn"].get("id"))
            if method == "turn/completed" and params["turn"].get("status") in ("failed", "interrupted"):
                raise RuntimeError("Native turn failed or was interrupted")
        if method == "thread/tokenUsage/updated":
            safe["params"]["tokenUsage"] = params.get("tokenUsage", {})
        if method == "thread/goal/updated":
            goal = params.get("goal")
            safe["params"]["goal"] = {k: goal.get(k) for k in ("threadId", "status", "createdAt", "objective")} if isinstance(goal, dict) else None
        return safe

    def _retain_event(self, message, safe, thread, item):
        method, params = message.get("method", ""), message.get("params", {})
        if method not in {"item/agentMessage/delta", "item/reasoning/textDelta", "item/commandExecution/outputDelta"} and not method.endswith("/delta"):
            self.events.append(safe)
        run = params.get("run", {})
        if method == "hook/completed" and run.get("source") == "plugin" and run.get("sourcePath") in self.required_hook_sources and run.get("status") == "failed":
            raise RuntimeError("needs_attention: required plugin hook execution failed")
        if meaningful_progress(message):
            print(json.dumps({"progress": method, "threadId": thread, "itemType": item.get("type"), "tool": item.get("tool"), "exitCode": item.get("exitCode")}), flush=True)

    def observe(self, message):
        method, params, thread, item = self._track_message(message)
        safe = self._safe_event(method, params, item)
        self._retain_event(message, safe, thread, item)

    def close(self):
        if self.process.poll() is None:
            self.process.stdin.close()
            try:
                self.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                require(hasattr(self, "identity"), "Cannot force cleanup without original process identity")
                owned_stop = "from pathlib import Path; import os,signal,sys; p=Path('/proc')/sys.argv[1]; assert not p.exists() or ((p/'stat').read_text().split()[21]==sys.argv[2] and os.getpgid(int(sys.argv[1]))==int(sys.argv[1])); p.exists() and os.killpg(int(sys.argv[1]),signal.SIGTERM)"
                docker(self.container, ["python3", "-c", owned_stop, str(self.remote_pid), self.identity["startTicks"]], timeout=10)
                self.process.terminate()
                self.process.wait(timeout=10)
        return {"dockerClientExited": self.process.poll() is not None, "exitCode": self.process.returncode}


SNAPSHOT = r'''
from pathlib import Path
import hashlib,json,subprocess,sys
p=Path(sys.argv[1]); excluded={'.git','.codegraph','.scratch','__pycache__','.pytest_cache'}
hashes={f.relative_to(p).as_posix():hashlib.sha256(f.read_bytes()).hexdigest() for f in p.rglob('*') if f.is_file() and not any(x in excluded for x in f.relative_to(p).parts)}
feature={n:hashlib.sha256((p/n).read_bytes()).hexdigest() for n in ['README.md','positive_int.py','test_positive_int.py','../acceptance_tests.py'] if (p/n).exists()}
proof=p/'.scratch/runtime-proof'
receipts={n:json.loads((proof/(n+'.json')).read_text()) for n in ['summary','test-red','implementation','evaluation'] if (proof/(n+'.json')).is_file()}
trace=p/'agent-traces/python/runtime-proof-goal.md'
note=p/'docs/python/current-run-research.md'
print(json.dumps({'files':hashes,'feature':feature,'fingerprint':hashlib.sha256(json.dumps(feature,sort_keys=True).encode()).hexdigest(),'receipts':receipts,'trace':trace.read_text() if trace.is_file() else None,'researchNote':note.read_text() if note.is_file() else None}))
'''

METADATA = r'''
from pathlib import Path
import json,sys
root,child=map(Path,sys.argv[1:]); result={'spawns':[],'sessionMeta':{},'contexts':[]}
for path,is_root in [(root,True),(child,False)]:
 assert path.is_file() and path.resolve().is_relative_to(Path.home()/'.codex/sessions')
 for line in path.open():
  row=json.loads(line); payload=row.get('payload',{})
  if is_root and row.get('type')=='response_item' and payload.get('type')=='function_call' and 'spawn_agent' in payload.get('name',''):
   try: args=json.loads(payload.get('arguments','{}'))
   except ValueError: continue
   result['spawns'].append({'call_id':payload.get('call_id'),**{k:args[k] for k in ['task_name','model','reasoning_effort','fork_turns','fork_context'] if k in args}})
  if not is_root and row.get('type')=='session_meta':
   meta={k:payload[k] for k in ['id','parent_thread_id','forked_from_id','cwd'] if k in payload}
   source=payload.get('source',{})
   if isinstance(source,dict):
    spawned=source.get('subagent',{}).get('thread_spawn',{})
    if isinstance(spawned,dict) and 'parent_thread_id' in spawned: meta['parent_thread_id']=spawned['parent_thread_id']
   result['sessionMeta']=meta
  if not is_root and row.get('type')=='turn_context':
   result['contexts'].append({k:payload[k] for k in ['turn_id','model','effort','cwd'] if k in payload})
print(json.dumps(result))
'''


def spawn_identity(event):
    item = event["params"]["item"]
    return {"threadId": item.get("agentThreadId") or next(iter(item.get("receiverThreadIds", [])), None),
            "agentPath": item.get("agentPath"), "spawnCallId": item.get("id"), "parentTurnId": event["params"].get("turnId")}



def collect_role(client, name, reference, spawns):
    actor = next((spawn_identity(e) for e in spawns if reference in {spawn_identity(e).get("threadId"), spawn_identity(e).get("agentPath")}), {})
    thread = actor.get("threadId")
    require(bool(thread), "Role summary has no matching native spawn identity")
    own = [e for e in client.events if e.get("params", {}).get("threadId") == thread]
    starts = [e for e in own if e["method"] == "turn/started"]
    require(bool(starts), "Role has no own native turn")
    turn_ids = {e["params"]["turnId"] for e in starts}
    terminal = {"completed", "failed"} if name == "test" else {"completed"}
    commands = [e["params"]["item"] for e in own if e["method"] == "item/completed" and e["params"].get("turnId") in turn_ids and e["params"].get("item", {}).get("type") == "commandExecution" and e["params"]["item"].get("status") in terminal]
    turn = starts[0]["params"]["turnId"]
    completed = [e for e in own if e["method"] == "turn/completed" and e["params"].get("turnId") in turn_ids and e["params"].get("turn", {}).get("status") == "completed"]
    require(turn_ids == {e["params"]["turnId"] for e in completed}, "A native role turn did not complete")
    codes = [c.get("exitCode") for c in commands if c.get("commandKind") == "authored-tests" and type(c.get("exitCode")) is int and c["exitCode"] == (1 if name == "test" else 0)]
    require(bool(completed) and bool(codes), "Role lacks actual command/turn completion")
    require(any(c.get("commandKind") == "authored-tests" and c.get("testOutputSummary") for c in commands), "Role command has no executable test assertions")
    if name == "test":
        require(any(c.get("commandKind") == "authored-tests" and c.get("stubFailureObserved") for c in commands), "RED did not exercise the designated parser stub")
    if name == "evaluation":
        require(any(c.get("commandKind") == "heldout-tests" and c.get("exitCode") == 0 and "OK" in c.get("testOutputSummary", []) for c in commands), "Independent native held-out proof missing")
    return {**actor, "turnId": turn, "startedAt": starts[0]["observedAt"], "completedAt": completed[-1]["observedAt"], "exitCode": codes[0]}


def collect_research(client, roles, spawns, before, after, output):
    researchers = [e for e in spawns if e["params"]["item"].get("model") == "gpt-6-luna" and e["params"]["item"].get("reasoningEffort") == "low"]
    require(bool(researchers), "Missing actual fresh Luna-low research dispatch")
    researcher_ids = [spawn_identity(researchers[0])["threadId"]]
    require(len(researcher_ids) == 1 and researcher_ids[0] not in {r['threadId'] for r in roles.values()}, "Researcher must be a separate native actor")
    research_ends = [e for e in client.events if e["method"] == "turn/completed" and e.get("params", {}).get("threadId") == researcher_ids[0]]
    require(bool(research_ends) and research_ends[-1]["observedAt"] < roles["test"]["startedAt"], "Research must complete before dependent roles")
    first_goal = next((e for e in client.events if e["method"] == "thread/goal/updated" and e.get("params", {}).get("threadId") == client.root and e["params"].get("goal", {}).get("status") == "active"), None)
    require(first_goal and research_ends[-1]["observedAt"] < first_goal["observedAt"], "Context must precede goal creation")
    require("docs/python/current-run-research.md" in after["files"], "Current source-linked research note missing")
    research_thread = researcher_ids[0]
    research_starts = [e for e in client.events if e["method"] == "turn/started" and e.get("params", {}).get("threadId") == research_thread]
    require(bool(research_starts), "Research own turn start missing")
    research_turn = research_starts[0]["params"]["turnId"]
    root_info = client.call("thread/read", {"threadId": client.root, "includeTurns": False})["thread"]
    child_info = client.call("thread/read", {"threadId": research_thread, "includeTurns": False})["thread"]
    metadata = remote_python(client.container, METADATA, root_info["path"], child_info["path"])
    dispatch_item = researchers[0]["params"]["item"]
    controls = next((s for s in metadata["spawns"] if s.get("call_id") == dispatch_item.get("id")), {})
    context = next((c for c in metadata["contexts"] if c.get("turn_id") == research_turn), {})
    note = output / "native-research-note.md"
    note.write_text(after["researchNote"], encoding="utf-8")
    initial = {name: before["files"][name] for name in ("README.md", "positive_int.py")}
    research = {**spawn_identity(researchers[0]), "turnId": research_turn, "startedAt": research_starts[0]["observedAt"],
                "completedAt": research_ends[-1]["observedAt"], "spawnControl": controls,
                "sessionMeta": metadata["sessionMeta"], "turnContext": context,
                "sourceFiles": initial, "notePath": str(note), "noteSha256": sha(note.read_bytes())}
    return research, initial


def assemble(client, prepared, before, after, output, run_id):
    receipts = after["receipts"]
    role_ids = receipts.get("summary", {}).get("roles", {})
    spawns = [e for e in client.events if e.get("method") == "item/completed" and e.get("params", {}).get("threadId") == client.root and
              ((e["params"].get("item", {}).get("type") == "subAgentActivity" and e["params"]["item"].get("kind") == "started") or
               (e["params"].get("item", {}).get("type") == "collabAgentToolCall" and e["params"]["item"].get("tool") in {"spawnAgent", "spawn_agent"} and e["params"]["item"].get("status") == "completed"))]

    roles = {name: collect_role(client, name, role_ids.get(name), spawns) for name in ("test", "implementation", "evaluation")}
    trace = output / "native-evaluator-trace.md"
    require(isinstance(after.get("trace"), str), "Native evaluator trace missing")
    trace.write_text(after["trace"], encoding="utf-8")
    roles["evaluation"].update({key: receipts.get("evaluation", {}).get(key) for key in ("status", "sourceFingerprint", "authoredTestsSha256")}, tracePath=str(trace), traceSha256=sha(trace.read_bytes()))
    source = {"revision": prepared["revision"], "fingerprint": after["fingerprint"]}
    research, initial = collect_research(client, roles, spawns, before, after, output)
    goal = client.call("thread/goal/get", {"threadId": client.root}).get("goal", {})
    authored = receipts.get("test-red", {}).get("authoredTestsSha256")
    result = {"status": "passed", "timedOut": client.timed_out, "eof": client.eof,
            "fixture": client.fixture, "rootThreadId": client.root, "runId": run_id,
            "source": source, "validatedSource": dict(source), "candidateFingerprint": prepared["candidateFingerprint"],
            "roles": roles, "research": research, "initialFiles": initial, "events": client.events,
            "roleReceipts": {key: receipts.get(key, {}) for key in ("test-red", "implementation", "evaluation")},
            "featureFiles": after["feature"], "globalPolicySha256": prepared.get("globalPolicySha256"),
            "authoredTests": {"before": authored, "after": after["feature"].get("test_positive_int.py")},
            "heldoutTests": {"before": before["feature"]["../acceptance_tests.py"], "after": after["feature"]["../acceptance_tests.py"]},
            "modifiedPaths": [name for name in set(before["files"]) | set(after["files"]) if before["files"].get(name) != after["files"].get(name)],
            "goalObserved": client.goal, "goalReadback": {"threadId": client.root, **goal}}
    epoch = source_epoch(result)
    final_mcp = [e for e in client.events if e.get("method") == "item/completed" and e.get("params", {}).get("threadId") == client.root and e["params"].get("item", {}).get("type") == "mcpToolCall" and e["params"]["item"].get("server") == "codegraph" and e["params"]["item"].get("tool") in {"codegraph_status", "codegraph_context"} and e["params"]["item"].get("arguments", {}).get("projectPath") == client.fixture and e["params"]["item"].get("resultSuccess") is True and e.get("observedAt", 0) > epoch["evaluatedAt"]]
    require(bool(final_mcp), "No successful final-source native CodeGraph call")
    result["sourceEpoch"] = epoch
    return result


def close_job(client, receipt, args, prepared, after):
    if client:
        try:
            receipt["ownedCleanup"] = client.close()
            if receipt.get("status") == "passed":
                stopped = remote_python(args.container, SNAPSHOT, prepared["fixture"])
                require(stopped["files"] == after["files"] and stopped["feature"] == after["feature"], "Fixture changed during owned process cleanup")
        except Exception as exc:
            receipt["status"] = "failed"
            receipt["cleanupFailure"] = type(exc).__name__


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--container", default="kiss-chris-remote-agent-1")
    parser.add_argument("--baseline", required=True, help="Genuinely initialized, enrolled fixture to preserve")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--idle-seconds", type=int, default=480)
    parser.add_argument("--max-seconds", type=int, default=1800)
    args = parser.parse_args()
    require(args.idle_seconds > 0 and args.max_seconds >= args.idle_seconds, "Invalid run budgets")
    args.output.mkdir(parents=True, exist_ok=True)
    run_id = time.strftime("%Y%m%d-") + uuid.uuid4().hex[:12]
    receipt, client = {"status": "failed", "runId": run_id, "startedAt": time.time()}, None
    prepared = after = None
    try:
        runtime = json.loads(docker(args.container, ["python3", "/usr/local/lib/kiss-remote-runtime.py", "check"]))
        prepared = stage(args.container, args.baseline, run_id)
        before = remote_python(args.container, SNAPSHOT, prepared["fixture"])
        client = Client(args.container, prepared["fixture"], args.idle_seconds, args.max_seconds)
        require(client.identity["sha256"] == runtime["cli"]["sha256"], "Running app-server executable differs from the pinned CLI")
        thread = client.call("thread/start", {"cwd": prepared["fixture"], "ephemeral": False})["thread"]
        client.root = thread["id"]
        client.cwds[client.root] = thread["cwd"]
        hooks = client.call("hooks/list", {"threadId": client.root})
        enrolled = [hook for entry in hooks.get("data", []) for hook in entry.get("hooks", []) if hook.get("pluginId") == "kiss-chris-stack@kiss-chris-stack"]
        require(len(enrolled) == 6 and all(h.get("enabled") and h.get("trustStatus") == "trusted" for h in enrolled), "Six normally trusted current hook definitions are required before launch")
        client.required_hook_sources = {hook["sourcePath"] for hook in enrolled}
        receipt["hooks"] = [{k: h[k] for k in ("key", "currentHash", "trustStatus", "enabled", "eventName", "sourcePath", "displayOrder") if k in h} for h in enrolled]
        receipt["expectedHooks"] = [{k: h[k] for k in ("key", "currentHash", "eventName", "sourcePath", "displayOrder") if k in h} for h in enrolled]
        receipt["hookDefinitionsSha256"] = sha(json.dumps(receipt["hooks"], sort_keys=True).encode())
        prompt = FEATURE_PROMPT.replace("{run_id}", run_id).replace("{thread_id}", client.root).replace("{fixture}", prepared["fixture"]).replace("{plugin}", prepared["plugin"])
        receipt["scenarioSha256"] = sha(FEATURE_PROMPT.encode())
        receipt["promptSha256"] = sha(prompt.encode())
        receipt["measuredSourceSha256"] = sha(Path(__file__).read_bytes())
        client.call("turn/start", {"threadId": client.root, "input": [{"type": "text", "text": prompt}]})
        while not client.goal or client.goal.get("status") != "complete":
            client.observe(client.next())
        require(client.active_goal_seen, "Native active-to-complete transition was not observed")
        completing_turn = client.turns[client.root]
        while not any(e["method"] == "turn/completed" and e.get("params", {}).get("threadId") == client.root and e["params"].get("turnId") == completing_turn for e in client.events):
            client.observe(client.next())
        after = remote_python(args.container, SNAPSHOT, prepared["fixture"])
        receipt.update(assemble(client, prepared, before, after, args.output, run_id), runtime=runtime, appServerProcess=client.identity)
        validate_evidence(receipt)
        docker(args.container, ["python3", "-m", "unittest", "-v", "test_positive_int.py"], cwd=prepared["fixture"])
        docker(args.container, ["python3", "../acceptance_tests.py"], cwd=prepared["fixture"])
        final = remote_python(args.container, SNAPSHOT, prepared["fixture"])
        require(final["files"] == after["files"] and final["feature"] == after["feature"], "Fixture changed after native completion")
        final_hooks = client.call("hooks/list", {"threadId": client.root})
        require([h for entry in final_hooks.get("data", []) for h in entry.get("hooks", []) if h.get("pluginId") == "kiss-chris-stack@kiss-chris-stack"] == enrolled, "Hook definitions or trust changed during the run")
        require(json.loads(docker(args.container, ["python3", "/usr/local/lib/kiss-remote-runtime.py", "check"])) == runtime, "Runtime identity changed during proof")
    except Exception as exc:
        receipt["status"] = "failed"
        receipt["failure"] = {"type": type(exc).__name__, "message": str(exc) if not isinstance(exc, subprocess.CalledProcessError) else "Owned subprocess failed with exit code " + str(exc.returncode)}
        if client:
            receipt.update(events=client.events, rootThreadId=client.root, timedOut=client.timed_out, eof=client.eof, goalObserved=client.goal)
    finally:
        close_job(client, receipt, args, prepared, after)
        receipt["endedAt"] = time.time()
        receipt["elapsed_seconds"] = round(receipt["endedAt"] - receipt["startedAt"], 3)
        (args.output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": receipt["status"], "runId": run_id, "receipt": str(args.output / "receipt.json"), "failure": receipt.get("failure")}), flush=True)
    return 0 if receipt["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
