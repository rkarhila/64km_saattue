"""Focused coverage for the combined event deck / queue."""

from __future__ import annotations

from sixtyfivekmconvoy.core import actions as action_mod
from sixtyfivekmconvoy.core import config as game_config
from sixtyfivekmconvoy.core.cards import (
    EVENT_KIND_MAULING,
    EVENT_KIND_PILLAGE,
    EVENT_KIND_RESISTANCE,
    ResistanceCard,
    event_id_for,
    event_kind,
)
from sixtyfivekmconvoy.core.constants import ChoiceType
from sixtyfivekmconvoy.core.engine import GameEngine
from sixtyfivekmconvoy.core.models import Resistance, Unit, UnitType


def _seat(engine: GameEngine, n: int = 2) -> Unit:
    engine.pause_after_actions = False
    engine._open_table()
    if engine._unit_pool:
        engine.convoy.units = list(engine._unit_pool)
        engine._unit_pool = []
    engine.setup_complete = True
    for u in engine.convoy.units:
        u.convoy = engine.convoy
        u.engine = engine
    units = list(engine.convoy.units[:n])
    while len(units) < n:
        unit = Unit(engine.players[0], UnitType.INFANTRY)
        unit.convoy = engine.convoy
        unit.engine = engine
        units.append(unit)
    engine.convoy.units = units
    return units[0]


def _eid(kind: str, source: int) -> int:
    return event_id_for(kind, source)


def _drive(gen):
    """Auto-answer choice requests until the generator finishes."""
    try:
        req = next(gen)
    except StopIteration as stop:
        return stop.value
    while True:
        if req.choicetype == ChoiceType.CHOOSE_CARDS_TO_DISCARD:
            pick = list(req.options)[: req.num_choices]
        elif req.options:
            pick = list(req.options)[: max(1, req.num_choices)]
        else:
            pick = [0]
        try:
            req = gen.send(pick)
        except StopIteration as stop:
            return stop.value


def _finish_after(gen, first_pick):
    """Send the first pick, then auto-drive any follow-up choices."""
    try:
        req = gen.send(first_pick)
    except StopIteration as stop:
        return stop.value
    while True:
        if req.choicetype == ChoiceType.CHOOSE_CARDS_TO_DISCARD:
            pick = list(req.options)[: req.num_choices]
        elif req.options:
            pick = list(req.options)[: max(1, req.num_choices)]
        else:
            pick = [0]
        try:
            req = gen.send(pick)
        except StopIteration as stop:
            return stop.value


def test_open_table_fills_until_resistance_all_visible():
    engine = GameEngine()
    engine.reset(num_players=2, seed=2)
    _seat(engine)
    assert engine.event_queue.cards_and_visibilities
    assert all(vis for _, vis in engine.event_queue.cards_and_visibilities)
    assert (
        event_kind(engine.event_queue.cards_and_visibilities[-1][0])
        == EVENT_KIND_RESISTANCE
    )
    assert engine.current_resistance_index() == len(engine.event_queue) - 1
    assert engine.resistance.active
    assert (
        engine.event_queue
        is engine.resistance_queue
        is engine.mauling_queue
        is engine.pillage_queue
    )


def test_scout_appends_second_resistance_behind_first():
    engine = GameEngine()
    engine.reset(num_players=2, seed=5)
    unit = _seat(engine)
    first_idx = engine.current_resistance_index()
    assert first_idx is not None
    first_id = engine.event_queue.cards_and_visibilities[first_idx][0]
    before = len(engine.event_queue)

    lines = action_mod.resolve_scout(engine, unit, count=1)
    assert isinstance(lines, list) and lines
    assert engine.has_scouted_next()
    assert len(engine.event_queue) > before
    kinds = [event_kind(cid) for cid, _ in engine.event_queue.cards_and_visibilities]
    res_indices = [i for i, kind in enumerate(kinds) if kind == EVENT_KIND_RESISTANCE]
    assert len(res_indices) >= 2
    assert res_indices[0] == first_idx
    assert engine.event_queue.cards_and_visibilities[first_idx][0] == first_id
    assert kinds[-1] == EVENT_KIND_RESISTANCE


def test_pillage_any_respects_modifier_cap():
    engine = GameEngine()
    engine.reset(num_players=2, seed=7)
    unit = _seat(engine)
    p0 = _eid(EVENT_KIND_PILLAGE, 3)
    p1 = _eid(EVENT_KIND_PILLAGE, 4)
    p2 = _eid(EVENT_KIND_PILLAGE, 5)
    maul = _eid(EVENT_KIND_MAULING, 27)
    res = _eid(EVENT_KIND_RESISTANCE, 19)
    engine.event_queue.cards_and_visibilities = [
        [p0, True],
        [maul, True],
        [p1, True],
        [p2, True],
        [res, True],
    ]
    gen = action_mod._resolve_pillage(engine, unit, modifier=2)
    req = next(gen)
    assert req.choicetype == ChoiceType.CHOOSE_PILLAGE_CARD
    assert req.num_choices == 2
    assert set(req.options) == {p0, p1, p2}
    taken = _finish_after(gen, [p2, p0])
    # Returned order is front-to-back among the picks.
    assert [card["id"] for card in taken] == [p0, p2]
    assert [cid for cid, _ in engine.event_queue.cards_and_visibilities] == [
        maul,
        p1,
        res,
    ]


