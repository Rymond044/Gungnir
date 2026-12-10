import json
from dataclasses import replace
from pathlib import Path

import pytest

from gungnir_server import base
from gungnir_server.evidence import Evidence, Pressure, Record
from gungnir_server.inference import RuleEngine, as_dict
from gungnir_server.params import Params


def captured():
    raw = json.loads((Path(__file__).parent / "fixtures/c10-cpu-overlap.json").read_text())
    records = []
    for row in raw["records"]:
        if row["pressure"]:
            p = row["pressure"]
            p["intervals"] = tuple(tuple(span) for span in p["intervals"])
            row["pressure"] = Pressure(**p)
        records.append(Record(**row))
    return Evidence(records=tuple(records), since=raw["since"], until=raw["until"])


def cpu_answers(engine, evidence):
    return [h for h in engine.diagnose(evidence).harmful() if h.cause == "cpu_hog"]


def test_sustained_cpu_state_from_the_failed_c10_still_supports_the_current_hog():
    evidence = captured()
    engine = RuleEngine(base.load(), Params())
    [answer] = cpu_answers(engine, evidence)
    assert answer.binding.culprit.endswith("rollback-culprit.scope")
    explanation = as_dict(engine.diagnose(evidence))
    idle = next(
        s
        for h in explanation["hypotheses"]
        if h["cause"] == "cpu_hog"
        for s in h["symptoms"]
        if s["names"] == ["cpu.idle_ratio"]
    )
    assert idle["status"] == "matched" and idle["timing"] == "overlap"


@pytest.mark.parametrize("relation", ["ended", "future"])
def test_a_state_outside_the_window_is_not_borrowed(relation):
    evidence = captured()
    anchor = next(r.start for r in evidence.records if r.signal == "cgroup.cpu_cores")
    changes = {"end": anchor - 16} if relation == "ended" else {"start": anchor + 31}
    evidence = replace(
        evidence,
        records=tuple(replace(r, **changes) if r.signal == "cpu.idle_ratio" else r for r in evidence.records),
    )
    assert cpu_answers(RuleEngine(base.load(), Params()), evidence) == []


def test_onset_timing_retains_the_original_contract():
    kb = base.load()
    rule = kb.rules["cpu_hog"]
    rule = replace(rule, symptoms=tuple(replace(s, timing="onset") for s in rule.symptoms))
    kb = replace(kb, rules={**kb.rules, "cpu_hog": rule})
    assert cpu_answers(RuleEngine(kb, Params()), captured()) == []
