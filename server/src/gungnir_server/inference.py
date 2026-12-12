"""The inference engine (slice S5; ADRs 0005, 0034, 0043, 0044): ranked hypotheses
from the evidence of an interval and the knowledge base.

Each culprit candidate of a rule gives a hypothesis for each time its leading
symptom is matched, when the rule's conditions hold, every characteristic
symptom besides the impact is matched, pending or unobservable, and no
contradicting symptom is. A hypothesis explains the activity; it harms when
some of its impact is matched as well (ADR 0056). Without its leading symptom
a cause must show its impact and something besides it. Confidence combines
the weights of the matched symptoms as 1 - Π(1 - w) and lowers it by
1 - alpha * w for each missing one; missing impact says nobody was hurt, not
that the cause is wrong, and lowers nothing. The inference engine sees
records, never samples (ADR 0001), and reads no database.
"""

import math
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Protocol

from gungnir_server.evidence import (
    HOST,
    Event,
    Evidence,
    Item,
    Record,
    SeenProcess,
    Value,
    at,
    inside,
    is_host_waiting,
    related,
    shows_harm,
    within,
)
from gungnir_server.params import Params
from gungnir_server.policy import Advisory
from gungnir_server.rules import CONTRADICTING, CULPRIT_CLASS, STRENGTHS, Rule, Symptom

if TYPE_CHECKING:
    from gungnir_server.base import Base

MATCHED, MISSING, PENDING, UNOBSERVABLE = "matched", "missing", "pending", "unobservable"
# Why a rule whose leading symptom was seen gives no hypothesis (ADR 0055).
CONTRADICTED = "contradicted"
CHARACTERISTIC_MISSING = "characteristic missing"
NO_IMPACT = "no impact"
ONLY_IMPACT = "only impact"
BELOW_CUTOFF = "below cut-off"
# Near misses shown at most.
NEAR = 5
# A contradicting symptom that was looked for and not seen.
ABSENT = "absent"
# Order in which symptoms take evidence: the leading symptom, then by strength.
ORDER = (*STRENGTHS, CONTRADICTING)


@dataclass(frozen=True)
class Binding:
    """The entities a hypothesis binds its roles to."""

    culprit: str | None = None
    device: str | None = None
    filesystem: str | None = None


@dataclass(frozen=True)
class Found:
    """What became of one symptom of the rule."""

    symptom: Symptom
    status: str
    item: Item | None = None


@dataclass(frozen=True)
class Hypothesis:
    cause: str
    binding: Binding
    # C' of ADR 0005: ranked and shown by it.
    confidence: float
    # C, before missing symptoms lowered it.
    support: float
    # Where the windows are counted from.
    leading_at: float
    # In the rule's order: the explanation tree below the rule.
    found: tuple[Found, ...]
    rule: Rule
    # The culprit's workload class explains its activity (ADR 0002).
    expected: bool = False
    # Why the gate refused it; None for a hypothesis (ADR 0055).
    rejected: str | None = None
    # Some of its impact is matched: it hurt the others, not only ran.
    harm: bool = True
    # The matched impact that shows it (ADR 0065).
    hurt: tuple[Item, ...] = ()
    culprit_ambiguous: bool = False

    def with_status(self, status: str) -> list[Found]:
        return [f for f in self.found if f.status == status]

    @property
    def matched_symptoms(self) -> int:
        return len({f.symptom for f in self.with_status(MATCHED)})


@dataclass(frozen=True)
class Diagnosis:
    hypotheses: tuple[Hypothesis, ...]
    # Records and events no shown hypothesis uses and expected behavior
    # does not explain.
    unexplained: tuple[Record | Event, ...]
    # Ids of the records the expected behavior layer explains.
    expected: tuple[str, ...]
    # By the impacted resource, when no hypothesis is shown.
    advisories: tuple[Advisory, ...]
    # Causes whose leading symptom was seen but that the gate refused or
    # the cut-off dropped, each with the reason (ADR 0055).
    near: tuple[Hypothesis, ...] = ()
    # Pressure that is the culprits' own waiting, not harm (ADR 0065).
    own: frozenset[Item] = frozenset()

    def causes(self) -> list[str]:
        """Causes in rank order, each once."""
        return list(dict.fromkeys(h.cause for h in self.hypotheses))

    def harmful(self) -> list[Hypothesis]:
        """The hypotheses that hurt: what an incident is about (ADR 0002)."""
        return [h for h in self.hypotheses if h.harm]


