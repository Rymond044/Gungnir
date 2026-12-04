import importlib
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

PREFIX = "gungnirc120261201T120000000000Z1234"


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scenarios"))
    return importlib.import_module("leak_isolated")


def forbidden(*_args, **_kwargs):
    raise AssertionError("a planning/test path tried to operate the system")


def test_default_cli_and_explicit_plan_never_contact_or_mutate_system(runner, monkeypatch, capsys):
    monkeypatch.setattr(runner, "preflight", forbidden)
    monkeypatch.setattr(runner.subprocess, "run", forbidden)
    monkeypatch.setattr(runner.subprocess, "Popen", forbidden)
    monkeypatch.setattr(runner.demo, "sql", forbidden)
    monkeypatch.setattr(runner.demo, "snapshot", forbidden)
    for flag in ([], ["--plan"], ["--check"], ["--pilot"]):
        monkeypatch.setattr(runner.sys, "argv", ["leak_isolated.py", "laptop", *flag])
        assert runner.main() == 0
        result = json.loads(capsys.readouterr().out)
        assert result["kind"] == "proposal_only" and result["runner_ready"] is False
        assert result["timing_minutes"]["hard_deadline_including_warmup"] == (
            20 if "--pilot" in flag else 390
        )
        if "--pilot" in flag:
            assert result["siblings"]["leak_initial_mib"] == result["siblings"]["leak_cap_mib"]
    monkeypatch.setattr(runner, "cleanup", forbidden)
    monkeypatch.setattr(runner.sys, "argv", ["leak_isolated.py", "laptop", "--plan", "--cleanup", PREFIX])
    with pytest.raises(SystemExit) as stopped:
        runner.main()
    assert stopped.value.code == 2


def test_scope_commands_bind_only_owned_children_to_a_finite_external_supervisor(runner):
    units = runner.names(PREFIX)
    args = runner.scope_command(units["leak"], units["slice"], units["controller"], 390 * 60, ["worker"])
    assert "--slice=" + units["slice"] in args
    assert "--property=BindsTo=" + units["controller"] in args
    assert "--property=RuntimeMaxSec=23400" in args
    assert "--scope" in args
    with pytest.raises(ValueError):
        runner.names("../../user.slice")


def test_workloads_are_not_launched_until_parent_memory_limits_are_verified(runner, monkeypatch, tmp_path):
    parent = tmp_path / "parent"
    parent.mkdir()
    (parent / "memory.max").write_text("999")
    called = []
    obj = runner.Runner("laptop", PREFIX, tmp_path, False)
    monkeypatch.setattr(obj, "launch", lambda role, *_a: called.append(role))
    monkeypatch.setattr(runner, "owned_path", lambda _: parent)
    monkeypatch.setattr(runner, "swap_devices", lambda: [{"node": "/dev/test", "id": "8:0"}])
    monkeypatch.setattr(runner.demo, "command", lambda _: "")
    with pytest.raises(RuntimeError, match="parent limit"):
        obj.run()
    assert called == ["anchor"]


def test_cleanup_attempts_all_owned_units_even_if_one_stop_fails(runner, monkeypatch, tmp_path):
    stopped = []

    def command(args, **_kwargs):
        if "stop" in args:
            stopped.append(args[-1])
            if args[-1].endswith("-leak.scope"):
                raise OSError("simulated stop failure")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(runner.subprocess, "run", command)
    monkeypatch.setattr(runner, "properties", lambda _: {"ActiveState": "inactive"})
    with pytest.raises(RuntimeError, match="cleanup failed"):
        runner.cleanup(PREFIX, tmp_path)
    assert len(stopped) == 4
    assert json.loads((tmp_path / "result.json").read_text())["passed"] is False
    assert json.loads((tmp_path / "cleanup.json").read_text())["remaining_units_or_errors"]


def test_cleanup_is_idempotent_for_unloaded_units(runner, monkeypatch, tmp_path):
    monkeypatch.setattr(runner.subprocess, "run", lambda *_a, **_k: SimpleNamespace(returncode=0))
    monkeypatch.setattr(runner, "properties", lambda _: {"ActiveState": "inactive"})
    runner.cleanup(PREFIX, tmp_path)
    runner.cleanup(PREFIX, tmp_path)
    assert json.loads((tmp_path / "cleanup.json").read_text())["remaining_units_or_errors"] == []


def test_interrupted_result_write_preserves_previous_json(runner, monkeypatch, tmp_path):
    result = tmp_path / "result.json"
    result.write_text('{"passed": false, "error": "previous"}')

    def interrupted(*_args, **_kwargs):
        raise OSError("interrupted before atomic replacement")

    monkeypatch.setattr(Path, "replace", interrupted)
    with pytest.raises(OSError, match="atomic replacement"):
        runner.write(result, {"passed": True})
    assert json.loads(result.read_text())["error"] == "previous"


@pytest.mark.parametrize("broken", ["", "{", "[]"])
def test_cleanup_recovers_invalid_result_as_failure(runner, monkeypatch, tmp_path, broken):
    (tmp_path / "result.json").write_text(broken)
    monkeypatch.setattr(runner.subprocess, "run", lambda *_a, **_k: SimpleNamespace(returncode=0))
    monkeypatch.setattr(runner, "properties", lambda _: {"ActiveState": "inactive"})
    runner.cleanup(PREFIX, tmp_path)
    assert json.loads((tmp_path / "result.json").read_text())["passed"] is False


