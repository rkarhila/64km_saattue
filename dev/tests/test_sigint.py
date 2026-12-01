"""SIGINT aliases Scout on the combined event deck."""

from sixtyfivekmconvoy.core import actions as action_mod
from sixtyfivekmconvoy.core.cards import ACTION_CATALOG, EVENT_KIND_RESISTANCE, event_kind
from sixtyfivekmconvoy.core.constants import ActionName
from sixtyfivekmconvoy.core.engine import GameEngine
from sixtyfivekmconvoy.core.models import UnitType


def _seat_logistics_in_zone_ab(engine: GameEngine):
    engine._open_table()
    if engine._unit_pool:
        engine.convoy.units = list(engine._unit_pool)
        engine._unit_pool = []
    engine.setup_complete = True
    for u in engine.convoy.units:
        u.convoy = engine.convoy
        u.engine = engine
    logi = next(u for u in engine.convoy.units if u.unittype == UnitType.LOGISTICS)
    others = [u for u in engine.convoy.units if u is not logi]
    engine.convoy.units = [logi] + others
    assert logi.zone() in ("A", "B")
    return logi


def _sigint_face():
    """Logistics sigint face on action card #6 (Signaalitiedustelu, zone AB, mod 3)."""
    faces = ACTION_CATALOG[6].describe()
    face = next(
        f for f in faces if ActionName.normalize(f["action_name"]) == ActionName.SIGINT
    )
    assert face["zone"] == "AB"
    assert face["troop_type"] == "L"
    return face


def test_sigint_not_unimplemented():
    assert ActionName.SIGINT not in ActionName.UNIMPLEMENTED


def test_sigint_legal_before_scout():
    engine = GameEngine()
    engine.reset(num_players=2, seed=3)
    logi = _seat_logistics_in_zone_ab(engine)
    face = _sigint_face()
    assert not engine.has_scouted_next()
    assert action_mod.why_action_impossible(engine, logi.index(), face) == []


def test_sigint_still_legal_when_queue_fully_revealed():
    engine = GameEngine()
    engine.reset(num_players=2, seed=5)
    logi = _seat_logistics_in_zone_ab(engine)
    assert all(vis for _, vis in engine.event_queue.cards_and_visibilities)
    face = _sigint_face()
    assert action_mod.why_action_impossible(engine, logi.index(), face) == []


def test_resolve_sigint_appends_scout_batch():
    engine = GameEngine()
    engine.reset(num_players=2, seed=9)
    engine.pause_after_actions = False
    logi = _seat_logistics_in_zone_ab(engine)
    before = len(engine.event_queue)

    lines = action_mod.resolve_scout(
        engine,
        logi,
        count=3,
        allowed_queue_codes={action_mod.SCOUT_QUEUE_MAULING},
        verb="sigint",
    )
    assert isinstance(lines, list)
    assert lines
    assert len(engine.event_queue) > before
    assert engine.has_scouted_next()
    kinds = [event_kind(cid) for cid, _ in engine.event_queue.cards_and_visibilities]
    assert kinds.count(EVENT_KIND_RESISTANCE) >= 2


def test_sigint_blocked_after_scout():
    engine = GameEngine()
    engine.reset(num_players=2, seed=11)
    engine.pause_after_actions = False
    logi = _seat_logistics_in_zone_ab(engine)
    action_mod.resolve_scout(engine, logi, count=1, verb="sigint")
    face = _sigint_face()
    why = action_mod.why_action_impossible(engine, logi.index(), face)
    assert any("already scouted" in r for r in why)