class InferenceEngine(Protocol):
    def diagnose(self, evidence: Evidence) -> Diagnosis: ...


class RuleEngine:
    def __init__(self, base: "Base", params: Params) -> None:
        self.base = base
        self.onto = base.ontology
        self.weights = params.strength_weights
        self.alpha = params.penalty_alpha
        self.cutoff = params.hypothesis_cutoff
        self.levels = harm_levels()
        self.own_within = params.own_waiting_within.total_seconds()

    def diagnose(self, ev: Evidence) -> Diagnosis:
        found = [h for rule in self.base.rules.values() for h in self._hypotheses(rule, ev)]
        # Evidence before the interval only supports what reaches into it.
        current = [h for h in found if any(inside(f.item, ev) for f in h.with_status(MATCHED))]
        near = self._near(current)
        shown = sorted(
            (h for h in current if h.rejected is None and h.confidence >= self.cutoff),
            key=lambda h: (
                -h.confidence,
                -h.matched_symptoms,
                -_anomaly_score(h),
                h.cause,
                h.binding.culprit or "",
            ),
        )
        shown = _rank_io_culprits(shown)
        # The host's pressure that a culprit's activity explains is the
        # culprit's own waiting: no cause shows harm by it (ADR 0065).
        own = own_waiting(shown, ev.records, self.own_within)
        shown = [self._hurting(h, ev, own) for h in shown]
        explained = {r.id for r in ev.records if self._explained(r, ev)}
        shown = [replace(h, expected=self._expected(h, explained)) for h in shown]
        used = {f.item for h in shown for f in h.with_status(MATCHED)}
        unexplained = [r for r in ev.records if r not in used and r.id not in explained and inside(r, ev)]
        unexplained += [e for e in ev.events if e not in used and inside(e, ev)]
        hurt = {i for h in shown for i in h.hurt}
        advisories = self._advisories(ev, hurt)
        expected = sorted(r.id for r in ev.records if r.id in explained and inside(r, ev))
        return Diagnosis(tuple(shown), tuple(unexplained), tuple(expected), advisories, near, frozenset(own))

    def _hurting(self, h: Hypothesis, ev: Evidence, own: set[Item]) -> Hypothesis:
        # A group at its own limit is the subject of a cause without a
        # culprit: its waiting is the harm even while it is busy itself.
        lead = next((f.item for f in h.with_status(MATCHED) if f.symptom.leading), None)
        subject = lead.entity if isinstance(lead, Record) and lead.entity != HOST else None
        # Harm before the interval belongs to what was diagnosed then; a
        # long window may bring the cause back, not its old harm.
        hurt = tuple(
            f.item
            for f in h.with_status(MATCHED)
            if f.symptom.impact
            and inside(f.item, ev)
            and not (f.item in own and not (h.binding.culprit is None and _on_subject(f.item, subject)))
            and shows_harm(f.item, h.binding.culprit, ev, self.levels)
        )
        return replace(h, harm=bool(hurt), hurt=hurt)

    def _near(self, current: list[Hypothesis]) -> tuple[Hypothesis, ...]:
        """The best refused candidate of each cause whose leading symptom was
        seen and that gives no hypothesis, most matched symptoms first."""
        best: dict[str, Hypothesis] = {}
        for h in current:
            if h.rejected is None and h.confidence >= self.cutoff:
                continue
            if not any(f.symptom.leading for f in h.with_status(MATCHED)):
                continue
            if h.rejected is None:
                h = replace(h, rejected=BELOW_CUTOFF)
            key = (h.matched_symptoms, h.confidence)
            if h.cause not in best or key > (
                best[h.cause].matched_symptoms,
                best[h.cause].confidence,
            ):
                best[h.cause] = h
        accepted = {h.cause for h in current if h.rejected is None and h.confidence >= self.cutoff}
        ranked = sorted(
            (h for c, h in best.items() if c not in accepted),
            key=lambda h: (-h.matched_symptoms, -h.confidence, h.cause),
        )
        return tuple(ranked[:NEAR])

    # Binding (ADR 0044)

    def _hypotheses(self, rule: Rule, ev: Evidence) -> list[Hypothesis]:
        device = self._most_matched(rule, ev, "device")
        filesystem = self._most_matched(rule, ev, "filesystem")
        candidates = self._culprits(rule, ev)
        out = []
        for culprit in candidates:
            # A candidate comes from evidence anywhere in the look-back; it is
            # named only when its own evidence fits this hypothesis.
            out += [
                h
                for h in self._bound(rule, ev, Binding(culprit, device, filesystem))
                if culprit is None or _culprit_items(h)
            ]
        if not any(h.rejected is None for h in out) and None not in candidates:
            unbound = [
                h for h in self._bound(rule, ev, Binding(None, device, filesystem)) if h.rejected is None
            ]
            if unbound:
                out = unbound
        # An old descendant anywhere in the look-back must not hide a
        # current parent. Prefer depth only after both bindings fit the event.
        return [
            h
            for h in out
            if not any(
                other.rejected is None
                and other.binding.culprit
                and h.binding.culprit
                and other.binding.culprit != h.binding.culprit
                and within(other.binding.culprit, h.binding.culprit)
                and _same_event(h, other)
                for other in out
            )
        ]

    def _bound(self, rule: Rule, ev: Evidence, b: Binding) -> list[Hypothesis]:
        return self._evaluate(rule, ev, b) if self._conditions_hold(rule, ev, b) else []

    def _culprits(self, rule: Rule, ev: Evidence) -> list[str | None]:
        """Groups that match the leading symptom, or any culprit symptom when
        the leading symptom is elsewhere. Depth is resolved after window matching."""
        on_culprit = [m for m in rule.symptoms if m.role == "culprit"]
        if not on_culprit:
            return [None]
        source = [rule.leading] if rule.leading.role == "culprit" else on_culprit
        groups = {
            group
            for m in source
            for item in self._items(m, ev)
            if (group := _group(item)) and self._matches(m, item, Binding(culprit=group))
        }
        return sorted(groups) or [None]

    def _most_matched(self, rule: Rule, ev: Evidence, role: str) -> str | None:
        counts: dict[str, int] = {}
        for m in rule.symptoms:
            if m.role != role:
                continue
            for entity in {item.entity for item in self._items(m, ev) if self._matches(m, item, Binding())}:
                counts[entity] = counts.get(entity, 0) + 1
        return min(counts, key=lambda e: (-counts[e], e)) if counts else None

    def _conditions_hold(self, rule: Rule, ev: Evidence, b: Binding) -> bool:
        def value(name: str) -> str | None:
            if name == CULPRIT_CLASS:
                return ev.group_class.get(b.culprit) if b.culprit else None
            return ev.facts.get(name)

        if any(value(name) not in allowed for name, allowed in rule.requires.items()):
            return False
        return not any(value(name) in banned for name, banned in rule.excludes.items())

    # Matching

    @staticmethod
    def _items(m: Symptom, ev: Evidence) -> tuple[Item, ...]:
        return {"anomaly": ev.records, "value": ev.values, "event": ev.events, "process": ev.processes}[
            m.kind
        ]

    def _matches(self, m: Symptom, item: Item, b: Binding) -> bool:
        if m.kind == "anomaly":
            assert isinstance(item, Record)
            if item.signal not in m.names or item.direction != m.direction:
                return False
            if m.record not in ("any", item.kind) or (m.level is not None and item.level != m.level):
                return False
            if m.detectors and item.detector.split(".")[0] not in m.detectors:
                return False
            return _on(m.role, item.entity, b)
        if m.kind == "value":
            assert isinstance(item, Value)
            if item.signal not in m.names or not _on(m.role, item.entity, b):
                return False
            return item.value <= m.at_most if m.at_most is not None else item.value > m.above
        if m.kind == "event":
            return item.type in m.names
        assert isinstance(item, SeenProcess)
        return item.symptom in m.names and _process_on(m.role, item.group, b)

    def _observable(self, m: Symptom, ev: Evidence) -> bool:
        return any(name not in ev.unobservable for name in m.names)

    # The gate and the confidence (ADR 0043)

    def _evaluate(self, rule: Rule, ev: Evidence, b: Binding) -> list[Hypothesis]:
        """One hypothesis for each time the leading symptom was seen: a build
        at two and another at six are two stretches of activity. Of the
        candidates of one time, a hypothesis beats a refused one."""
        direct = []
        for symptom in rule.symptoms:
            if symptom.sufficient and not symptom.leading:
                anchor = replace(symptom, leading=True, window=None)
                direct += self._evaluate(replace(rule, symptoms=(anchor,)), ev, b)
        leading = rule.leading
        anchors = {
            (
                at(item),
                item.entity
                if leading.role == "others" and isinstance(item, Record) and item.entity != HOST
                else None,
            )
            for item in self._items(leading, ev)
            if self._matches(leading, item, b)
        }
        has_leading = bool(anchors)
        if not has_leading:
            if self._observable(leading, ev):
                return direct
            # Windows then count from the earliest matched symptom.
            times = [
                at(i)
                for m in rule.symptoms
                if not m.leading
                for i in self._items(m, ev)
                if self._matches(m, i, b)
            ]
            if not times:
                return direct
            anchors = {(min(times), None)}
        found = [
            h
            for t0, subject in sorted(anchors)
            for operation in (("read", "write") if rule.same_io_direction else (None,))
            if (h := self._assign(rule, ev, b, t0, has_leading, subject, operation))
        ]
        accepted = [h for h in found if h.rejected is None]
        if accepted:
            return direct + accepted
        return direct + ([max(found, key=lambda h: h.confidence)] if found else [])

    def _assign(
        self,
        rule: Rule,
        ev: Evidence,
        b: Binding,
        t0: float,
        has_leading: bool,
        subject: str | None = None,
        operation: str | None = None,
    ) -> Hypothesis | None:
        """Match the leading symptom first, then by strength. Impact keeps
        every fitting unused item; other symptoms keep the earliest one.
        Each symptom contributes to confidence once, regardless of item count.
        A candidate the gate refuses comes back marked with the reason."""
        used: set = set()
        contradicted = False
        outcome: dict[int, Found] = {}
        impact_items: dict[int, list[Found]] = {}
        order = sorted(
            range(len(rule.symptoms)),
            key=lambda i: (
                not rule.symptoms[i].leading,
                ORDER.index(rule.symptoms[i].strength),
            ),
        )
        for i in order:
            m = rule.symptoms[i]
            lo, hi = m.window or (0, 0)
            if m.sufficient and not m.leading:
                # A standalone event does not establish a different group's impact.
                outcome[i] = Found(m, MISSING)
                continue
            if m.leading and not has_leading:
                outcome[i] = Found(m, UNOBSERVABLE)
                continue
            candidates = (
                ev.overlapping_records(t0 + lo, t0 + hi)
                if m.timing == "overlap"
                else ev.between(m.kind, t0 + lo, t0 + hi)
            )
            fits = [
                item
                for item in candidates
                if item not in used
                and self._matches(m, item, b)
                and (operation is None or _io_operation(item) in (None, operation))
                # A limit's leading group is its subject, not any other
                # group whose pressure or OOM happened nearby.
                and (subject is None or m.role != "others" or _group(item) == subject)
                and (
                    not m.overlaps_leading
                    or (isinstance(item, Record) and (item.end is None or item.end >= t0))
                )
            ]
            if fits and m.strength == CONTRADICTING:
                contradicted = True
            if fits:
                used.add(fits[0])
                outcome[i] = Found(m, MATCHED, fits[0])
                if m.impact and not m.leading and m.strength != CONTRADICTING:
                    used.update(fits)
                    impact_items[i] = [Found(m, MATCHED, item) for item in fits]
            elif not self._observable(m, ev):
                outcome[i] = Found(m, UNOBSERVABLE)
            elif t0 + hi > ev.until:
                outcome[i] = Found(m, PENDING)
            else:
                outcome[i] = Found(m, ABSENT if m.strength == CONTRADICTING else MISSING)
        found = tuple(outcome[i] for i in range(len(rule.symptoms)))

        impact = [f for f in found if f.symptom.impact]
        seen = any(f.status == MATCHED for f in impact)
        harm = any(f.status == MATCHED and shows_harm(f.item, b.culprit, ev, self.levels) for f in impact)
        rejected = None
        if contradicted:
            rejected = CONTRADICTED
        # Without its leading symptom only the impact tells that something happened.
        elif not has_leading and not seen and not all(f.status == UNOBSERVABLE for f in impact):
            rejected = NO_IMPACT
        elif any(
            f.status == MISSING and f.symptom.strength == "characteristic" and not f.symptom.impact
            for f in found
        ):
            rejected = CHARACTERISTIC_MISSING
        # Without its leading symptom a cause must still show something besides the
        # impact, or any impact of the resource would name it.
        elif not has_leading and not any(f.status == MATCHED and not f.symptom.impact for f in found):
            rejected = ONLY_IMPACT
        if rejected and not has_leading:
            return None
        weighed = [f for f in found if f.symptom.strength != CONTRADICTING]
        support = 1 - math.prod(1 - self._weight(f) for f in weighed if f.status == MATCHED)
        confidence = support * math.prod(
            1 - self.alpha * self._weight(f) for f in weighed if f.status == MISSING and not f.symptom.impact
        )
        found = tuple(f for i in range(len(rule.symptoms)) for f in impact_items.get(i, [outcome[i]]))
        return Hypothesis(rule.cause, b, confidence, support, t0, found, rule, rejected=rejected, harm=harm)

    def _weight(self, f: Found) -> float:
        return self.weights[f.symptom.strength]

    # Expected behavior and advisories

    def _explained(self, r: Record, ev: Evidence) -> bool:
        if r.kind == "impact":
            return False
        for e in self.base.expected:
            cls = ev.group_class.get(r.entity) if e.members else r.workload_class
            if cls and e.explains(cls, r.signal, r.direction):
                return True
        return False

    @staticmethod
    def _expected(h: Hypothesis, explained: set[str]) -> bool:
        """Every matched activity record on the culprit is explained."""
        activity = [
            f.item
            for f in h.with_status(MATCHED)
            if f.symptom.role == "culprit" and not f.symptom.impact and isinstance(f.item, Record)
        ]
        return bool(activity) and all(r.id in explained for r in activity)

    def _advisories(self, ev: Evidence, hurt: set[Item]) -> tuple[Advisory, ...]:
        """Advice for each resource with an impact record that no harmful
        hypothesis explains; waiting above its usual level but under the
        impact levels is not harm (ADR 0059)."""
        impacted = {
            self.onto.signals[r.signal].resource
            for r in ev.records
            if inside(r, ev) and r not in hurt and r.signal in self.onto.signals and r.kind == "impact"
        }
        return tuple(a for a in self.base.policy.advisories if a.resource in impacted)


