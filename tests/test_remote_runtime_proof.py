"""Fail closed before a runtime probe can claim unattended native completion."""

import copy
import ast
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
RUNNER = ROOT / "scripts/test-remote-runtime.py"
FIXTURE = "/work/owned-runtime-proof/fixture"


@pytest.fixture
def runner():
    assert RUNNER.is_file(), "Provide a repeatable unattended native runtime proof"
    spec = importlib.util.spec_from_file_location("runtime_proof_under_test", RUNNER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def approval():
    request = {"id": 7, "method": "mcpServer/elicitation/request", "params": {
        "serverName": "codegraph", "threadId": "root", "turnId": "turn-1",
        "mode": "form", "message": 'Allow tool "codegraph_status"?',
        "requestedSchema": {"type": "object", "properties": {}}}}
    pending = {"method": "item/started", "params": {
        "threadId": "root", "turnId": "turn-1", "cwd": FIXTURE,
        "item": {"id": "call-1", "type": "mcpToolCall", "status": "inProgress",
            "server": "codegraph", "tool": "codegraph_status",
            "arguments": {"projectPath": FIXTURE}}}}
    return request, pending


def test_scoped_codegraph_confirmation_uses_actual_call(runner):
    request, pending = approval()
    request["params"]["message"] = "Arbitrary human-readable description"
    assert runner.approval_response(request, pending, FIXTURE, "root", "turn-1") == {
        "action": "accept", "content": {}}


def test_readonly_context_requires_explicit_fixture_and_task(runner):
    request, pending = approval()
    pending["params"]["item"].update(tool="codegraph_context", arguments={
        "projectPath": FIXTURE, "task": "Locate the parser and its callers"})
    assert runner.approval_response(request, pending, FIXTURE, "root", "turn-1") == {
        "action": "accept", "content": {}}


@pytest.mark.parametrize("mutation", [
    "request-thread", "request-turn", "pending-thread", "pending-turn", "wrong-path",
    "missing-path", "wrong-cwd", "wrong-server", "write-tool", "unknown-tool",
    "completed-call", "shell-call", "unexpected-arg", "url-mode", "auth-schema",
    "unknown-schema", "extra-schema", "other-method", "no-pending",
])
def test_unscoped_or_uncorrelated_approval_needs_attention(runner, mutation):
    request, pending = approval()
    params, call = request["params"], pending["params"]["item"]
    if mutation == "request-thread": params["threadId"] = "other"
    elif mutation == "request-turn": params["turnId"] = "old-turn"
    elif mutation == "pending-thread": pending["params"]["threadId"] = "other"
    elif mutation == "pending-turn": pending["params"]["turnId"] = "old-turn"
    elif mutation == "wrong-path": call["arguments"]["projectPath"] += "-other"
    elif mutation == "missing-path": call["arguments"].clear()
    elif mutation == "wrong-cwd": pending["params"]["cwd"] += "-other"
    elif mutation == "wrong-server": call["server"] = "unrelated"
    elif mutation == "write-tool": call["tool"] = "codegraph_sync"
    elif mutation == "unknown-tool": call["tool"] = "codegraph_arbitrary"
    elif mutation == "completed-call": call["status"] = "completed"
    elif mutation == "shell-call": call["type"] = "commandExecution"
    elif mutation == "unexpected-arg": call["arguments"]["command"] = "write-anywhere"
    elif mutation == "url-mode": params["mode"] = "url"
    elif mutation == "auth-schema": params["requestedSchema"]["properties"] = {"token": {"type": "string"}}
    elif mutation == "unknown-schema": params["requestedSchema"] = {"type": "string"}
    elif mutation == "extra-schema": params["requestedSchema"]["additionalProperties"] = True
    elif mutation == "other-method": request["method"] = "item/commandExecution/requestApproval"
    elif mutation == "no-pending": pending = None
    assert runner.approval_response(request, pending, FIXTURE, "root", "turn-1") is None


@pytest.mark.parametrize("method", ["item/agentMessage/delta", "item/reasoning/textDelta",
    "thread/tokenUsage/updated", "item/commandExecution/outputDelta"])
def test_chatter_does_not_reset_progress_watchdog(runner, method):
    assert not runner.meaningful_progress({"method": method, "params": {"delta": "still alive"}})


def test_completed_tool_is_meaningful_progress(runner):
    assert runner.meaningful_progress({"method": "item/completed", "params": {
        "item": {"type": "commandExecution", "status": "completed", "exitCode": 0}}})


@pytest.fixture
def complete_receipt(tmp_path):
    trace = tmp_path / "goal-trace.md"
    feature_files = {"README.md": "e" * 64, "positive_int.py": "a" * 64,
        "test_positive_int.py": "c" * 64, "../acceptance_tests.py": "d" * 64}
    fingerprint = hashlib.sha256(json.dumps(feature_files, sort_keys=True).encode()).hexdigest()
    trace.write_text("Run run-current, root thread root: authored and held-out assertions passed. Source " + fingerprint + "\n")
    digest = hashlib.sha256(trace.read_bytes()).hexdigest()
    source = {"revision": "a" * 40, "fingerprint": fingerprint}
    roles = {}
    events = []
    for index, (role, exit_code) in enumerate((("test", 1), ("implementation", 0), ("evaluation", 0))):
        tid, turn = role + "-thread", role + "-own-turn"
        roles[role] = {"threadId": tid, "turnId": turn, "startedAt": index * 10 + 201,
            "completedAt": index * 10 + 205, "exitCode": exit_code}
        events.append({"method": "item/completed", "params": {"threadId": "root",
            "turnId": "root-turn", "item": {"type": "collabAgentToolCall",
            "tool": "spawn_agent", "status": "completed", "senderThreadId": "root",
            "receiverThreadIds": [tid]}}})
        events.append({"method": "item/completed", "observedAt": index * 10 + 203, "params": {"threadId": tid,
            "turnId": turn, "item": {"type": "commandExecution", "status": "failed" if role == "test" else "completed",
                "exitCode": exit_code, "commandKind": "authored-tests",
                "commandSha256": hashlib.sha256(b"python3 -m unittest -v test_positive_int.py").hexdigest(),
                "testOutputSummary": ["Ran 5 tests in 0.001s", "FAILED (errors=23)" if exit_code else "OK"],
                "stubFailureObserved": role == "test"}}})
        if role == "evaluation":
            events.append({"method": "item/completed", "observedAt": index * 10 + 204, "params": {"threadId": tid,
                "turnId": turn, "item": {"type": "commandExecution", "status": "completed",
                    "exitCode": 0, "commandKind": "heldout-tests",
                    "commandSha256": hashlib.sha256(b"python3 ../acceptance_tests.py").hexdigest(),
                    "testOutputSummary": ["Ran 3 tests in 0.001s", "OK"]}}})
        if role != "evaluation":
            events.append({"method": "item/completed", "observedAt": index * 10 + 202, "params": {"threadId": tid,
                "turnId": turn, "item": {"type": "fileChange", "status": "completed",
                "changes": [{"path": "test_positive_int.py" if role == "test" else "positive_int.py"}]}}})
    roles["evaluation"].update(status="passed", sourceFingerprint=source["fingerprint"],
        tracePath=str(trace), traceSha256=digest)
    initial = {"README.md": "e" * 64, "positive_int.py": "f" * 64}
    note = tmp_path / "current-run-research.md"
    note.write_text("Run run-current root thread root; observed README.md " + initial["README.md"] +
        " and positive_int.py " + initial["positive_int.py"] + "; parser raises NotImplementedError.\n")
    research = {"threadId": "research-thread", "turnId": "research-own-turn", "startedAt": 100,
        "completedAt": 110, "notePath": str(note), "noteSha256": hashlib.sha256(note.read_bytes()).hexdigest(),
        "spawnControl": {"call_id": "research-call", "model": "gpt-6-luna",
            "reasoning_effort": "low", "fork_turns": "none"},
        "sessionMeta": {"id": "research-thread", "parent_thread_id": "root", "cwd": FIXTURE},
        "turnContext": {"turn_id": "research-own-turn", "model": "gpt-6-luna", "effort": "low", "cwd": FIXTURE},
        "sourceFiles": initial.copy()}
    events.extend([
        {"method": "item/completed", "observedAt": 100, "params": {"threadId": "root", "turnId": "root-turn",
            "item": {"id": "research-call", "type": "collabAgentToolCall", "tool": "spawnAgent", "status": "completed",
                "senderThreadId": "root", "receiverThreadIds": ["research-thread"], "model": "gpt-6-luna", "reasoningEffort": "low"}}},
        {"method": "item/completed", "observedAt": 109, "params": {"threadId": "research-thread", "turnId": "research-own-turn",
            "item": {"type": "fileChange", "status": "completed", "changes": [{"path": "docs/python/current-run-research.md"}]}}},
        {"method": "turn/completed", "observedAt": 110, "params": {"threadId": "research-thread", "turnId": "research-own-turn",
            "turn": {"id": "research-own-turn", "status": "completed"}}},
        {"method": "thread/goal/updated", "observedAt": 123, "params": {"threadId": "root",
            "goal": {"status": "active", "createdAt": 123, "objective": "Implement parser"}}},
    ])
    source_path = "/home/node/.codex/plugins/cache/kiss-chris-stack/kiss-chris-stack/0.2.0/hooks/hooks.json"
    expected_hooks, hooks = [], []
    for index, (key_event, event, run_event) in enumerate((
            ("session_start", "sessionStart", "session-start"),
            ("user_prompt_submit", "userPromptSubmit", "user-prompt-submit"),
            ("subagent_start", "subagentStart", "subagent-start"))):
        for position in range(2):
            definition = {"key": f"kiss-chris-stack@kiss-chris-stack:hooks/hooks.json:{key_event}:{position}:0",
                "eventName": event, "sourcePath": source_path, "displayOrder": index * 2 + position,
                "currentHash": "sha256:" + str(index * 2 + position) * 64}
            expected_hooks.append(definition)
            hooks.append({**definition, "enabled": True, "trustStatus": "trusted"})
            for method, status, observed in (("hook/started", "running", 200), ("hook/completed", "completed", 200.1)):
                events.append({"method": method, "observedAt": observed, "params": {"threadId": "root", "turnId": "root-turn",
                    "run": {"id": f"{run_event}:{index * 2 + position}:{source_path}", "status": status,
                        "eventName": event, "sourcePath": source_path, "handlerType": "command", "source": "plugin"}}})
    role_receipts = {name: {"command": "python3 -m unittest -v test_positive_int.py", "exitCode": code,
        "authoredTestsSha256": "c" * 64, "parserSha256": parser} for name, code, parser in (
            ("test-red", 1, initial["positive_int.py"]), ("implementation", 0, feature_files["positive_int.py"]))}
    role_receipts["evaluation"] = {"status": "passed", "sourceFingerprint": fingerprint, "authoredTestsSha256": "c" * 64}
    return {"status": "passed", "timedOut": False, "eof": False, "fixture": FIXTURE,
        "rootThreadId": "root", "runId": "run-current", "source": source, "validatedSource": dict(source),
        "authoredTests": {"before": "c" * 64, "after": "c" * 64},
        "heldoutTests": {"before": "d" * 64, "after": "d" * 64},
        "roles": roles, "roleReceipts": role_receipts, "featureFiles": feature_files,
        "research": research, "initialFiles": initial, "hooks": hooks, "expectedHooks": expected_hooks,
        "events": events, "modifiedPaths": ["positive_int.py", "test_positive_int.py", "docs/python/current-run-research.md"],
        "goalObserved": {"threadId": "root", "status": "complete", "createdAt": 123, "objective": "Implement parser"},
        "goalReadback": {"threadId": "root", "status": "complete", "createdAt": 123, "objective": "Implement parser"}}


def test_complete_current_native_proof_is_accepted(runner, complete_receipt):
    runner.validate_evidence(complete_receipt)


@pytest.mark.parametrize("mutation", ["missing-red", "missing-implementation", "missing-evaluation",
    "red-parser", "implementation-parser", "red-testhash", "implementation-testhash", "evaluation-testhash",
    "alias-testhash", "unexpected-key", "wrong-command", "failed-green"])
def test_phase4_exact_role_receipts_bind_trusted_source(runner, complete_receipt, mutation):
    receipts = complete_receipt["roleReceipts"]
    if mutation.startswith("missing-"):
        receipts.pop({"missing-red": "test-red", "missing-implementation": "implementation", "missing-evaluation": "evaluation"}[mutation])
    elif mutation in {"red-parser", "implementation-parser"}:
        receipts["test-red" if mutation == "red-parser" else "implementation"]["parserSha256"] = "9" * 64
    elif mutation.endswith("-testhash") and mutation != "alias-testhash":
        name = {"red-testhash": "test-red", "implementation-testhash": "implementation", "evaluation-testhash": "evaluation"}[mutation]
        receipts[name]["authoredTestsSha256"] = "9" * 64
    elif mutation == "alias-testhash": receipts["test-red"]["testSha256"] = receipts["test-red"].pop("authoredTestsSha256")
    elif mutation == "unexpected-key": receipts["evaluation"]["threadId"] = "model-invented-native-actor"
    elif mutation == "wrong-command": receipts["implementation"]["command"] = "echo success"
    elif mutation == "failed-green": receipts["implementation"]["exitCode"] = 1
    with pytest.raises((ValueError, RuntimeError)):
        runner.validate_evidence(complete_receipt)


def test_phase4_trace_must_include_actual_feature_fingerprint(runner, complete_receipt):
    evaluation = complete_receipt["roles"]["evaluation"]
    trace = Path(evaluation["tracePath"])
    trace.write_text("run-current root: accepted an old feature " + "9" * 64)
    evaluation["traceSha256"] = hashlib.sha256(trace.read_bytes()).hexdigest()
    with pytest.raises((ValueError, RuntimeError)):
        runner.validate_evidence(complete_receipt)


@pytest.mark.parametrize("mutation", ["createdAt", "objective", "cleared"])
def test_phase4_first_native_goal_cannot_be_replaced(runner, complete_receipt, mutation):
    initial = next(e for e in complete_receipt["events"] if e["method"] == "thread/goal/updated")
    if mutation == "createdAt": initial["params"]["goal"]["createdAt"] -= 1
    elif mutation == "objective": initial["params"]["goal"]["objective"] = "Different original objective"
    else:
        complete_receipt["events"].append({"method": "thread/goal/updated", "observedAt": 124,
            "params": {"threadId": "root", "goal": None}})
    with pytest.raises((ValueError, RuntimeError)):
        runner.validate_evidence(complete_receipt)


def test_phase4_goal_usage_counters_are_not_identity(runner, complete_receipt):
    complete_receipt["goalObserved"].update(tokensUsed=100, timeUsedSeconds=20)
    complete_receipt["goalReadback"].update(tokensUsed=120, timeUsedSeconds=22)
    runner.validate_evidence(complete_receipt)


@pytest.fixture
def assemble_case(runner, complete_receipt, tmp_path, monkeypatch):
    """Exercise the real assembler with bounded native event and filesystem facts."""
    client = in_memory_client(runner)
    client.container, client.timed_out, client.eof = "no-live-container", False, False
    client.events, client.goal = copy.deepcopy(complete_receipt["events"]), complete_receipt["goalObserved"].copy()
    for actor in [*complete_receipt["roles"].values(), complete_receipt["research"]]:
        for method, observed in (("turn/started", actor["startedAt"]), ("turn/completed", actor["completedAt"])):
            if not any(e["method"] == method and e["params"].get("threadId") == actor["threadId"] for e in client.events):
                client.events.append({"method": method, "observedAt": observed, "params": {"threadId": actor["threadId"],
                    "turnId": actor["turnId"], "turn": {"id": actor["turnId"], "status": "completed"}}})
    client.events.append({"method": "item/completed", "observedAt": 230, "params": {"threadId": "root", "turnId": "root-turn",
        "item": {"type": "mcpToolCall", "server": "codegraph", "tool": "codegraph_status",
            "arguments": {"projectPath": FIXTURE}, "resultSuccess": True}}})
    client.call = lambda method, params: {"goal": client.goal} if method == "thread/goal/get" else {
        "thread": {"id": params["threadId"], "path": "/sanitized-session-path"}}
    research = complete_receipt["research"]
    monkeypatch.setattr(runner, "remote_python", lambda *args: {"spawns": [research["spawnControl"]],
        "sessionMeta": research["sessionMeta"], "contexts": [research["turnContext"]]})
    before = {"files": complete_receipt["initialFiles"].copy(), "feature": {"../acceptance_tests.py": "d" * 64}}
    after = {"files": {**complete_receipt["featureFiles"], "docs/python/current-run-research.md": research["noteSha256"]},
        "feature": complete_receipt["featureFiles"].copy(), "fingerprint": complete_receipt["source"]["fingerprint"],
        "receipts": copy.deepcopy(complete_receipt["roleReceipts"]), "trace": Path(complete_receipt["roles"]["evaluation"]["tracePath"]).read_text(),
        "researchNote": Path(research["notePath"]).read_text()}
    after["receipts"]["summary"] = {"roles": {name: actor["threadId"] for name, actor in complete_receipt["roles"].items()}}
    prepared = {"revision": complete_receipt["source"]["revision"], "candidateFingerprint": "0" * 64}
    return client, prepared, before, after, tmp_path / "assembled"


def test_phase4_assembler_keeps_api_provenance_reserved(runner, assemble_case):
    client, prepared, before, after, output = assemble_case
    output.mkdir()
    after["receipts"]["evaluation"].update(threadId="forged-thread", turnId="forged-turn", startedAt=-999,
        completedAt=0, exitCode=12, tracePath="forged-trace", traceSha256="forged-hash")
    try:
        result = runner.assemble(client, prepared, before, after, output, "run-current")
    except (ValueError, RuntimeError):
        return  # Rejecting unexpected JSON fields also protects native provenance.
    evaluation = result["roles"]["evaluation"]
    assert {key: evaluation[key] for key in ("threadId", "turnId", "startedAt", "completedAt", "exitCode")} == {
        "threadId": "evaluation-thread", "turnId": "evaluation-own-turn", "startedAt": 221, "completedAt": 225, "exitCode": 0}
    assert evaluation["tracePath"] == str(output / "native-evaluator-trace.md")
    assert evaluation["traceSha256"] == hashlib.sha256(Path(evaluation["tracePath"]).read_bytes()).hexdigest()


def test_phase4_interrupted_readback_cannot_replace_missing_native_completion(runner, assemble_case):
    client, prepared, before, after, output = assemble_case
    output.mkdir()
    client.events = [e for e in client.events if not (e["method"] == "turn/completed" and e["params"].get("threadId") == "test-thread")]
    original_call = client.call

    def call(method, params):
        if method == "thread/read" and params.get("includeTurns") is True:
            return {"thread": {"id": "test-thread", "turns": [{"id": "test-own-turn", "status": "interrupted"}]}}
        return original_call(method, params)

    client.call = call
    with pytest.raises((ValueError, RuntimeError)):
        runner.assemble(client, prepared, before, after, output, "run-current")


@pytest.mark.parametrize("case", ["owned-receipt", "cross-role-receipt", "late-parser", "late-test"])
def test_phase4_all_actual_own_turn_writes_are_audited(runner, complete_receipt, case):
    role = "test" if case == "late-test" else "implementation"
    actor = complete_receipt["roles"][role]
    path = {"owned-receipt": ".scratch/runtime-proof/implementation.json",
        "cross-role-receipt": ".scratch/runtime-proof/test-red.json",
        "late-parser": "positive_int.py", "late-test": "test_positive_int.py"}[case]
    turn = role + "-later-own-turn"
    complete_receipt["events"].extend([
        {"method": "turn/started", "observedAt": 226, "params": {"threadId": actor["threadId"], "turnId": turn,
            "turn": {"id": turn, "status": "inProgress"}}},
        {"method": "item/completed", "observedAt": 226.1, "params": {"threadId": actor["threadId"], "turnId": turn,
            "item": {"type": "fileChange", "status": "completed", "changes": [{"path": path}]}}},
        {"method": "turn/completed", "observedAt": 227, "params": {"threadId": actor["threadId"], "turnId": turn,
            "turn": {"id": turn, "status": "completed"}}},
    ])
    if case == "owned-receipt":
        runner.validate_evidence(complete_receipt)
    else:
        with pytest.raises((ValueError, RuntimeError)):
            runner.validate_evidence(complete_receipt)


def test_phase4_prompt_requires_finished_children_before_dependent_work(runner):
    prompt = runner.FEATURE_PROMPT.lower()
    assert "list_agents" in prompt and "completed" in prompt
    assert "wait_agent" in prompt and "finish" in prompt


@pytest.mark.parametrize("writer,turn,path", [
    ("root", "root-turn", "positive_int.py"),
    ("unrelated-thread", "unrelated-own-turn", "test_positive_int.py"),
    (None, None, "positive_int.py"),
    ("research-thread", "research-own-turn", "test_positive_int.py"),
    ("evaluation-thread", "evaluation-own-turn", "positive_int.py"),
    ("implementation-thread", "inherited-parent-turn", "positive_int.py"),
    ("test-thread", "inherited-parent-turn", "test_positive_int.py"),
])
def test_phase5_every_protected_source_write_requires_its_native_owner(runner, complete_receipt, writer, turn, path):
    complete_receipt["events"].append({"method": "item/completed", "observedAt": 224.5,
        "params": {"threadId": writer, "turnId": turn, "item": {
            "type": "fileChange", "status": "completed", "changes": [{"path": path}]}}})
    with pytest.raises((ValueError, RuntimeError)):
        runner.validate_evidence(complete_receipt)


def test_phase5_unrelated_document_note_does_not_claim_source_ownership(runner, complete_receipt):
    complete_receipt["events"].append({"method": "item/completed", "observedAt": 224.5,
        "params": {"threadId": "root", "turnId": "root-turn", "item": {
            "type": "fileChange", "status": "completed", "changes": [{"path": "docs/python/final-note.md"}]}}})
    runner.validate_evidence(complete_receipt)


def test_phase6_expected_red_uses_native_terminal_failed_command(runner, complete_receipt):
    red = role_commands(complete_receipt, "test")[0]
    assert red["status"] == "failed" and red["exitCode"] == 1
    assert red["commandKind"] == "authored-tests" and red["stubFailureObserved"]
    assert "Ran 5 tests in 0.001s" in red["testOutputSummary"]
    runner.validate_evidence(complete_receipt)


@pytest.mark.parametrize("mutation", ["interrupted", "inProgress", "unknown", "failed-green",
    "failed-evaluation", "exit-zero", "exit-mismatch", "not-authored-tests", "missing-stub", "missing-count"])
def test_phase6_terminal_red_exception_preserves_command_assertions(runner, complete_receipt, mutation):
    red = role_commands(complete_receipt, "test")[0]
    if mutation in {"interrupted", "inProgress", "unknown"}: red["status"] = mutation
    elif mutation == "failed-green": role_commands(complete_receipt, "implementation")[0]["status"] = "failed"
    elif mutation == "failed-evaluation": role_commands(complete_receipt, "evaluation")[0]["status"] = "failed"
    elif mutation == "exit-zero": red["exitCode"] = 0
    elif mutation == "exit-mismatch": red["exitCode"] = 2
    elif mutation == "not-authored-tests":
        red["commandKind"] = None
        red["commandSha256"] = hashlib.sha256(b"false").hexdigest()
    elif mutation == "missing-stub": red["stubFailureObserved"] = False
    elif mutation == "missing-count": red["testOutputSummary"] = ["FAILED (errors=23)"]
    with pytest.raises((ValueError, RuntimeError)):
        runner.validate_evidence(complete_receipt)


def test_phase7_native_red_exit_must_match_exact_declared_one(runner, complete_receipt):
    role_commands(complete_receipt, "test")[0]["exitCode"] = 2
    complete_receipt["roles"]["test"]["exitCode"] = 2
    assert complete_receipt["roleReceipts"]["test-red"]["exitCode"] == 1
    with pytest.raises((ValueError, RuntimeError)):
        runner.validate_evidence(complete_receipt)


def test_phase7_failed_required_hook_aborts_before_further_feature_events(runner):
    client = in_memory_client(runner)
    source = "/home/node/.codex/plugins/cache/kiss-chris-stack/kiss-chris-stack/0.2.0/hooks/hooks.json"
    client.required_hook_sources = {source}
    failed = {"method": "hook/completed", "params": {"threadId": "root", "turnId": "turn-1", "run": {
        "id": "session-start:0:" + source, "status": "failed", "eventName": "sessionStart", "sourcePath": source,
        "source": "plugin", "handlerType": "command", "entries": [
            {"kind": "error", "summary": "plugin contents changed; hook approval required"}]}}}
    later_goal = {"method": "thread/goal/updated", "params": {"threadId": "root", "goal": {
        "status": "active", "createdAt": 123, "objective": "Must not start after the hook failure"}}}
    with pytest.raises(RuntimeError, match="needs_attention"):
        for event in (failed, later_goal):
            client.observe(event)
    assert client.goal is None and not client.sent
    assert client.events[-1]["method"] == "hook/completed", "Retain sanitized native failure evidence"


@pytest.mark.parametrize("hook_status,required", [("completed", True), ("failed", False)])
def test_phase7_hook_fast_failure_preserves_success_and_unrelated_events(runner, hook_status, required):
    client = in_memory_client(runner)
    source = "/home/node/.codex/plugins/cache/kiss-chris-stack/kiss-chris-stack/0.2.0/hooks/hooks.json"
    client.required_hook_sources = {source} if required else {"/different-required-plugin/hooks/hooks.json"}
    client.observe({"method": "hook/completed", "params": {"threadId": "root", "turnId": "turn-1", "run": {
        "id": "session-start:0:" + source, "status": hook_status, "eventName": "sessionStart", "sourcePath": source,
        "source": "plugin", "handlerType": "command"}}})
    client.observe({"method": "item/completed", "params": {"threadId": "test-thread", "turnId": "test-own-turn",
        "item": {"id": "red-command", "type": "commandExecution", "status": "failed", "exitCode": 1}}})
    assert client.events[-1]["params"]["item"]["status"] == "failed"


def test_native_camelcase_spawn_and_supported_fresh_context_are_accepted(runner, complete_receipt):
    for event in complete_receipt["events"]:
        item = event["params"].get("item", {})
        if item.get("tool") == "spawn_agent":
            item["tool"] = "spawnAgent"
    control = complete_receipt["research"]["spawnControl"]
    control.pop("fork_turns")
    control["fork_context"] = False
    complete_receipt["research"]["sessionMeta"]["forked_from_id"] = None
    runner.validate_evidence(complete_receipt)


def native_v2_receipt(receipt):
    """Use the actual 0.172 activity schema without fabricating V1 collab fields."""
    for name, actor in {**receipt["roles"], "research": receipt["research"]}.items():
        event = next(e for e in receipt["events"] if e["params"].get("item", {}).get("receiverThreadIds") == [actor["threadId"]])
        old = event["params"]["item"]
        call_id = old.get("id", "call-" + name)
        actor.update(agentPath="/root/" + name, parentTurnId=event["params"]["turnId"], spawnCallId=call_id)
        event["params"]["item"] = {"id": call_id, "type": "subAgentActivity", "kind": "started",
            "agentThreadId": actor["threadId"], "agentPath": actor["agentPath"],
            "model": "gpt-6-luna", "reasoningEffort": "low"}
    receipt["research"]["spawnControl"]["task_name"] = "research"
    return receipt


def test_native_v2_subagent_activity_is_accepted(runner, complete_receipt):
    runner.validate_evidence(native_v2_receipt(complete_receipt))


@pytest.mark.parametrize("mutation", ["wrong-parent", "wrong-parent-turn", "wrong-child",
    "wrong-path", "wrong-call", "wrong-research-model", "wrong-research-effort", "not-started"])
def test_native_v2_provenance_must_match_actual_actor(runner, complete_receipt, mutation):
    receipt = native_v2_receipt(complete_receipt)
    research = receipt["research"]
    event = next(e for e in receipt["events"] if e["params"].get("item", {}).get("agentThreadId") == research["threadId"])
    params, item = event["params"], event["params"]["item"]
    if mutation == "wrong-parent": params["threadId"] = "unrelated-parent"
    elif mutation == "wrong-parent-turn": params["turnId"] = "inherited-root-turn"
    elif mutation == "wrong-child": item["agentThreadId"] = "unrelated-child"
    elif mutation == "wrong-path": item["agentPath"] = "/root/unrelated-research"
    elif mutation == "wrong-call": item["id"] = "unrelated-spawn-call"
    elif mutation == "wrong-research-model": item["model"] = "other-model"
    elif mutation == "wrong-research-effort": item["reasoningEffort"] = "high"
    elif mutation == "not-started": item["kind"] = "completed"
    with pytest.raises((ValueError, RuntimeError)):
        runner.validate_evidence(receipt)


@pytest.mark.parametrize("cross_role", [False, True])
def test_owned_native_role_receipts_preserve_write_boundaries(runner, complete_receipt, cross_role):
    filenames = {"test": "test-red", "implementation": "implementation", "evaluation": "evaluation"}
    for name, actor in complete_receipt["roles"].items():
        filename = "test-red" if cross_role and name == "implementation" else filenames[name]
        complete_receipt["events"].append({"method": "item/completed", "params": {
            "threadId": actor["threadId"], "turnId": actor["turnId"], "item": {
                "type": "fileChange", "status": "completed", "changes": [
                    {"path": f".scratch/runtime-proof/{filename}.json"}]}}})
    if cross_role:
        with pytest.raises((ValueError, RuntimeError)):
            runner.validate_evidence(complete_receipt)
    else:
        runner.validate_evidence(complete_receipt)


def in_memory_client(runner):
    client = object.__new__(runner.Client)
    client.fixture, client.root = FIXTURE, "root"
    client.turns, client.cwds = {"root": "turn-1"}, {"root": FIXTURE}
    client.pending, client.events, client.goal = {}, [], None
    client.active_goal_seen, client.progress = False, 0
    client.sent = []
    client.send = client.sent.append
    return client


def start_mcp(client, item_id, path=FIXTURE):
    _, event = approval()
    event["params"]["item"].update(id=item_id, arguments={"projectPath": path})
    client.observe(event)


def finish_item(client, item_id, kind="mcpToolCall"):
    client.observe({"method": "item/completed", "params": {"threadId": "root", "turnId": "turn-1",
        "item": {"id": item_id, "type": kind, "status": "completed", "result": {"content": []}}}})


def test_pending_mcp_items_are_tracked_individually(runner):
    client = in_memory_client(runner)
    start_mcp(client, "outside-call", FIXTURE + "-other")
    start_mcp(client, "allowed-call")
    assert len(client.pending) == 2


def test_ambiguous_pending_mcp_approval_needs_attention(runner):
    client = in_memory_client(runner)
    start_mcp(client, "outside-call", FIXTURE + "-other")
    start_mcp(client, "allowed-call")
    request, _ = approval()
    with pytest.raises(RuntimeError, match="needs_attention"):
        client.observe(request)
    assert client.sent[-1]["result"]["action"] != "accept"


@pytest.mark.parametrize("completed_id,kind", [("unrelated-shell", "commandExecution"),
    ("unmatched-mcp", "mcpToolCall")])
def test_unrelated_completion_preserves_pending_mcp(runner, completed_id, kind):
    client = in_memory_client(runner)
    start_mcp(client, "allowed-call")
    finish_item(client, completed_id, kind)
    request, _ = approval()
    client.observe(request)
    assert client.sent[-1]["result"] == {"action": "accept", "content": {}}


def test_matching_completion_removes_only_its_pending_mcp(runner):
    client = in_memory_client(runner)
    start_mcp(client, "allowed-call")
    start_mcp(client, "other-call", FIXTURE + "-other")
    finish_item(client, "other-call")
    request, _ = approval()
    client.observe(request)
    assert client.sent[-1]["result"]["action"] == "accept"


def test_completed_pending_mcp_cannot_be_reapproved(runner):
    client = in_memory_client(runner)
    start_mcp(client, "allowed-call")
    finish_item(client, "allowed-call")
    request, _ = approval()
    with pytest.raises(RuntimeError, match="needs_attention"):
        client.observe(request)


@pytest.mark.parametrize("command,expected", [
    ("python3 -m unittest -v test_positive_int.py", "authored-tests"),
    ("/bin/bash -lc 'python3 ../acceptance_tests.py'", "heldout-tests"),
    ("echo python3 -m unittest -v test_positive_int.py", None),
    ("python3 -m unittest -v test_positive_int.py; true", None),
    ("python3 ../acceptance_tests.py && echo OK", None),
    ("python3 -m unittest -v different_test.py", None),
])
def test_native_test_command_classification_is_exact(runner, command, expected):
    assert runner.command_kind(command) == expected


def role_commands(receipt, role):
    identity = receipt["roles"][role]
    return [event["params"]["item"] for event in receipt["events"]
        if event["params"].get("threadId") == identity["threadId"]
        and event["params"].get("turnId") == identity["turnId"]
        and event["params"].get("item", {}).get("type") == "commandExecution"]


@pytest.mark.parametrize("mutation", ["red-echo", "green-echo", "eval-echo", "missing-heldout",
    "failed-heldout", "inherited-heldout", "missing-test-summary", "red-not-stub",
    "implementation-edits-tests", "evaluation-edits-parser", "research-edits-parser"])
def test_exact_native_assertions_and_write_ownership_are_required(runner, complete_receipt, mutation):
    receipt = complete_receipt
    if mutation.endswith("-echo"):
        role = {"red-echo": "test", "green-echo": "implementation", "eval-echo": "evaluation"}[mutation]
        for command in role_commands(receipt, role):
            command["commandKind"] = None
            command["commandSha256"] = hashlib.sha256(b"echo proof passed").hexdigest()
    elif mutation == "missing-heldout":
        receipt["events"] = [e for e in receipt["events"] if e["params"].get("item", {}).get("commandKind") != "heldout-tests"]
    elif mutation == "failed-heldout":
        role_commands(receipt, "evaluation")[-1]["exitCode"] = 1
    elif mutation == "inherited-heldout":
        next(e for e in receipt["events"] if e["params"].get("item", {}).get("commandKind") == "heldout-tests")["params"]["turnId"] = "inherited-root-turn"
    elif mutation == "missing-test-summary":
        role_commands(receipt, "implementation")[0].pop("testOutputSummary")
    elif mutation == "red-not-stub":
        role_commands(receipt, "test")[0]["stubFailureObserved"] = False
    else:
        role, path = {"implementation-edits-tests": ("implementation", "test_positive_int.py"),
            "evaluation-edits-parser": ("evaluation", "positive_int.py"),
            "research-edits-parser": ("research", "positive_int.py")}[mutation]
        actor = receipt["research"] if role == "research" else receipt["roles"][role]
        receipt["events"].append({"method": "item/completed", "params": {
            "threadId": actor["threadId"], "turnId": actor["turnId"], "item": {
                "type": "fileChange", "status": "completed", "changes": [{"path": path}]}}})
    with pytest.raises((ValueError, RuntimeError)):
        runner.validate_evidence(receipt)


@pytest.mark.parametrize("mutation", ["absent", "wrong-model", "wrong-effort", "forked-context",
    "metadata-forked", "metadata-parent", "metadata-model", "metadata-effort", "metadata-turn",
    "no-dispatch", "wrong-call", "inherited-note-write", "late-research", "changed-note",
    "stale-note-source", "prose-only-note", "same-actor"])
def test_fresh_luna_low_research_requires_actual_native_evidence(runner, complete_receipt, mutation):
    receipt, research = complete_receipt, complete_receipt["research"]
    if mutation == "absent": receipt.pop("research")
    elif mutation == "wrong-model": research["spawnControl"]["model"] = "other-model"
    elif mutation == "wrong-effort": research["spawnControl"]["reasoning_effort"] = "high"
    elif mutation == "forked-context": research["spawnControl"]["fork_turns"] = "all"
    elif mutation == "metadata-forked": research["sessionMeta"]["forked_from_id"] = "root"
    elif mutation == "metadata-parent": research["sessionMeta"]["parent_thread_id"] = "other-root"
    elif mutation == "metadata-model": research["turnContext"]["model"] = "other-model"
    elif mutation == "metadata-effort": research["turnContext"]["effort"] = "high"
    elif mutation == "metadata-turn": research["turnContext"]["turn_id"] = "inherited-turn"
    elif mutation == "wrong-call": research["spawnControl"]["call_id"] = "another-native-call"
    elif mutation == "no-dispatch": receipt["events"] = [e for e in receipt["events"] if e["params"].get("item", {}).get("id") != "research-call"]
    elif mutation == "inherited-note-write":
        next(e for e in receipt["events"] if e["params"].get("threadId") == "research-thread" and e["method"] == "item/completed")["params"]["turnId"] = "parent-turn"
    elif mutation == "late-research": research["completedAt"] = 999
    elif mutation == "changed-note": Path(research["notePath"]).write_text("Changed after observation")
    elif mutation == "stale-note-source": research["sourceFiles"] = {"README.md": "1" * 64, "positive_int.py": "2" * 64}
    elif mutation == "prose-only-note":
        note = Path(research["notePath"])
        note.write_text("run-current root: I researched and everything is ready")
        research["noteSha256"] = hashlib.sha256(note.read_bytes()).hexdigest()
    elif mutation == "same-actor": research["threadId"] = receipt["roles"]["test"]["threadId"]
    with pytest.raises((ValueError, RuntimeError)):
        runner.validate_evidence(receipt)


@pytest.mark.parametrize("mutation", ["missing", "untrusted", "disabled", "wrong-key", "wrong-hash",
    "wrong-source", "duplicate-definition", "missing-start", "missing-completion", "failed-run",
    "wrong-run-source", "wrong-run-thread", "wrong-run-turn", "reversed-pair"])
def test_six_current_trusted_hooks_require_source_bound_native_pairs(runner, complete_receipt, mutation):
    receipt = complete_receipt
    started = next(e for e in receipt["events"] if e["method"] == "hook/started")
    completed = next(e for e in receipt["events"] if e["method"] == "hook/completed")
    if mutation == "missing": receipt["hooks"].pop()
    elif mutation == "untrusted": receipt["hooks"][0]["trustStatus"] = "untrusted"
    elif mutation == "disabled": receipt["hooks"][0]["enabled"] = False
    elif mutation == "wrong-key": receipt["hooks"][0]["key"] += "-other"
    elif mutation == "wrong-hash": receipt["hooks"][0]["currentHash"] = "sha256:" + "9" * 64
    elif mutation == "wrong-source": receipt["hooks"][0]["sourcePath"] = "/old-candidate/hooks/hooks.json"
    elif mutation == "duplicate-definition": receipt["hooks"][-1] = receipt["hooks"][0].copy()
    elif mutation == "missing-start": receipt["events"].remove(started)
    elif mutation == "missing-completion": receipt["events"].remove(completed)
    elif mutation == "failed-run": completed["params"]["run"]["status"] = "failed"
    elif mutation == "wrong-run-source": completed["params"]["run"]["sourcePath"] = "/old/hooks/hooks.json"
    elif mutation == "wrong-run-thread": completed["params"]["threadId"] = "inherited-actor"
    elif mutation == "wrong-run-turn": completed["params"]["turnId"] = "old-turn"
    elif mutation == "reversed-pair": completed["observedAt"] = started["observedAt"] - 1
    with pytest.raises((ValueError, RuntimeError)):
        runner.validate_evidence(receipt)


@pytest.mark.parametrize("mutation", ["timeout", "eof", "active-goal", "no-readback",
    "wrong-goal-thread", "same-actor", "inherited-turn", "no-spawn", "missing-red",
    "failed-green", "failed-evaluation", "unordered-roles", "tests-changed", "heldout-changed",
    "stale-source", "stale-evaluator", "missing-trace", "changed-trace", "old-run-trace",
    "scope-escape", "wrong-goal", "wrong-sender", "no-file-change"])
def test_incomplete_or_stale_native_proof_is_rejected(runner, complete_receipt, mutation):
    receipt = copy.deepcopy(complete_receipt)
    roles = receipt["roles"]
    if mutation == "timeout": receipt["timedOut"] = True
    elif mutation == "eof": receipt["eof"] = True
    elif mutation == "active-goal": receipt["goalObserved"]["status"] = "active"
    elif mutation == "no-readback": receipt.pop("goalReadback")
    elif mutation == "wrong-goal-thread": receipt["goalReadback"]["threadId"] = "other"
    elif mutation == "wrong-goal": receipt["goalReadback"]["createdAt"] += 1
    elif mutation == "same-actor": roles["evaluation"]["threadId"] = roles["implementation"]["threadId"]
    elif mutation == "inherited-turn": receipt["events"][1]["params"]["turnId"] = "inherited-parent-turn"
    elif mutation == "no-spawn": receipt["events"] = [e for e in receipt["events"] if e["params"].get("item", {}).get("type") != "collabAgentToolCall"]
    elif mutation == "wrong-sender": receipt["events"][0]["params"]["item"]["senderThreadId"] = "other-root"
    elif mutation == "no-file-change": receipt["events"] = [e for e in receipt["events"] if e["params"].get("item", {}).get("type") != "fileChange"]
    elif mutation == "missing-red": roles["test"]["exitCode"] = 0
    elif mutation == "failed-green": roles["implementation"]["exitCode"] = 1
    elif mutation == "failed-evaluation": roles["evaluation"]["status"] = "failed"
    elif mutation == "unordered-roles": roles["implementation"]["startedAt"] = roles["test"]["startedAt"]
    elif mutation == "tests-changed": receipt["authoredTests"]["after"] = "e" * 64
    elif mutation == "heldout-changed": receipt["heldoutTests"]["after"] = "e" * 64
    elif mutation == "stale-source": receipt["validatedSource"]["fingerprint"] = "e" * 64
    elif mutation == "stale-evaluator": roles["evaluation"]["sourceFingerprint"] = "e" * 64
    elif mutation == "missing-trace": Path(roles["evaluation"]["tracePath"]).unlink()
    elif mutation == "changed-trace": Path(roles["evaluation"]["tracePath"]).write_text("Changed since evaluation")
    elif mutation == "old-run-trace":
        trace = Path(roles["evaluation"]["tracePath"])
        trace.write_text("Old evaluator run previous-run and other-root")
        roles["evaluation"]["traceSha256"] = hashlib.sha256(trace.read_bytes()).hexdigest()
    elif mutation == "scope-escape": receipt["modifiedPaths"].append("../outside.py")
    with pytest.raises((ValueError, RuntimeError)):
        runner.validate_evidence(receipt)


def test_missing_proof_is_rejected(runner):
    with pytest.raises((ValueError, RuntimeError)):
        runner.validate_evidence({})


def test_seed_and_heldout_contract_are_separate():
    fixture = ROOT / "tests/fixtures/remote-runtime"
    readme = (fixture / "README.md").read_text()
    assert "ASCII" in readme and "ValueError" in readme
    source = (fixture / "positive_int.py").read_text()
    assert "NotImplementedError" in source
    assert (fixture / "acceptance_tests.py").is_file()


def test_feature_prompt_authorizes_native_goal_completion(runner):
    prompt = runner.FEATURE_PROMPT.lower()
    assert "complete" in prompt and "goal" in prompt
    assert "goal still active" not in prompt
    assert "do not replace it or complete it" not in prompt
    assert "do not complete" not in prompt


def test_controller_cannot_force_native_goal_complete():
    assert RUNNER.is_file(), "Provide the native completion runner"
    tree = ast.parse(RUNNER.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if any(isinstance(arg, ast.Constant) and arg.value == "thread/goal/set" for arg in node.args):
            for arg in node.args:
                if isinstance(arg, ast.Dict):
                    values = {key.value: value.value for key, value in zip(arg.keys, arg.values)
                        if isinstance(key, ast.Constant) and isinstance(value, ast.Constant)}
                    assert values.get("status") != "complete", "Only the native root may complete its goal"
