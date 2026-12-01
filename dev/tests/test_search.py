"""Search aliases Scout on the combined event deck."""

from sixtyfivekmconvoy.core import actions as action_mod
from sixtyfivekmconvoy.core.cards import (
    ACTION_CATALOG,
    EVENT_KIND_RESISTANCE,
    event_kind,
)
from sixtyfivekmconvoy.core.constants import ActionName
from sixtyfivekmconvoy.core.engine import GameEngine
from sixtyfivekmconvoy.core.models import UnitType


def _seat(engine: GameEngine):
    engine._open_table()
    if engine._unit_pool:
        engine.convoy.units = list(engine._unit_pool)
        engine._unit_pool = []
    engine.setup_complete = True
    for u in engine.convoy.units:
        u.convoy = engine.convoy
        u.engine = engine


def _search_face_card_9():
    faces = ACTION_CATALOG[9].describe()
    face = next(
        f
        for f in faces
        if ActionName.normalize(f["action_name"]) == ActionName.SEARCH
    )
    assert face["troop_type"] == "P"
    assert face["zone"] == "ABCE"
    return face


def test_search_not_unimplemented():
    assert ActionName.SEARCH not in ActionName.UNIMPLEMENTED


def test_card_9_search_legal_when_pillage_queue_empty():
    engine = GameEngine()
    engine.reset(num_players=2, seed=2)
    _seat(engine)
    panzer = next(u for u in engine.convoy.units if u.unittype == UnitType.PANZER)
    face = _search_face_card_9()
    assert not engine.has_scouted_next()
    assert action_mod.why_action_impossible(engine, panzer.index(), face) == []
    assert action_mod.is_action_possible(engine, panzer.index(), face)


def test_search_legal_when_event_queue_fully_revealed():
    engine = GameEngine()
    engine.reset(num_players=2, seed=3)
    _seat(engine)
    panzer = next(u for u in engine.convoy.units if u.unittype == UnitType.PANZER)
    face = _search_face_card_9()
    assert all(vis for _, vis in engine.event_queue.cards_and_visibilities)
    assert action_mod.why_action_impossible(engine, panzer.index(), face) == []
    assert action_mod.is_action_possible(engine, panzer.index(), face)


def test_resolve_search_appends_scout_batch():
    engine = GameEngine()
    engine.reset(num_players=2, seed=4)
    engine.pause_after_actions = False
    _seat(engine)
    panzer = next(u for u in engine.convoy.units if u.unittype == UnitType.PANZER)
    face = _search_face_card_9()
    count = int(face["action_modifier"])
    before = len(engine.event_queue)

    lines = action_mod.resolve_search(engine, panzer, count)
    assert isinstance(lines, list)
    assert lines
    assert len(engine.event_queue) > before
    assert engine.has_scouted_next()
    kinds = [event_kind(cid) for cid, _ in engine.event_queue.cards_and_visibilities]
    assert kinds.count(EVENT_KIND_RESISTANCE) >= 2
    assert kinds[-1] == EVENT_KIND_RESISTANCE


def test_second_search_reports_already_scouted():
    engine = GameEngine()
    engine.reset(num_players=2, seed=6)
    engine.pause_after_actions = False
    _seat(engine)
    panzer = next(u for u in engine.convoy.units if u.unittype == UnitType.PANZER)
    action_mod.resolve_search(engine, panzer, count=2)
    again = action_mod.resolve_search(engine, panzer, count=2)
    assert any("jo tiedossa" in line or "already scouted" in line for line in again)
    face = _search_face_card_9()
    why = action_mod.why_action_impossible(engine, panzer.index(), face)
    assert any("already scouted" in r for r in why)