def own_waiting(hypotheses: list[Hypothesis], records: tuple[Record, ...], within: float) -> set[Item]:
    """Waiting that is the culprits' own (ADR 0065): the host's waiting, and
    the pressure of a group that is the culprit of a hypothesis or holds or
    is held by one, when it began within `within` seconds of a culprit's
    leading symptom. A busy program waits for what it overloads; a program
    that ran long before it began to wait was made to by someone else."""
    active = [(h.binding.culprit, h.leading_at) for h in hypotheses if h.binding.culprit]

    def own(r: Record) -> bool:
        for culprit, t0 in active:
            if abs(r.start - t0) > within:
                continue
            if is_host_waiting(r):
                return True
            if r.entity != HOST and "_pressure_" in r.signal and related(r.entity, culprit):
                return True
        return False

    return {r for r in records if own(r)}


def _same_event(a: Hypothesis, b: Hypothesis) -> bool:
    if a.leading_at == b.leading_at:
        return True
    # Hierarchical activity records can open on different ticks. They name
    # the same burst only while their leading records overlap.
    leads = [next((f.item for f in h.with_status(MATCHED) if f.symptom.leading), None) for h in (a, b)]
    left, right = leads
    return (
        isinstance(left, Record)
        and isinstance(right, Record)
        and left.start <= (right.end if right.end is not None else math.inf)
        and right.start <= (left.end if left.end is not None else math.inf)
    )


