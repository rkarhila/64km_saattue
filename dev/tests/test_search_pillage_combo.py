"""search_pillage_combo officer discard: scout batch then pillage any."""

from sixtyfivekmconvoy.core import actions as action_mod
from sixtyfivekmconvoy.core.cards import (
    EVENT_KIND_PILLAGE,
    EVENT_KIND_RESISTANCE,
    OFFICER_CATALOG,
    event_id_for,
)
from sixtyfivekmconvoy.core.constants import ActionName, ChoiceType
from sixtyfivekmconvoy.core.engine import GameEngine
from sixtyfivekmconvoy.core.models import UnitType


def _seat(engine: GameEngine):
    if engine._unit_pool:
        engine.convoy.units = list(engine._unit_pool)
        engine._unit_pool = []
    engine.setup_complete = True
    for u in engine.convoy.units:
        u.convoy = engine.convoy
        u.engine = engine


def _combo_face():
    officer = OFFICER_CATALOG[7]
    face = officer.get_discard_action_description()
    assert face is not None
    assert ActionName.normalize(face["action_name"]) == ActionName.SEARCH_PILLAGE_COMBO
    return officer, face


def test_search_pillage_combo_not_unimplemented():
    assert ActionName.SEARCH_PILLAGE_COMBO not in ActionName.UNIMPLEMENTED


def test_search_pillage_combo_legal_before_scout():
    engine = GameEngine()
    engine.reset(num_players=2, seed=8)
    _seat(engine)
    unit = next(u for u in engine.convoy.units if u.unittype == UnitType.INFANTRY)
    officer, face = _combo_face()
    unit.officers = [officer]
    assert not engine.has_scouted_next()
    assert action_mod.why_action_impossible(engine, unit.index(), face) == []


def test_resolve_search_pillage_combo_searches_then_pillages():
    engine = GameEngine()
    engine.reset(num_players=2, seed=8)
    engine.pause_after_actions = False
    _seat(engine)
    unit = next(u for u in engine.convoy.units if u.unittype == UnitType.INFANTRY)
    officer, face = _combo_face()
    unit.officers = [officer]
    player = unit.player
    cash_before = player.total_cash

    # Seed a known pillage into the pending prefix so the combo can loot after scout.
    loot = event_id_for(EVENT_KIND_PILLAGE, 3)
    res = event_id_for(EVENT_KIND_RESISTANCE, 19)
    engine.event_queue.cards_and_visibilities = [[loot, True], [res, True]]
    # Put a second resistance near the top of the deck so scout finishes quickly.
    next_res = event_id_for(EVENT_KIND_RESISTANCE, 0)
    engine.event_deck.deck = [next_res] + [
        cid for cid in engine.event_deck.deck if cid != next_res
    ]

    gen = action_mod.resolve_action(engine, unit.index(), face, -1)
    req = next(gen)
    assert req.choicetype == ChoiceType.CHOOSE_PILLAGE_CARD
    assert loot in req.options
    try:
        gen.send([loot])
        raise AssertionError("expected StopIteration")
    except StopIteration as stop:
        summary = stop.value

    assert "ryöstö" in summary or "ei saalista" in summary or "loot" in summary.lower()
    assert officer not in unit.officers
    assert player.total_cash >= cash_before
    assert engine.has_scouted_next()