def test_missing_psi_is_not_zero_waiting_and_does_not_allow_a_pass(runner, tmp_path):
    with pytest.raises(FileNotFoundError):
        runner.demo.pressure(tmp_path / "memory.pressure")
    assert runner.independent_windows([], {"applied_at": None}) == (None, None)


def test_independent_comparison_uses_actual_verification_timestamp_and_requires_coverage(runner):
    action = {
        "applied_at": datetime.fromtimestamp(100, UTC).isoformat(),
        "verified_at": datetime.fromtimestamp(250, UTC).isoformat(),
        "verify_after": "00:02:00",
    }
    rows = [{"time": t, "memory": t * 200000} for t in range(70, 101, 5)]
    rows += [{"time": t, "memory": 25000000 + (t - 220) * 10000} for t in range(220, 251, 5)]
    before, after = runner.independent_windows(rows, action)
    assert before == pytest.approx(0.20) and after == pytest.approx(0.01)
    assert runner.independent_windows([r for r in rows if r["time"] not in (230, 235)], action)[1] is None


def test_systemd_exec_arguments_quote_workspace_spaces_and_expansions(runner):
    text = runner.quoted_exec(["/usr/bin/python3", "/path with spaces/script.py", "$x%y"])
    assert '"/path with spaces/script.py"' in text and '"$$x%%y"' in text


def test_io_verification_rejects_missing_or_unlimited_device_caps(runner, tmp_path):
    devices = [{"node": "/dev/test", "id": "8:0"}]
    path = tmp_path / "io.max"
    path.write_text("8:0 rbps=max wbps=50000000\n")
    with pytest.raises(RuntimeError, match="I/O limits"):
        runner.verify_io_limits(tmp_path, devices)
    path.write_text("8:0 rbps=100000000 wbps=50000000\n")
    runner.verify_io_limits(tmp_path, devices)


def test_shared_ancestor_limits_cannot_be_ignored_when_host_ram_is_free(runner, monkeypatch, tmp_path):
    root = tmp_path / "cgroup"
    user = root / "user"
    parent = user / "test.slice"
    parent.mkdir(parents=True)
    monkeypatch.setattr(runner, "CGROUP", root)
    (user / "memory.max").write_text("100")
    (user / "memory.current").write_text("80")
    with pytest.raises(RuntimeError, match="ancestor headroom"):
        runner.ancestor_headroom(parent, 30, 0)
    runner.ancestor_headroom(parent, 10, 0)
    (user / "memory.high").write_text("85")
    with pytest.raises(RuntimeError, match="ancestor headroom"):
        runner.ancestor_headroom(parent, 10, 0)


def test_accepted_cause_is_retained_until_a_late_timer_rollback(runner, monkeypatch, tmp_path):
    obj = runner.Runner("laptop", PREFIX, tmp_path, False)
    target = "user/" + obj.units["leak"]
    monkeypatch.setattr(runner.demo, "snapshot", lambda *_: {"lag": 0, "seen_age": 0, "records": []})
    proposal = {
        "id": 9,
        "hypothesis_id": 7,
        "target": target,
        "action": "memory_high",
        "cause": "memory_leak",
        "parameter": {"share": 1.0, "signal": "cgroup.mem_bytes"},
    }
    responses = iter(
        [
            {"actions": [], "proposals": [proposal], "log": []},
            [{"id": 7, "cause": "memory_leak", "culprit": target}],
            {
                "actions": [
                    {"proposal_id": 9, "target": target, "action": "memory_high", "state": "reverted"}
                ],
                "proposals": [proposal],
                "log": [],
            },
            [],
        ]
    )
    monkeypatch.setattr(runner.demo, "sql", lambda _: next(responses))
    obj.observe()
    obj.observe()
    assert obj.action["state"] == "reverted"
    assert obj.accepted_hypotheses == {7}


@pytest.mark.parametrize("wrong", [None, "diagnosis", "target", "share", "signal", "action"])
def test_equivalent_proposal_keeps_diagnosis_and_action_checks_separate(runner, monkeypatch, tmp_path, wrong):
    obj = runner.Runner("laptop", PREFIX, tmp_path, True)
    target = "user/" + obj.units["leak"]
    proposal = {
        "id": 9,
        "hypothesis_id": 8,
        "target": target,
        "action": "memory_high",
        "cause": "swap_io",
        "parameter": {"share": 1.0, "signal": "cgroup.mem_bytes"},
    }
    expected = {"id": 7, "cause": "memory_hog", "culprit": target}
    if wrong == "diagnosis":
        expected["culprit"] = "user/other.scope"
    elif wrong == "target":
        proposal["target"] = "user/other.scope"
    elif wrong in ("share", "signal"):
        proposal["parameter"][wrong] = 0.5 if wrong == "share" else "cgroup.cpu_cores"
    elif wrong == "action":
        proposal["action"] = "cpu_max"
    replies = iter(
        [
            {
                "actions": [
                    {"proposal_id": 9, "target": target, "action": "memory_high", "state": "reverted"}
                ],
                "proposals": [proposal],
                "log": [],
            },
            [expected, {"id": 8, "cause": "swap_io", "culprit": target}],
        ]
    )
    monkeypatch.setattr(runner.demo, "snapshot", lambda *_: {"lag": 0, "seen_age": 0, "records": []})
    monkeypatch.setattr(runner.demo, "sql", lambda _: next(replies))
    if wrong:
        with pytest.raises(RuntimeError):
            obj.observe()
    else:
        obj.observe()
        assert obj.cause_seen and obj.action["state"] == "reverted"
        assert obj.proposal_cause == "swap_io"