def _on_subject(item: Item, subject: str | None) -> bool:
    return subject is not None and isinstance(item, Record) and related(item.entity, subject)


def harm_levels() -> dict[str, float]:
    """The noticeable impact level of each pressure of the host (ADR 0065),
    from the shipped impact file; a group's pressure takes its resource's."""
    from gungnir_server.detection.detectors import pressure_levels

    return pressure_levels()


def as_dict(d: Diagnosis) -> dict:
    """The diagnosis with its explanation trees, for JSON."""
    return {
        "hypotheses": [as_hypothesis(h) for h in d.hypotheses],
        "unexplained": [item_dict(i) for i in d.unexplained],
        "expected": list(d.expected),
        "advisories": [{"resource": a.resource, "text": a.text, "source": a.source} for a in d.advisories],
        "near": [{**as_hypothesis(h), "reason": h.rejected} for h in d.near],
    }


def as_hypothesis(h: Hypothesis) -> dict:
    return {
        "cause": h.cause,
        "culprit": h.binding.culprit,
        "device": h.binding.device,
        "filesystem": h.binding.filesystem,
        "confidence": round(h.confidence, 4),
        "preliminary": any(isinstance(f.item, Record) and f.item.preliminary for f in h.with_status(MATCHED)),
        "support": round(h.support, 4),
        "expected": h.expected,
        "harm": h.harm,
        "leading_at": h.leading_at,
        "culprit_ambiguous": h.culprit_ambiguous,
        "culprit_activity_bytes_per_s": _culprit_score(h) if _io_activity_known(h) else None,
        "rule": {"source": h.rule.source, "grade": h.rule.grade},
        "symptoms": [
            {
                "kind": f.symptom.kind,
                "names": list(f.symptom.names),
                "role": f.symptom.role,
                "strength": f.symptom.strength,
                "window": list(f.symptom.window) if f.symptom.window else None,
                "leading": f.symptom.leading,
                "impact": f.symptom.impact,
                "hurting": f.item in h.hurt,
                "overlaps_leading": f.symptom.overlaps_leading,
                "timing": f.symptom.timing,
                "sufficient": f.symptom.sufficient,
                "source": f.symptom.source,
                "status": f.status,
                "evidence": item_dict(f.item) if f.item else None,
            }
            for f in h.found
        ],
    }


