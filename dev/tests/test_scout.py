"""Scout action: append the next event batch until a resistance card."""

from sixtyfivekmconvoy.core import actions as action_mod
from sixtyfivekmconvoy.core.cards import (
    ACTION_CATALOG,
    EVENT_KIND_RESISTANCE,
    event_kind,
)
from sixtyfivekmconvoy.core.constants import ActionName
from sixtyfivekmconvoy.core.engine import GameEngine
from sixtyfivekmconvoy.core.models import UnitType


def _seat_front_infantry(engine: GameEngine):
    engine._open_table()
    if engine._unit_pool:
        engine.convoy.units = list(engine._unit_pool)
        engine._unit_pool = []
    engine.setup_complete = True
    for u in engine.convoy.units:
        u.convoy = engine.convoy
        u.engine = engine
    inf = next(u for u in engine.convoy.units if u.unittype == UnitType.INFANTRY)
    others = [u for u in engine.convoy.units if u is not inf]
    engine.convoy.units = [inf] + others
    return inf


def _scout_face():
    """Infantry scout face on action card #10 (Tiedustele, zone A, mod 3)."""
    faces = ACTION_CATALOG[10].describe()
    scout = next(f for f in faces if ActionName.normalize(f["action_name"]) == ActionName.SCOUT)
    assert scout["zone"] == "A"
    assert scout["troop_type"] == "I"
    return scout


def test_scout_not_unimplemented():
    assert ActionName.SCOUT not in ActionName.UNIMPLEMENTED


def test_front_infantry_can_scout_hidden_resistance_on_card_10():
    engine = GameEngine()
    engine.reset(num_players=2, seed=3)
    inf = _seat_front_infantry(engine)
    assert inf.zone() == "A"
    assert not engine.has_scouted_next()

    face = _scout_face()
    assert action_mod.why_action_impossible(engine, inf.index(), face) == []
    assert action_mod.is_action_possible(engine, inf.index(), face)


def test_scout_still_legal_when_no_hidden_cards():
    engine = GameEngine()
    engine.reset(num_players=2, seed=5)
    inf = _seat_front_infantry(engine)
    # Combined queue is already face-up; scout stays legal until a second resistance.
    assert not engine.event_queue.contains_hidden_cards()
    face = _scout_face()
    assert action_mod.why_action_impossible(engine, inf.index(), face) == []


def test_scout_blocked_outside_zone_a():
    engine = GameEngine()
    engine.reset(num_players=2, seed=7)
    inf = _seat_front_infantry(engine)
    others = [u for u in engine.convoy.units if u is not inf]
    engine.convoy.units = others + [inf]
    assert inf.zone() == "E"
    face = _scout_face()
    why = action_mod.why_action_impossible(engine, inf.index(), face)
    assert any("zone" in r for r in why)


def test_resolve_scout_appends_until_next_resistance():
    engine = GameEngine()
    engine.reset(num_players=2, seed=9)
    engine.pause_after_actions = False
    inf = _seat_front_infantry(engine)

    before = len(engine.event_queue)
    assert engine.current_resistance_index() is not None
    assert not engine.has_scouted_next()

    lines = action_mod.resolve_scout(engine, inf, count=3)
    assert isinstance(lines, list)
    assert lines and (":" in lines[0])
    assert len(engine.event_queue) > before
    assert engine.has_scouted_next()
    kinds = [event_kind(cid) for cid, _ in engine.event_queue.cards_and_visibilities]
    assert kinds.count(EVENT_KIND_RESISTANCE) >= 2
    assert kinds[-1] == EVENT_KIND_RESISTANCE
    assert all(vis for _, vis in engine.event_queue.cards_and_visibilities)


def test_second_scout_reports_already_scouted_and_is_illegal():
    engine = GameEngine()
    engine.reset(num_players=2, seed=12)
    engine.pause_after_actions = False
    inf = _seat_front_infantry(engine)
    first = action_mod.resolve_scout(engine, inf, count=1)
    assert engine.has_scouted_next()
    assert first

    second = action_mod.resolve_scout(engine, inf, count=1)
    assert isinstance(second, list)
    assert any("jo tiedossa" in line or "already scouted" in line for line in second)

    face = _scout_face()
    why = action_mod.why_action_impossible(engine, inf.index(), face)
    assert any("already scouted" in r for r in why)


def test_search_and_sigint_alias_the_scout_batch():
    engine = GameEngine()
    engine.reset(num_players=2, seed=15)
    engine.pause_after_actions = False
    inf = _seat_front_infantry(engine)
    before = len(engine.event_queue)

    search_lines = action_mod.resolve_search(engine, inf, count=2)
    assert isinstance(search_lines, list)
    assert engine.has_scouted_next()
    assert len(engine.event_queue) > before

    # Already scouted: SIGINT takes the same path and reports the same block.
    sigint_lines = action_mod.resolve_scout(
        engine,
        inf,
        count=2,
        allowed_queue_codes={action_mod.SCOUT_QUEUE_MAULING},
        verb="sigint",
    )
    assert any("jo tiedossa" in line or "already scouted" in line for line in sigint_lines)