def test_mode_c_leading_maulings_drain_pillage_blocks(monkeypatch):
    monkeypatch.setattr(game_config, "MAULING_RESOLVE_MODE", "c")
    engine = GameEngine()
    engine.reset(num_players=2, seed=8)
    _seat(engine)
    m0 = _eid(EVENT_KIND_MAULING, 27)
    m1 = _eid(EVENT_KIND_MAULING, 28)
    pill = _eid(EVENT_KIND_PILLAGE, 3)
    res = _eid(EVENT_KIND_RESISTANCE, 19)
    engine.event_queue.cards_and_visibilities = [
        [m0, True],
        [m1, True],
        [pill, True],
        [res, True],
    ]
    engine.resistance = Resistance(engine.event_queue.describe(3), engine)

    _drive(engine.resolve_maulings_for_mode())
    assert [cid for cid, _ in engine.event_queue.cards_and_visibilities] == [pill, res]

    # Pillage at front blocks further mauling drain in mode c.
    engine.event_queue.cards_and_visibilities = [
        [pill, True],
        [m0, True],
        [res, True],
    ]
    _drive(engine.resolve_maulings_for_mode())
    assert [cid for cid, _ in engine.event_queue.cards_and_visibilities] == [
        pill,
        m0,
        res,
    ]


def test_mode_a_resolves_maulings_behind_pillage(monkeypatch):
    monkeypatch.setattr(game_config, "MAULING_RESOLVE_MODE", "a")
    engine = GameEngine()
    engine.reset(num_players=2, seed=9)
    _seat(engine)
    pill = _eid(EVENT_KIND_PILLAGE, 3)
    maul = _eid(EVENT_KIND_MAULING, 27)
    res = _eid(EVENT_KIND_RESISTANCE, 19)
    engine.event_queue.cards_and_visibilities = [
        [pill, True],
        [maul, True],
        [res, True],
    ]
    engine.resistance = Resistance(engine.event_queue.describe(2), engine)

    _drive(engine.resolve_maulings_for_mode())
    assert [cid for cid, _ in engine.event_queue.cards_and_visibilities] == [pill, res]


def test_mode_b_resolves_mauling_when_it_becomes_front(monkeypatch):
    monkeypatch.setattr(game_config, "MAULING_RESOLVE_MODE", "b")
    engine = GameEngine()
    engine.reset(num_players=2, seed=10)
    unit = _seat(engine)
    pill = _eid(EVENT_KIND_PILLAGE, 3)
    maul = _eid(EVENT_KIND_MAULING, 27)
    res = _eid(EVENT_KIND_RESISTANCE, 19)
    engine.event_queue.cards_and_visibilities = [
        [pill, True],
        [maul, True],
        [res, True],
    ]
    engine.resistance = Resistance(engine.event_queue.describe(2), engine)

    gen = action_mod._resolve_pillage(engine, unit, modifier=1)
    next(gen)
    taken = _finish_after(gen, [pill])
    assert [card["id"] for card in taken] == [pill]
    assert [cid for cid, _ in engine.event_queue.cards_and_visibilities] == [res]


def test_destroyed_scouted_skips_eor_damage():
    engine = GameEngine()
    engine.reset(num_players=2, seed=11)
    _seat(engine, n=3)

    res0 = _eid(EVENT_KIND_RESISTANCE, 19)
    res1 = _eid(EVENT_KIND_RESISTANCE, 0)
    engine.event_queue.cards_and_visibilities = [[res0, True], [res1, True]]
    engine.resistance = Resistance(
        {
            "name": "Kaatunut",
            "effect": {
                "ambush_damage": "0",
                "ambush_target": "A",
                "resistance_damage": "3",
                "loot": 0,
                "durability": 0,
                "cash_for_destroying": 0,
            },
        },
        engine,
    )
    engine.resistance.active = False
    engine.resistance.status = "destroyed"
    assert engine.has_scouted_next()

    before_msgs = list(engine.messages)
    _drive(engine._resolve_end_of_round_events())
    assert engine.resistance.active
    assert engine.resistance.name != "Kaatunut"
    # Scouted promote path: no fill-then-strike for a freshly drawn card.
    joined = "\n".join(engine.messages[len(before_msgs) :])
    assert "Isku" not in joined


def test_destroyed_unscouted_fill_does_eor_damage():
    engine = GameEngine()
    engine.reset(num_players=2, seed=12)
    _seat(engine, n=3)

    fallen = _eid(EVENT_KIND_RESISTANCE, 19)
    engine.event_queue.cards_and_visibilities = [[fallen, True]]
    engine.resistance = Resistance(
        {
            "name": "Kaatunut",
            "effect": {
                "ambush_damage": "0",
                "ambush_target": "A",
                "resistance_damage": "0",
                "loot": 0,
                "durability": 0,
                "cash_for_destroying": 0,
            },
        },
        engine,
    )
    engine.resistance.active = False
    engine.resistance.status = "destroyed"

    card = ResistanceCard(
        902,
        "Isku",
        {
            "ambush_attack": "",
            "ambush_damage": "0",
            "ambush_target": "A1",
            "resistance_attack": "Tuli",
            "resistance_damage": "2",
            "loot": 0,
            "durability": 2,
            "cash_for_destroying": 0,
            "target": "A1",
        },
    )
    eid = _eid(EVENT_KIND_RESISTANCE, 902)
    engine.event_deck.names_and_effects[eid] = card
    engine.event_deck.deck = [eid]
    engine.event_deck.discard.clear()
    assert not engine.has_scouted_next()

    before_msgs = list(engine.messages)
    _drive(engine._resolve_end_of_round_events())
    assert engine.resistance.name == "Isku"
    joined = "\n".join(engine.messages[len(before_msgs) :])
    assert "saa 2 vahinkoa" in joined or "2 vahinkoa" in joined