def _culprit_items(h: Hypothesis) -> list[Item]:
    return [f.item for f in h.with_status(MATCHED) if f.symptom.role == "culprit" and f.item]


def _io_records(h: Hypothesis) -> list[Record]:
    return [
        i
        for i in _culprit_items(h)
        if isinstance(i, Record) and i.signal in ("cgroup.read_bytes_per_s", "cgroup.write_bytes_per_s")
    ]


def _io_activity_known(h: Hypothesis) -> bool:
    records = _io_records(h)
    return bool(records) and all(
        r.io_activity is not None and math.isfinite(r.io_activity) and r.io_activity >= 0 for r in records
    )


def _rank_io_culprits(shown: list[Hypothesis]) -> list[Hypothesis]:
    groups: dict[tuple, list[int]] = {}
    for i, h in enumerate(shown):
        io = _io_records(h)
        if io:
            key = (
                h.cause,
                h.binding.device,
                h.binding.filesystem,
                h.confidence,
                h.matched_symptoms,
                tuple(sorted({r.signal for r in io})),
            )
            groups.setdefault(key, []).append(i)
    for indices in groups.values():
        pending = list(indices)
        while pending:
            component = [pending.pop(0)]
            for i in list(pending):
                if any(_same_io_event(shown[i], shown[j]) for j in component):
                    component.append(i)
                    pending.remove(i)
            if len(component) < 2:
                continue
            candidates = [shown[i] for i in component]
            scores = {id(h): _culprit_score(h) for h in candidates}
            ordered = sorted(candidates, key=lambda h: (-scores[id(h)], h.binding.culprit or ""))
            for i, h in zip(sorted(component), ordered, strict=True):
                ambiguous = any(
                    other.binding.culprit != h.binding.culprit
                    and (
                        scores[id(h)] == scores[id(other)]
                        or not _io_activity_known(h)
                        or not _io_activity_known(other)
                    )
                    for other in candidates
                )
                shown[i] = replace(h, culprit_ambiguous=ambiguous)
    return shown


def _same_io_event(a: Hypothesis, b: Hypothesis) -> bool:
    def impact(h):
        return {f.item for f in h.with_status(MATCHED) if f.symptom.impact and f.item is not None}

    return _same_event(a, b) or bool(impact(a) & impact(b))


def _anomaly_score(h: Hypothesis) -> float:
    scores = [i.score for i in _culprit_items(h) if isinstance(i, Record) and i.score is not None]
    return max(scores, default=0.0)


def _culprit_score(h: Hypothesis) -> float:
    """Use comparable I/O contribution, never a quiet group's relative outlier score."""
    io = _io_records(h)
    if io:
        effects = [f.item for f in h.with_status(MATCHED) if f.symptom.impact and f.item is not None]
        if not effects:
            effects = [
                f.item
                for f in h.with_status(MATCHED)
                if f.symptom.role == "device" and isinstance(f.item, Record)
            ]
        activity = [
            r.io_activity
            for r in io
            if r.io_activity is not None
            and math.isfinite(r.io_activity)
            and r.io_activity >= 0
            and any(_activity_overlaps(r, effect) for effect in effects)
        ]
        return max(activity, default=0.0)
    return _anomaly_score(h)


def _activity_overlaps(record: Record, effect: Item) -> bool:
    if isinstance(effect, Record):
        return record.start < (effect.end if effect.end is not None else math.inf) and (
            effect.start < (record.end if record.end is not None else math.inf)
        )
    return record.start <= at(effect) < (record.end if record.end is not None else math.inf)


def item_dict(item: Item) -> dict:
    kind = {Record: "record", Value: "value", Event: "event", SeenProcess: "process"}[type(item)]
    fields = {k: v for k, v in item.__dict__.items() if v is not None}
    if isinstance(item, Record) and item.pressure is not None:
        fields["pressure"] = item.pressure.__dict__
    # An event's own type would hide what kind of item it is.
    if isinstance(item, Event):
        fields["event_type"] = fields.pop("type")
    return {"type": kind, **fields}


def _group(item: Item) -> str | None:
    if isinstance(item, SeenProcess):
        return item.group
    if isinstance(item, Record | Value) and item.entity != HOST:
        return item.entity
    return None


def _on(role: str, entity: str, b: Binding) -> bool:
    """A record or value on `entity` is on `role` under the binding; an
    unbound device or filesystem takes any."""
    if role == "host":
        return entity == HOST
    if role == "culprit":
        return entity == b.culprit
    if role == "others":
        return b.culprit is None or not related(entity, b.culprit)
    bound = b.device if role == "device" else b.filesystem
    return bound is None or entity == bound


def _process_on(role: str, group: str | None, b: Binding) -> bool:
    if role == "host":
        return True
    if group is None:
        return False
    if role == "culprit":
        return b.culprit is not None and within(group, b.culprit)
    return b.culprit is None or not related(group, b.culprit)


def _io_operation(item: Item) -> str | None:
    if isinstance(item, Record | Value):
        for operation in ("read", "write"):
            if item.signal.startswith((f"disk.{operation}_", f"cgroup.{operation}_")):
                return operation
    return None
