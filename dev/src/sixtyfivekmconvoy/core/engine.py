"""Pure game engine with ChoiceRequest yield protocol."""

from __future__ import annotations

import itertools
import random
from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Any, Generator

from sixtyfivekmconvoy.rl.events import (
    EVENT_ACTION,
    EVENT_CASH,
    EVENT_DAMAGE,
    EVENT_PLACE,
    EVENT_PROMOTE,
    EVENT_REVEAL,
    EVENT_ROUND,
    EVENT_WINDOW,
    event_from_detail,
    make_event,
)

# card_display imported lazily in choice builders to avoid cycles

from . import actions as action_mod
from .cards import (
    ACTION_CATALOG,
    DAMAGE_CATALOG,
    EVENT_CATALOG,
    EVENT_KIND_MAULING,
    EVENT_KIND_PILLAGE,
    EVENT_KIND_RESISTANCE,
    HIT_DECKS,
    MAULING_CATALOG,
    OFFICER_CATALOG,
    PILLAGE_CATALOG,
    RESISTANCE_CATALOG,
    CardDeck,
    CardQueue,
    event_id_for,
    event_kind,
    parse_event_id,
    select_resistance_deck,
)
from .config import CARDS_TO_DEAL, CARDS_TO_DEAL_FIRST_ROUND
from .constants import (
    ActionName,
    ChoiceType,
    MIN_PLAYER_CARD_LIMIT,
    UNIT_TYPE_LETTER,
    UNIT_TYPE_STR,
)
from .i18n import t, tf, unit_type_label
from .log_text import frustration_line, one_line, player_log_name, raha
from .models import Convoy, Player, Resistance, Unit, UnitType
from .setup_layouts import (
    PLACEMENT_ORDER_NAMES,
    PLACEMENT_ORDERS,
    pattern_for_players,
    placement_troops,
    slots_for_player,
)
from .stats import EpisodeStats
from .view import player_view


def _mauling_source_id(event_id: int | None) -> int | None:
    if event_id is None:
        return None
    try:
        kind, source = parse_event_id(int(event_id))
    except ValueError:
        return int(event_id)
    return source if kind == EVENT_KIND_MAULING else int(event_id)


@dataclass
class ChoiceRequest:
    player_id: str
    choicetype: ChoiceType
    options: list[Any]
    num_choices: int = 1
    description: str = ""
    payload: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict:
        data = {
            "choicetype": int(self.choicetype),
            "options": self.options,
            "num_choice": self.num_choices,
            "description": self.description,
            "player_id": self.player_id,
        }
        if self.payload:
            data["payload"] = self.payload
        return data

    def legal_action_vectors(self) -> list[list[int]]:
        """Enumerate valid choice vectors for the PettingZoo action mask."""
        opts = list(self.options)
        n = self.num_choices
        if n <= 0:
            return [[]]
        if n == 1:
            return [[o] for o in opts]
        indices = range(len(opts))
        # The table UI still answers with a troop triple. The learner's
        # request uses num_choices=1 and is handled above.
        if self.choicetype == ChoiceType.PLACE_UNITS:
            return [list(p) for p in itertools.permutations(opts)]
        # Card-to-unit assignment is ordered; discards/cash-in are unordered.
        ordered = self.choicetype in (
            ChoiceType.CHOOSE_CARD,
            ChoiceType.CHOOSE_ACTION,
            ChoiceType.REORDER_SCOUTED_CARDS,
        )
        vectors: list[list[int]] = []
        # Stop at the mask cap. Building every permutation first can
        # allocate millions of vectors for one choice.
        source = (
            itertools.permutations(indices, n)
            if ordered
            else itertools.combinations(indices, n)
        )
        for picked in source:
            vectors.append([opts[i] for i in picked])
            if len(vectors) >= 256:
                break
        return vectors or [[]]


@dataclass
class StepResult:
    terminal: bool = False
    message: str | None = None
    ranking: list[dict] | None = None


@dataclass
class Rounds:
    stages = {
        0: "Deal cards",
        1: "Place actions",
        2: "Actions round",
        3: "Advance convoy",
        4: "Mauling",
        5: "Bookkeeping",
    }

    count: int = 0
    stage: int = -1

    def next_round(self) -> None:
        self.count += 1
        self.stage = -1

    def next_stage(self) -> str | None:
        self.stage += 1
        return self.stages.get(self.stage)


class GameEngine:
    """Authoritative rules engine. No I/O — adapters drive choices via step()."""

    def __init__(self) -> None:
        self.human_seat = 0
        self.pause_after_actions = True
        self.current_action_index = 0
        self.acting_unit_index: int | None = None
        self.players: list[Player] = []
        self.convoy: Convoy | None = None  # type: ignore[assignment]
        self.resistance = Resistance(None)
        self.rounds: Rounds | None = None
        self.terminal = False
        self.stats = EpisodeStats()
        self.rng = random.Random()
        self._pending: ChoiceRequest | None = None
        self._gen: Generator[ChoiceRequest, list[int], StepResult] | None = None
        self._last_result = StepResult()
        self.round_action_summaries: list[str] = []
        self.round_resistance_damage = 0
        self.round_unit_damage: list[tuple[int, int]] = []
        self.messages: list[str] = []
        self.event_log: list[dict[str, Any]] = []
        self.event_rows: deque[list[int]] = deque(maxlen=EVENT_WINDOW)
        # Training turns this off so log strings are not stored.
        self.record_text_log = True
        self.balance_trace = False
        self.ranking: list[dict] | None = None
        # RL shaping notes. The env reads and clears these; they do not pay cash.
        self.shaping_events: list[dict[str, Any]] = []

        # decks/queues filled in reset()
        self.action_deck: CardDeck
        self.event_deck: CardDeck
        self.event_queue: CardQueue
        self.resistance_deck: CardDeck
        self.pillage_deck: CardDeck
        self.mauling_deck: CardDeck
        self.officer_deck: CardDeck
        self.hit_decks: dict[int, CardDeck]
        self.damage_deck: CardDeck
        self.hit_draws: list[dict] = []
        self.struck_units: list[Unit] = []
        self.resistance_struck = False
        self.last_loot_cards: list[dict] = []
        self._consolidating: set[int] = set()
        self.officer_id_mapping: dict[int, int] = {}
        self.resistance_queue: CardQueue
        self.mauling_queue: CardQueue
        self.pillage_queue: CardQueue
        self.officer_queue: CardQueue
        self.promotion_pool_size: int = 0
        self.promotion_pool_remaining: int = 0
        self.setup_order_card_id: int | None = None
        self._resistance_starter_id: int | None = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def reset(
        self,
        num_players: int = 3,
        seed: int | None = None,
        max_rounds: int = 200,
    ) -> None:
        if seed is None:
            seed = random.Random().randint(0, 999999)
        self.seed = seed
        self.rng = random.Random(seed)
        self.terminal = False
        self.ranking = None
        self.shaping_events = []
        self._end_message: str | None = None
        # True after ≥2 players hit PROMOTION_POINTS_TO_WIN on the same round.
        self.sudden_death_pp = False
        self.messages = []
        self.hit_draws = []
        self.struck_units = []
        self.resistance_struck = False
        self.event_log = []
        self.event_rows = deque(maxlen=EVENT_WINDOW)
        self.round_action_summaries = []
        self.max_rounds = max_rounds
        self.stats = EpisodeStats(seed=seed, num_players=num_players)
        self.end_reason = ""
        self.opening_units = []
        self.trace_plays = []
        self.trace_payments = []
        self.trace_cash_ins = []
        self.trace_promotion_income = []
        from .configs import get_config as _cfg

        pool = int(getattr(_cfg(), "PROMOTION_POOL", 0) or 0)
        self.promotion_pool_size = max(0, pool)
        self.promotion_pool_remaining = self.promotion_pool_size

        self.players = [Player(i) for i in range(num_players)]
        self.cash_sources = [Counter() for _ in self.players]
        self.round_cash_sources = [Counter() for _ in self.players]
        for pl in self.players:
            pl.engine = self
        self._init_decks()
        self.convoy = Convoy(self.players, engine=self)
        self.setup_complete = False
        self._table_open = False
        # Keep created units aside until players place them into the pattern.
        self._unit_pool: list[Unit] = list(self.convoy.units)
        self.convoy.units = []
        # Hands and queues are dealt before the placement choice.
        self._opening_dealt = False
        self.resistance = Resistance(None, self)
        self.rounds = Rounds(count=0, stage=0)

        self._gen = self._run_game()
        self._pending = None
        self._prime()

    def current_agent(self) -> str | None:
        if self.terminal or self._pending is None:
            return None
        return self._pending.player_id

    def pending_choice(self) -> ChoiceRequest | None:
        return self._pending

    def legal_actions(self) -> list[list[int]]:
        if self._pending is None:
            return []
        return self._pending.legal_action_vectors()

    def observe(self, player_id: str, *, web: bool = False) -> dict:
        player = self._player_by_id(player_id)
        return player_view(
            self,
            player,
            choice=self._pending if self._pending and self._pending.player_id == player_id else None,
            message=self.messages[-1] if self.messages else None,
            include_events=not web,
            log_tail=60 if web else None,
        )

    def note_shaping(self, kind: str, player: int, **fields: Any) -> None:
        """Record one training-only event. Cash and the rules are unchanged."""
        event: dict[str, Any] = {"kind": kind, "player": int(player)}
        event.update(fields)
        self.shaping_events.append(event)

    def take_shaping_events(self) -> list[dict[str, Any]]:
        events = self.shaping_events
        self.shaping_events = []
        return events

    def note_resolved_action(self, player: int, action_name: str | None) -> None:
        """A chosen face resolved. Success itself is not a training bonus."""
        del player, action_name

    def step(self, choice: list[int]) -> StepResult:
        if self.terminal:
            return StepResult(terminal=True, ranking=self.ranking)
        if self._gen is None:
            raise RuntimeError("Call reset() before step()")
        try:
            self._pending = self._gen.send(choice)
            return StepResult(terminal=False, message=self.messages[-1] if self.messages else None)
        except StopIteration as stop:
            result = stop.value if isinstance(stop.value, StepResult) else StepResult(terminal=True)
            self.terminal = True
            self._pending = None
            self._last_result = result
            self.ranking = result.ranking
            return result

    def winner_ranking(self) -> list[dict] | None:
        return self.ranking

    def agent_ids(self) -> list[str]:
        return [p.agent_id() for p in self.players]

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _assign_player_actions(self, player: Player):
        """Give each of the player's units one hand card, or remove it.

        One choice per unit, front to back, so the decision sees that unit.
        """
        units = [u for u in self.convoy.units if u.player is player]
        if not units:
            return
        short = len(units) - len(player.action_cards)
        if short > 0:
            units = yield from self._discard_uncovered_units(player, units, short)
        # Every unit gets one new card this round (appended; older cards may remain).
        units_needing = [u for u in self.convoy.units if u.player is player]
        for unit in units_needing:
            waiting = [
                u for u in self.convoy.units if u.player is player
            ]
            pay_hand = max(0, len(player.action_cards) - len(waiting))
            place = unit.index()
            zone = unit.zone()
            desc = tf(
                "ui.choose_card_for_unit",
                unit=unit_type_label(unit.unittype),
                place=place,
                zone=zone,
            )
            options = list(player.action_cards)
            for card in options:
                desc += f"\n  {card}"
            chosen = yield ChoiceRequest(
                player_id=player.agent_id(),
                choicetype=ChoiceType.CHOOSE_CARD,
                options=options,
                num_choices=1,
                description=desc,
                payload={
                    "reason": "assign",
                    "assign_unit": {
                        "index": place,
                        "unit_type": UNIT_TYPE_STR[unit.unittype],
                        "unit_type_label": unit_type_label(unit.unittype),
                        "zone": zone,
                        "place": place,
                    },
                    "assign_faces": {
                        str(card): self._assign_face_bits(unit, card, pay_hand)
                        for card in options
                    },
                    "pay_hand": pay_hand,
                },
            )
            card = int(chosen[0])
            unit.actioncard.append(card)
            unit.actiontaken.append(None)
            unit.action_resolution.append(None)
            unit.action_tiring.append(False)
            unit.action_flipped.append(False)
            unit.action_tucked.append(False)
            player.place_action_card(card)

    def _assign_face_bits(self, unit: Unit, card_id: int, pay_hand: int) -> list[list[int]]:
        """Per printed face: legal for this troop at all, legal on this unit now."""
        from .actions import why_action_impossible

        deck = unit.player.action_deck
        faces = deck.describe(card_id) if deck is not None else []
        letter = UNIT_TYPE_LETTER[unit.unittype]
        rows: list[list[int]] = []
        if not isinstance(faces, list):
            return rows
        for face in faces[:4]:
            if not isinstance(face, dict):
                rows.append([0, 0])
                continue
            type_ok = 1 if letter in (face.get("limits") or {}) else 0
            now_ok = (
                1
                if type_ok
                and not why_action_impossible(
                    self, unit.index(), face, hand_size=pay_hand
                )
                else 0
            )
            rows.append([type_ok, now_ok])
        return rows

    def _discard_uncovered_units(
        self, player: Player, units: list[Unit], short: int
    ):
        """Remove `short` of this player's units that cannot receive a card."""
        if short >= len(units):
            drop = list(units)
        else:
            options = [u.index() for u in units]
            chosen = yield ChoiceRequest(
                player_id=player.agent_id(),
                choicetype=ChoiceType.DISCARD_UNITS,
                options=options,
                num_choices=short,
                description=tf("ui.discard_uncovered_units", n=short),
                payload={
                    "reason": "uncovered",
                    "units": [
                        {
                            "index": u.index(),
                            "unit_type": UNIT_TYPE_STR[u.unittype],
                            "unit_type_label": unit_type_label(u.unittype),
                        }
                        for u in units
                    ],
                },
            )
            allowed = set(options)
            picked: list[int] = []
            for idx in list(chosen or []):
                if idx in allowed and idx not in picked:
                    picked.append(idx)
                if len(picked) == short:
                    break
            for idx in options:
                if len(picked) == short:
                    break
                if idx not in picked:
                    picked.append(idx)
            by_index = {u.index(): u for u in units}
            drop = [by_index[idx] for idx in picked]
        for unit in sorted(drop, key=lambda u: u.index(), reverse=True):
            self._remove_uncovered_unit(unit)
        return [u for u in self.convoy.units if u.player is player]

    def _remove_uncovered_unit(self, unit: Unit) -> None:
        self.recycle_damage_markers(unit)
        reverse = {real: seq for seq, real in self.officer_id_mapping.items()}
        for officer in unit.officers:
            seq = reverse.get(getattr(officer, "officer_id", None))
            if seq is not None:
                self.officer_deck.discard_card(seq)
        unit.officers.clear()
        unit.pillage_cards.clear()
        label = action_mod.unit_log_label(unit)
        if unit.convoy is self.convoy and unit in self.convoy.units:
            self.convoy.units.pop(unit.index())
        unit.convoy = None
        self._broadcast(tf("log.unit_uncovered", label=label))

    def _player_by_id(self, player_id: str) -> Player:
        for p in self.players:
            if p.agent_id() == player_id:
                return p
        raise KeyError(player_id)

    def _init_decks(self) -> None:
        self.action_deck = CardDeck(
            list(ACTION_CATALOG.keys()),
            shuffled=False,
            names_and_effects=ACTION_CATALOG,
            rng=self.rng,
        )
        for player in self.players:
            player.action_deck = CardDeck(
                list(ACTION_CATALOG.keys()),
                shuffled=False,
                names_and_effects=ACTION_CATALOG,
                rng=self.rng,
            )

        # Setup-order formation comes from one mauling card kept out of the pile.
        self._draw_setup_order_card()
        starter_source, pool_sources = select_resistance_deck(
            len(self.players), self.rng, shuffle=False
        )
        self._resistance_starter_id = event_id_for(
            EVENT_KIND_RESISTANCE, starter_source
        )

        event_ids: list[int] = [self._resistance_starter_id]
        event_ids.extend(
            event_id_for(EVENT_KIND_RESISTANCE, sid) for sid in pool_sources
        )
        order_source = _mauling_source_id(self.setup_order_card_id)
        for mid in MAULING_CATALOG:
            if mid == order_source:
                continue
            event_ids.append(event_id_for(EVENT_KIND_MAULING, mid))
        event_ids.extend(
            event_id_for(EVENT_KIND_PILLAGE, pid) for pid in PILLAGE_CATALOG
        )

        self.event_deck = CardDeck(
            event_ids,
            shuffled=False,
            names_and_effects=dict(EVENT_CATALOG),
            rng=self.rng,
        )
        self.event_queue = CardQueue(self.event_deck)
        # Legacy aliases — one combined deck/queue.
        self.resistance_deck = self.event_deck
        self.mauling_deck = self.event_deck
        self.pillage_deck = self.event_deck
        self.resistance_queue = self.event_queue
        self.mauling_queue = self.event_queue
        self.pillage_queue = self.event_queue

        self.hit_decks = {
            category: CardDeck(
                list(cards.keys()),
                shuffled=False,
                names_and_effects=cards,
                rng=self.rng,
            )
            for category, cards in HIT_DECKS.items()
        }
        if DAMAGE_CATALOG:
            damage_ids = [
                cid
                for cid, card in DAMAGE_CATALOG.items()
                if int(card.min_players) <= len(self.players)
            ]
            self.damage_deck = CardDeck(
                damage_ids,
                shuffled=False,
                names_and_effects=DAMAGE_CATALOG,
                rng=self.rng,
            )
        else:
            self.damage_deck = CardDeck(
                [],
                shuffled=False,
                names_and_effects={},
                rng=self.rng,
            )

        officer_ids = sorted(OFFICER_CATALOG.keys())
        sequential = {i: OFFICER_CATALOG[oid] for i, oid in enumerate(officer_ids)}
        self.officer_id_mapping = {i: oid for i, oid in enumerate(officer_ids)}
        self.officer_deck = CardDeck(
            list(sequential.keys()),
            shuffled=False,
            names_and_effects=sequential,
            rng=self.rng,
        )
        self.officer_queue = CardQueue(self.officer_deck)

    def _draw_setup_order_card(self) -> None:
        """Pull one mauling card. Its formation is the convoy order."""
        if not MAULING_CATALOG:
            raise RuntimeError("Mauling catalog is empty before setup")
        source_id = self.rng.choice(list(MAULING_CATALOG.keys()))
        card = MAULING_CATALOG[source_id]
        self.setup_order_card_id = event_id_for(EVENT_KIND_MAULING, source_id)
        self.setup_pattern = pattern_for_players(
            card.formations["5"], len(self.players)
        )

    def _shuffle_all_decks(self) -> None:
        decks = [
            self.action_deck,
            self.event_deck,
            self.officer_deck,
            self.damage_deck,
            *self.hit_decks.values(),
            *(player.action_deck for player in self.players),
        ]
        for deck in decks:
            self.rng.shuffle(deck.deck)

    def uses_damage_deck(self) -> bool:
        """True when hit.csv is the unified damage/money pile."""
        return bool(DAMAGE_CATALOG)

    def damage_deck_exhausted(self) -> bool:
        deck = getattr(self, "damage_deck", None)
        if deck is None or not self.uses_damage_deck():
            return False
        return not deck.deck and not deck.discard

    @staticmethod
    def attack_draw_plan(unit: Unit) -> tuple[int, int, int]:
        """Return ``(draw_n, money_n, damage_n)`` for a unit's attack."""
        if unit.unittype == UnitType.PANZER:
            return 3, 1, 2
        if unit.unittype == UnitType.LOGISTICS:
            return 1, 0, 1
        return 2, 1, 1

    def draw_damage_for_attack(self, n: int) -> list[int]:
        """Draw up to ``n`` cards from the damage/money deck."""
        drawn: list[int] = []
        for _ in range(n):
            if not self.damage_deck.deck and not self.damage_deck.discard:
                break
            try:
                drawn.append(self.damage_deck.get_card())
            except RuntimeError:
                break
        return drawn

    def describe_damage_cards(self, card_ids: list[int]) -> list[dict[str, Any]]:
        views: list[dict[str, Any]] = []
        for cid in card_ids:
            desc = self.damage_deck.describe(cid)
            view = dict(desc) if isinstance(desc, dict) else {"name": str(cid)}
            view["id"] = cid
            views.append(view)
        return views

    def _damage_card_rank(self, cid: int) -> int:
        card = self.damage_deck.names_and_effects[cid]
        raw = getattr(card, "damage", 0)
        return -1 if raw == "T" else int(raw or 0)

    def select_mauling_damage_cards(
        self, mode: str, drawn: list[int]
    ) -> tuple[list[int], list[int], list[dict[str, Any]]]:
        """
        Choose which drawn cards apply for a mauling mode.

        Returns ``(applied_ids, discarded_ids, views)``. Together modes apply
        every card; pick modes apply one and discard the rest. ``T`` mode
        applies nothing (caller tires without a draw).
        """
        from .cards import mauling_draw_is_sum

        views = self.describe_damage_cards(drawn)
        if mode in ("", "0", "T") or not drawn:
            for view in views:
                view["kept"] = False
                view["applied"] = False
            return [], list(drawn), views

        if mauling_draw_is_sum(mode):
            for view in views:
                view["kept"] = True
                view["applied"] = True
            return list(drawn), [], views

        if mode == "2L":
            keep = min(drawn, key=self._damage_card_rank)
        elif mode in ("2H", "3H"):
            keep = max(drawn, key=self._damage_card_rank)
        else:
            keep = drawn[0]
        discarded = [cid for cid in drawn if cid != keep]
        for view in views:
            view["kept"] = view.get("id") == keep
            view["applied"] = view.get("id") == keep
        return [keep], discarded, views

    def resolve_mauling_damage_draw(
        self, mode: str
    ) -> tuple[int | str, list[int], list[dict[str, Any]]]:
        """Draw and select for a mauling hit (non-interactive / tests)."""
        from .cards import mauling_draw_count

        if mode in ("", "0", "T"):
            return ("T" if mode == "T" else 0), [], []
        n = mauling_draw_count(mode)
        drawn = self.draw_damage_for_attack(n) if n > 0 else []
        applied, discarded, views = self.select_mauling_damage_cards(mode, drawn)
        for cid in discarded:
            self.damage_deck.discard_card(cid)
        if not applied:
            return ("T" if mode == "T" else 0), [], views
        ranks = [self._damage_card_rank(cid) for cid in applied]
        total = sum(max(0, r) for r in ranks)
        if total == 0 and ranks and all(r < 0 for r in ranks):
            return "T", list(applied), views
        return total, list(applied), views

    def claim_damage_as_money(self, player: Player, card_id: int | None) -> int:
        """Keep a damage card as a money token; return its cash value."""
        if card_id is None:
            return 0
        card = self.damage_deck.names_and_effects.get(card_id)
        cash = int(getattr(card, "cash", 1) or 1) if card is not None else 1
        if card_id not in player.money_cards:
            player.money_cards.append(card_id)
        if cash > 0:
            player.get_cash(cash, source="attack")
        return cash

    def apply_damage_cards_to_resistance(
        self,
        player: Player,
        card_ids: list[int],
    ) -> tuple[int, str]:
        """Stick damage cards on the resistance and resolve total HP damage."""
        total = 0
        for cid in card_ids:
            card = self.damage_deck.names_and_effects.get(cid)
            raw = getattr(card, "damage", 0) if card is not None else 0
            value = 0 if raw == "T" else int(raw or 0)
            total += value
            self.attach_damage_marker(
                self.resistance,
                value if value > 0 else raw,
                damage_card_id=cid,
                owner=player.number,
            )
        return self.resistance.take_damage(
            "I",
            f"={total}",
            player=player,
            skip_marker=True,
        )

    def _event_kind_at(self, index: int) -> str | None:
        if index < 0 or index >= len(self.event_queue):
            return None
        card_id = self.event_queue.cards_and_visibilities[index][0]
        return event_kind(card_id)

    def current_resistance_index(self) -> int | None:
        for i, (card_id, _vis) in enumerate(self.event_queue.cards_and_visibilities):
            if event_kind(card_id) == EVENT_KIND_RESISTANCE:
                return i
        return None

    def has_scouted_next(self) -> bool:
        found = 0
        for card_id, _vis in self.event_queue.cards_and_visibilities:
            if event_kind(card_id) == EVENT_KIND_RESISTANCE:
                found += 1
                if found >= 2:
                    return True
        return False

    def _sync_resistance_from_index(
        self, index: int, *, already_known: bool
    ) -> str | None:
        desc = self.event_queue.describe(index)
        self.resistance = Resistance(desc, self)
        return self.resistance.activate_ambush(already_known=already_known)

    def fill_event_queue_until_resistance(self) -> list[str]:
        """Deal face-up from the event deck until a durable resistance appears."""
        lines: list[str] = []
        seen = 0
        limit = max(8, len(EVENT_CATALOG) + 2)
        while seen < limit:
            if self.current_resistance_index() is not None:
                idx = self.current_resistance_index()
                assert idx is not None
                # Only sync if we do not already have an active resistance bound
                # to this card; callers may have just appended.
                ambush = self._sync_resistance_from_index(idx, already_known=False)
                if self.resistance.durability > 0:
                    if ambush:
                        lines.append(ambush)
                    return lines
                if ambush:
                    lines.append(ambush)
                loot = self.resistance.distribute_loot()
                if loot:
                    lines.append(
                        tf(
                            "log.resistance_loot",
                            name=self.resistance.name,
                            cards=", ".join(loot),
                        )
                    )
                res_id, _ = self.event_queue.remove_card(idx)
                self.event_deck.discard_card(res_id)
                seen += 1
                continue
            if not self.event_deck.deck and not self.event_deck.discard:
                self.resistance = Resistance(None, self)
                return lines
            card_id = self.event_deck.get_card()
            self.event_queue.put_card(card_id, visible=True)
            if event_kind(card_id) != EVENT_KIND_RESISTANCE:
                continue
            # Loop again to sync / handle zero-durability.
            seen += 1
        if self.resistance is not None and self.resistance.durability <= 0:
            self.resistance.active = False
            self.resistance.status = "passed"
        return lines

    def _sync_resistance_front(self) -> list[str]:
        """Compat: ensure the first resistance in the event queue is active."""
        idx = self.current_resistance_index()
        if idx is None:
            return self.fill_event_queue_until_resistance()
        lines: list[str] = []
        already_known = True
        while idx is not None:
            ambush = self._sync_resistance_from_index(idx, already_known=already_known)
            if self.resistance.durability > 0:
                if ambush:
                    lines.append(ambush)
                return lines
            if ambush:
                lines.append(ambush)
            loot = self.resistance.distribute_loot()
            if loot:
                lines.append(
                    tf(
                        "log.resistance_loot",
                        name=self.resistance.name,
                        cards=", ".join(loot),
                    )
                )
            res_id, _ = self.event_queue.remove_card(idx)
            self.event_deck.discard_card(res_id)
            idx = self.current_resistance_index()
            already_known = True
        return lines + self.fill_event_queue_until_resistance()

    def _open_table(self) -> None:
        """Shuffle decks and fill the event queue until a resistance card."""
        if self._table_open:
            return
        if self.setup_order_card_id is not None:
            self.event_deck.discard_card(self.setup_order_card_id)
        self._shuffle_all_decks()
        for line in self.fill_event_queue_until_resistance():
            if line:
                self._broadcast(line)
        self._table_open = True

    def _mauling_resolve_mode(self) -> str:
        from . import config

        mode = str(getattr(config, "MAULING_RESOLVE_MODE", "c") or "c").strip().lower()
        return mode if mode in {"a", "b", "c"} else "c"

    def maybe_resolve_front_mauling(self):
        """Mode b: resolve a mauling as soon as it is the front card."""
        if self._mauling_resolve_mode() != "b":
            return
        while (
            self.event_queue
            and self._event_kind_at(0) == EVENT_KIND_MAULING
        ):
            yield from self._resolve_one_front_mauling()

    def _resolve_one_front_mauling(self):
        from .actions import resolve_mauling

        if not self.event_queue or self._event_kind_at(0) != EVENT_KIND_MAULING:
            return
        maul_id, _ = self.event_queue.remove_card(0)
        mauling = self.event_deck.describe(maul_id)
        msg = yield from resolve_mauling(self, mauling)
        maul_line = tf("log.mauling", name=mauling.get("name", "?"), effect=msg)
        self._broadcast(
            maul_line,
            event_type=3,
            queue=0,
            card_id=maul_id,
            card_visible=True,
        )
        self.event_deck.discard_card(maul_id)
        if getattr(self, "pause_after_actions", True):
            card_view = dict(mauling) if isinstance(mauling, dict) else {"name": str(maul_id)}
            card_view["id"] = maul_id
            yield ChoiceRequest(
                player_id=f"player_{getattr(self, 'human_seat', 0)}",
                choicetype=ChoiceType.LOG_PAUSE,
                options=[0],
                num_choices=1,
                description=maul_line,
                payload={
                    "reason": "mauling_pause",
                    "card": card_view,
                    "effect": msg,
                    "deck_key": "event",
                    "title": t("ui.mauling.pause_title"),
                },
            )

    def resolve_maulings_for_mode(self):
        """End-of-round mauling resolution according to MAULING_RESOLVE_MODE."""
        mode = self._mauling_resolve_mode()
        res_idx = self.current_resistance_index()
        pending_end = res_idx if res_idx is not None else len(self.event_queue)

        if mode == "a":
            # Resolve every mauling ahead of the current resistance, front to back.
            i = 0
            while i < pending_end and i < len(self.event_queue):
                if self._event_kind_at(i) != EVENT_KIND_MAULING:
                    i += 1
                    continue
                # Bring it to front by removing at i (shifts), then resolve front.
                if i != 0:
                    card_id, vis = self.event_queue.remove_card(i)
                    self.event_queue.return_card(card_id, visible=vis)
                yield from self._resolve_one_front_mauling()
                res_idx = self.current_resistance_index()
                pending_end = res_idx if res_idx is not None else len(self.event_queue)
                i = 0
            return

        # Modes b and c: drain while front is mauling (b may already have cleared some).
        while (
            self.event_queue
            and self._event_kind_at(0) == EVENT_KIND_MAULING
        ):
            yield from self._resolve_one_front_mauling()

    def _resolve_end_of_round_events(self):
        """Mauling drain, resistance EOR damage / advance / scouted promote."""
        yield from self.resolve_maulings_for_mode()
        early = self._finished_result()
        if early is not None:
            return early

        has_log = False
        if self.resistance.active:
            strike = self.resistance.eor_strike()
            if strike:
                self._broadcast(strike)
                has_log = True
            self._broadcast(t("log.convoy_stuck"))
            has_log = True
        else:
            self.convoy.move_resting_and_damaged_units()
            if self.convoy.units:
                from .config import FIRST_UNIT_ADVANCE_CASH

                if FIRST_UNIT_ADVANCE_CASH > 0:
                    first_unit = self.convoy.units[0]
                    first_unit.player.get_cash(
                        FIRST_UNIT_ADVANCE_CASH, source="lead the advance"
                    )
                    self._broadcast(
                        tf(
                            "log.advance_cash",
                            name=player_log_name(first_unit.player),
                            cash=raha(FIRST_UNIT_ADVANCE_CASH),
                        )
                    )
                    early = self._finished_result()
                    if early is not None:
                        return early

            # Discard fallen resistance card if still in the queue.
            idx = self.current_resistance_index()
            if idx is not None:
                # Only discard if it matches the fallen active card / first resistance.
                res_id, _ = self.event_queue.remove_card(idx)
                self.event_deck.discard_card(res_id)

            # After removing the fallen card, a remaining resistance means it was scouted.
            if self.current_resistance_index() is not None:
                for line in self._sync_resistance_front():
                    if line:
                        self._broadcast(line)
                if self.resistance.name:
                    self._broadcast(
                        tf("log.new_resistance", name=self.resistance.name)
                    )
                # Scouted next resistance: no EOR damage this turn.
                has_log = True
            else:
                for line in self.fill_event_queue_until_resistance():
                    if line:
                        self._broadcast(line)
                if self.resistance.name:
                    self._broadcast(
                        tf("log.new_resistance", name=self.resistance.name)
                    )
                strike = self.resistance.eor_strike()
                if strike:
                    self._broadcast(strike)
                has_log = True

        if getattr(self, "pause_after_actions", True) and has_log:
            yield ChoiceRequest(
                player_id=f"player_{getattr(self, 'human_seat', 0)}",
                choicetype=ChoiceType.LOG_PAUSE,
                options=[0],
                num_choices=1,
                description=t("log.press_continue"),
            )

    def _fill_officer_queue(self) -> None:
        from . import config

        if not config.USE_OFFICER_QUEUE:
            return
        while len(self.officer_queue) < len(self.players):
            if not self.officer_deck.deck and not self.officer_deck.discard:
                break
            self.officer_queue.put_card(self.officer_deck.get_card(), visible=True)

    def _deal_cards(self, n: int) -> None:
        for _ in range(n):
            for player in self.players:
                player.draw_card(1)

    def draw_mauling_for_attack(
        self, unit: Unit
    ) -> tuple[int, int | None, list[dict[str, Any]]]:
        """
        Draw from the mauling deck to resolve a player attack.

        Infantry draws one card. Panzer draws two and keeps the higher
        damage. Logistics draws two and keeps the lower. The kept card
        stays with the player as a $1 money token; the other (if any)
        is discarded. Returns ``(damage, kept_card_id, drawn_card_views)``.
        """
        n = 1 if unit.unittype == UnitType.INFANTRY else 2
        drawn: list[int] = []
        for _ in range(n):
            try:
                drawn.append(self.mauling_deck.get_card())
            except RuntimeError:
                break
        if not drawn:
            return 0, None, []

        def _rank(cid: int) -> int:
            card = self.mauling_deck.names_and_effects[cid]
            return int(card.attack_damage_rank())

        if unit.unittype == UnitType.PANZER and len(drawn) >= 2:
            keep = max(drawn, key=_rank)
        elif unit.unittype == UnitType.LOGISTICS and len(drawn) >= 2:
            keep = min(drawn, key=_rank)
        else:
            keep = drawn[0]

        views: list[dict[str, Any]] = []
        for cid in drawn:
            desc = self.mauling_deck.describe(cid)
            view = dict(desc) if isinstance(desc, dict) else {"name": str(cid)}
            view["id"] = cid
            view["kept"] = cid == keep
            views.append(view)

        # Unused draw goes to discard; kept card stays out until the attacker
        # claims it as a money / resistance-damage reminder.
        for cid in drawn:
            if cid != keep:
                self.mauling_deck.discard_card(cid)

        kept_card = self.mauling_deck.names_and_effects[keep]
        raw = kept_card.attack_damage()
        # Tiredness faces deal no HP to the resistance; the card is still kept.
        damage = 0 if raw == "T" else int(raw)
        return damage, keep, views

    def claim_attack_mauling(
        self, player: Player, kept_id: int | None
    ) -> None:
        """Player keeps the chosen attack card as a $1 money token."""
        if kept_id is None:
            return
        if kept_id not in player.money_cards:
            player.money_cards.append(kept_id)

    def draw_hit_damage(self, category: int) -> int | str:
        """
        Legacy hit-deck draw (tests / unused paths). Prefer printed
        ``big_damage`` on mauling cards and flat ambush numbers instead.
        """
        deck = self.hit_decks.get(category)
        if deck is None:
            # No hit decks: treat the category number as flat damage.
            return int(category)
        if not deck.deck and not deck.discard:
            self.consolidate_empty_pile(category)
        card_id = deck.get_card()
        card = deck.names_and_effects[card_id]
        damage = card.damage
        self.hit_draws.append(
            {
                "category": category,
                "id": card_id,
                "damage": damage,
                "cash": card.cash,
                "claimed": False,
            }
        )
        return damage

    def _claim_hit_card(self, category: int) -> int | None:
        for entry in reversed(self.hit_draws):
            if entry.get("category") == category and not entry.get("claimed"):
                entry["claimed"] = True
                return int(entry["id"])
        return None

    def discard_unclaimed_hits(self) -> None:
        """Return drawn hit cards that were not stuck to a target."""
        for entry in self.hit_draws:
            if entry.get("claimed"):
                continue
            deck = self.hit_decks.get(int(entry["category"]))
            if deck is not None:
                deck.discard_card(int(entry["id"]))
            entry["claimed"] = True

    def _pile_empty(self, value: int) -> bool:
        deck = self.hit_decks.get(value)
        return deck is None or (not deck.deck and not deck.discard)

    def _can_draw_many(self, values: list[int]) -> bool:
        # Abstract money chips are unlimited; only legacy hit-backed chips need piles.
        if not self.hit_decks:
            return True
        from collections import Counter

        for value, count in Counter(values).items():
            deck = self.hit_decks.get(value)
            if deck is None or len(deck.deck) + len(deck.discard) < count:
                return False
        return True

    def _exchange_counters(
        self, pile: list[dict], take_value: int, take_n: int, give: list[int]
    ) -> None:
        """Trade ``take_n`` counters for larger chips, returning the small cards."""
        while True:
            held = [c for c in pile if int(c["value"]) == take_value]
            if len(held) < take_n or not self._can_draw_many(give):
                return
            for _ in range(take_n):
                index = next(
                    i for i, counter in enumerate(pile) if int(counter["value"]) == take_value
                )
                self.release_money_counter(pile.pop(index))
            for value in give:
                card_id = self._draw_money_card(value)
                pile.append({"value": value, "id": card_id, "fresh": True})

    def consolidate_empty_pile(self, value: int) -> None:
        """
        When a legacy money/damage pile is empty, trade players' counters of
        that value up so the small cards return to the pile. No-op when hit
        decks are unused (abstract cash chips).
        """
        if not self.hit_decks:
            return
        if value not in (1, 3, 5) or not self._pile_empty(value):
            return
        if value in self._consolidating:
            return
        self._consolidating.add(value)
        try:
            exchanges = {
                1: [(10, [10]), (5, [5])],
                3: [(10, [10, 10, 10]), (5, [10, 5])],
                5: [(2, [10])],
            }
            for player in self.players:
                for pile in (player.round_counters, player.bank_counters):
                    for take_n, give in exchanges[value]:
                        self._exchange_counters(pile, value, take_n, give)
        finally:
            self._consolidating.discard(value)

    def _draw_money_card(self, value: int) -> int | None:
        """Legacy hit-deck money draw. Abstract cash returns ``None`` id."""
        deck = self.hit_decks.get(value)
        if deck is None:
            return None
        if not deck.deck and not deck.discard:
            self.consolidate_empty_pile(value)
        if not deck.deck and not deck.discard:
            return None
        return deck.get_card()

    def draw_money(self, amount: int) -> list[dict]:
        """Mint 10/5/3/1 cash chips that sum to ``amount`` (no money decks)."""
        if amount <= 0:
            return []
        drawn: list[dict] = []
        remaining = amount
        for value in (10, 5, 3, 1):
            while remaining >= value:
                drawn.append({"value": value, "id": None, "fresh": True})
                remaining -= value
        return drawn

    def release_money_counter(self, counter: dict) -> None:
        card_id = counter.get("id")
        if card_id is None:
            return
        deck = self.hit_decks.get(int(counter["value"]))
        if deck is not None:
            deck.discard_card(int(card_id))

    def pay_counters(self, pile: list[dict], amount: int) -> int:
        """Remove counters worth up to ``amount``. Break one larger chip if needed."""
        if amount <= 0:
            return 0
        paid = 0
        for value in (10, 5, 3, 1):
            index = 0
            while paid + value <= amount and index < len(pile):
                if int(pile[index]["value"]) == value:
                    counter = pile.pop(index)
                    self.release_money_counter(counter)
                    paid += value
                else:
                    index += 1
        if paid < amount:
            bigger = [c for c in pile if int(c["value"]) > amount - paid]
            if bigger:
                chip = min(bigger, key=lambda c: int(c["value"]))
                pile.remove(chip)
                change = int(chip["value"]) - (amount - paid)
                self.release_money_counter(chip)
                pile.extend(self.draw_money(change))
                paid = amount
        return paid

    def attach_damage_marker(
        self,
        target: Any,
        damage: int | str,
        category: int | None = None,
        *,
        mauling_id: int | None = None,
        damage_card_id: int | None = None,
        owner: int | None = None,
    ) -> None:
        """Record dealt damage on a unit or the resistance.

        Unified damage-deck cards always stick (including ``0`` / ``T``).
        Legacy / flat hits skip non-positive faces. Mauling attack cards may
        stick as resistance reminders when used as money tokens.
        """
        if damage_card_id is not None:
            raw = damage
            value = 0 if raw == "T" else int(raw or 0)
            marker: dict[str, Any] = {
                "damage": value,
                "damage_face": raw,
                "category": category,
                "id": damage_card_id,
                "damage_card_id": damage_card_id,
                "mauling_id": None,
                "owner": owner,
                "fresh": True,
                "money": False,
            }
            desc = self.damage_deck.describe(damage_card_id)
            if isinstance(desc, dict):
                marker["card"] = dict(desc)
                marker["card"]["id"] = damage_card_id
            if raw == "T" or str(raw).upper() == "T":
                # Held on the unit until Rest / elimination (green corner marker).
                if hasattr(target, "attach_tiring_damage_card"):
                    target.attach_tiring_damage_card(marker)
                else:
                    target.damage_markers.append(marker)
                return
            target.damage_markers.append(marker)
            if value > 0:
                target_index = -1
                convoy = getattr(self, "convoy", None)
                if convoy is not None and getattr(target, "convoy", None) is convoy:
                    target_index = target.index()
                self._note_event(EVENT_DAMAGE, target=target_index, amount=value)
            return

        if not isinstance(damage, int) or damage <= 0:
            return
        # Claim legacy hit cards only if that path still drew one.
        card_id = self._claim_hit_card(category) if category is not None else None
        marker = {
            "damage": int(damage),
            "category": category,
            "id": card_id,
            "mauling_id": mauling_id,
            "owner": owner,
            "fresh": True,
            "money": mauling_id is not None,
        }
        if mauling_id is not None:
            desc = self.mauling_deck.describe(mauling_id)
            if isinstance(desc, dict):
                marker["card"] = dict(desc)
                marker["card"]["id"] = mauling_id
        target.damage_markers.append(marker)
        target_index = -1
        convoy = getattr(self, "convoy", None)
        if convoy is not None and getattr(target, "convoy", None) is convoy:
            target_index = target.index()
        self._note_event(EVENT_DAMAGE, target=target_index, amount=int(damage))

    def _discard_tiring_damage_marker(self, marker: dict) -> None:
        """Return one T damage-card marker to the damage discard pile."""
        damage_card_id = marker.get("damage_card_id") or marker.get("id")
        if damage_card_id is not None and self.uses_damage_deck():
            self.damage_deck.discard_card(int(damage_card_id))
            marker["damage_card_id"] = None
            marker["id"] = None

    def recycle_tiring_damage_markers(self, target: Any) -> None:
        """Return held T damage cards to the damage discard pile."""
        held = list(getattr(target, "tiring_damage_cards", []) or [])
        for marker in held:
            self._discard_tiring_damage_marker(marker)
        if hasattr(target, "tiring_damage_cards"):
            target.tiring_damage_cards = []
        # Legacy: also strip any T faces left in damage_markers.
        kept: list[dict] = []
        for marker in list(getattr(target, "damage_markers", []) or []):
            face = marker.get("damage_face", marker.get("damage"))
            if face == "T" or str(face).upper() == "T":
                self._discard_tiring_damage_marker(marker)
            else:
                kept.append(marker)
        target.damage_markers = kept

    def recycle_damage_markers(self, target: Any) -> None:
        """Clear damage markers; return damage/hit cards. Money tokens stay out."""
        self.recycle_tiring_damage_markers(target)
        for marker in target.damage_markers:
            if marker.get("money") or marker.get("mauling_id") is not None:
                # Attacker's kept card is a money token — do not discard it.
                continue
            damage_card_id = marker.get("damage_card_id")
            if damage_card_id is not None and self.uses_damage_deck():
                self.damage_deck.discard_card(int(damage_card_id))
                marker["damage_card_id"] = None
                marker["id"] = None
                continue
            card_id = marker.get("id")
            category = marker.get("category")
            deck = self.hit_decks.get(category) if category is not None else None
            if card_id is not None and deck is not None:
                deck.discard_card(int(card_id))
                marker["id"] = None
        target.damage_markers.clear()

    def _settle_damage_markers(self) -> None:
        targets: list[Any] = []
        if self.convoy is not None:
            targets.extend(self.convoy.units)
        targets.extend(getattr(self, "_unit_pool", []) or [])
        if self.resistance is not None:
            targets.append(self.resistance)
        for target in targets:
            for marker in getattr(target, "damage_markers", []):
                marker["fresh"] = False
        for player in getattr(self, "players", []) or []:
            for pile in (player.round_counters, player.bank_counters):
                for counter in pile:
                    counter["fresh"] = False

    def note_struck_unit(self, unit: Unit) -> None:
        if unit not in self.struck_units:
            self.struck_units.append(unit)

    def clear_hit_draws(self) -> None:
        self._settle_damage_markers()
        self.hit_draws.clear()
        self.struck_units.clear()
        self.resistance_struck = False

    def _prime(self) -> None:
        assert self._gen is not None
        try:
            self._pending = next(self._gen)
        except StopIteration as stop:
            self.terminal = True
            self._pending = None
            if isinstance(stop.value, StepResult):
                self._last_result = stop.value
                self.ranking = stop.value.ranking

    def _note_event(self, event_type: int, **fields: Any) -> None:
        """Append one formal row without a text log line."""
        self.event_rows.append(
            make_event(
                int(event_type),
                round_n=self.rounds.count if self.rounds else 0,
                stage=self.rounds.stage if self.rounds else -1,
                actor=int(fields.get("actor", -1)),
                target=int(fields.get("target", -1)),
                queue=int(fields.get("queue", -1)),
                card_id=int(fields.get("card_id", 0) or 0),
                amount=int(fields.get("amount", 0) or 0),
                card_visible=bool(fields.get("card_visible", False)),
            )
        )

    def _broadcast(self, message: str, **detail: Any) -> None:
        """Append a log line. Training keeps only the fixed event-row ring."""
        row = event_from_detail(
            detail,
            round_n=self.rounds.count if self.rounds else 0,
            stage=self.rounds.stage if self.rounds else -1,
        )
        if row is not None:
            self.event_rows.append(row)
        if not self.record_text_log:
            return
        message = one_line(message)
        self.messages.append(message)
        entry: dict[str, Any] = {
            "i": len(self.event_log),
            "round": self.rounds.count if self.rounds else 0,
            "stage": self.rounds.stage if self.rounds else -1,
            "msg": message,
        }
        if detail:
            entry["detail"] = detail
        self.event_log.append(entry)

    def _apply_unit_placements(self, placements: dict[int, list[int]]) -> None:
        """Build convoy order from ownership pattern + per-player troop permutations."""
        pool: dict[int, dict[int, Unit]] = {}
        for u in self._unit_pool:
            pool.setdefault(u.player.number, {})[u.unittype] = u
        ordered: list[Unit] = []
        cursor = {p: 0 for p in range(len(self.players))}
        for owner in self.setup_pattern:
            ut = placements[owner][cursor[owner]]
            cursor[owner] += 1
            ordered.append(pool[owner][ut])
        self.convoy.units = ordered
        self.setup_complete = True

    def _run_game(self) -> Generator[ChoiceRequest, list[int], StepResult]:
        assert self.rounds is not None and self.convoy is not None

        # ---- Setup: hands and queues, then place units ----
        self._broadcast(t("log.setup"))
        self._open_table()
        self._fill_officer_queue()
        self._deal_cards(CARDS_TO_DEAL_FIRST_ROUND)
        self._opening_dealt = True
        self._broadcast(tf("log.cards_dealt", n=CARDS_TO_DEAL_FIRST_ROUND))
        order_name = self.mauling_deck.get_name(self.setup_order_card_id) or str(
            self.setup_order_card_id
        )
        self._broadcast(
            tf(
                "log.formation",
                name=order_name,
                pattern="".join(str(p + 1) for p in self.setup_pattern),
            )
        )
        placements: dict[int, list[int]] = {}
        troop_meta = [
            {
                "unit_type": UnitType.PANZER,
                "unit_type_label": unit_type_label(UnitType.PANZER),
            },
            {
                "unit_type": UnitType.INFANTRY,
                "unit_type_label": unit_type_label(UnitType.INFANTRY),
            },
            {
                "unit_type": UnitType.LOGISTICS,
                "unit_type_label": unit_type_label(UnitType.LOGISTICS),
            },
        ]
        for player in self.players:
            slots = slots_for_player(self.setup_pattern, player.number)
            desc = (
                tf(
                    "log.place_units",
                    slots=", ".join(str(s) for s in slots),
                )
            )
            chosen = yield ChoiceRequest(
                player_id=player.agent_id(),
                choicetype=ChoiceType.PLACE_UNITS,
                options=list(range(len(PLACEMENT_ORDERS))),
                num_choices=1,
                description=desc,
                payload={
                    "slots": slots,
                    "pattern": list(self.setup_pattern),
                    "troops": troop_meta,
                    "orders": [list(order) for order in PLACEMENT_ORDERS],
                    "order_names": list(PLACEMENT_ORDER_NAMES),
                },
            )
            placements[player.number] = list(placement_troops(list(chosen)))
            self._broadcast(
                tf(
                    "log.placed",
                    name=player_log_name(player),
                    slots=slots,
                ),
                event_type=EVENT_PLACE,
                actor=player.number,
                amount=len(slots),
            )

        self._apply_unit_placements(placements)
        self.opening_units = [
            {
                "index": unit.index(),
                "player": unit.player.number,
                "unit": UNIT_TYPE_STR[unit.unittype],
            }
            for unit in self.convoy.units
        ]
        self._broadcast(t("log.convoy_formed"))
        if self.resistance.durability <= 0:
            for line in self._sync_resistance_front():
                if line:
                    self._broadcast(line)
            if self.resistance.name:
                self._broadcast(
                    tf("log.new_resistance", name=self.resistance.name)
                )

        initial_units = len(self.convoy.units)

        while not self.terminal:
            self.rounds.stage = -1
            self.round_action_summaries = []
            self.round_resistance_damage = 0
            self.round_unit_damage = []
            for pl in self.players:
                pl.bank_round_cash()
                self.round_cash_sources[pl.number].clear()

            self._broadcast(
                tf("log.round_start", n=self.rounds.count),
                event_type=EVENT_ROUND,
                amount=self.rounds.count,
            )

            self._fill_officer_queue()

            # The opening hand was dealt before placement.
            self.rounds.next_stage()
            if not (self.rounds.count == 0 and self._opening_dealt):
                deal_n = (
                    CARDS_TO_DEAL_FIRST_ROUND
                    if self.rounds.count == 0
                    else CARDS_TO_DEAL
                )
                self._deal_cards(deal_n)
                self._broadcast(tf("log.cards_dealt", n=deal_n))

            # Assign actions. A unit with no card leaves the convoy.
            self.rounds.next_stage()
            for player in self.players:
                yield from self._assign_player_actions(player)
            self._broadcast(t("log.cards_assigned"))

            # Execute actions by index.
            # Track units by object identity — retreat/assault/bypass reorder the
            # convoy, so iterating stale indices double-resolves some units and
            # skips others.
            self.rounds.next_stage()
            action_index = 0
            while True:
                self.current_action_index = action_index
                units_with_action = [
                    unit
                    for unit in self.convoy.units
                    if action_index < len(unit.actioncard)
                    and unit.actioncard[action_index] is not None
                    and (
                        action_index >= len(unit.actiontaken)
                        or unit.actiontaken[action_index] is None
                    )
                ]
                if not units_with_action:
                    break

                for unit in units_with_action:
                    if unit.convoy is not self.convoy or unit not in self.convoy.units:
                        continue
                    # Earlier actions this wave may have cleared/rested this unit.
                    if (
                        action_index >= len(unit.actioncard)
                        or unit.actioncard[action_index] is None
                    ):
                        continue
                    if (
                        action_index < len(unit.actiontaken)
                        and unit.actiontaken[action_index] is not None
                    ):
                        continue
                    self.acting_unit_index = unit.index()
                    unit_idx = unit.index()
                    actioncard = unit.actioncard[action_index]
                    if actioncard is None:
                        continue
                    while len(unit.actiontaken) <= action_index:
                        unit.actiontaken.append(None)

                    descriptions = unit.player.action_deck.describe(actioncard)
                    possible: list[tuple[int, dict]] = []
                    blocked_faces: list[dict[str, Any]] = []
                    for e, desc in enumerate(descriptions):
                        why = action_mod.why_action_impossible(self, unit_idx, desc)
                        if not why:
                            possible.append((e, desc))
                        else:
                            blocked_faces.append(
                                {
                                    "face_index": e,
                                    "action_name": desc.get("action_name"),
                                    "name": desc.get("name"),
                                    "reasons": why,
                                }
                            )

                    # Officer discard actions
                    for officer in list(unit.officers):
                        od = officer.get_discard_action_description()
                        if not od:
                            continue
                        if od["action_name"] in ActionName.UNIMPLEMENTED:
                            continue
                        why = action_mod.why_action_impossible(self, unit.index(), od)
                        if not why:
                            possible.append((len(possible), od))
                        else:
                            blocked_faces.append(
                                {
                                    "face_index": None,
                                    "action_name": od.get("action_name"),
                                    "name": od.get("name"),
                                    "reasons": why,
                                    "officer": True,
                                }
                            )

                    if possible:
                        from .card_display import format_face
                        from .card_display import passive_clues_for

                        labels = list(range(len(possible)))
                        action_choices = []
                        for opt_i, (face_i, desc) in enumerate(possible):
                            face = format_face(desc)
                            clues = []
                            if not desc.get("is_officer_discard"):
                                clues = passive_clues_for(
                                    unit.officers, desc.get("action_name")
                                )
                            if clues:
                                face = {**face, "passive_clues": clues}
                            action_choices.append(
                                {
                                    "option": opt_i,
                                    "face_index": face_i,
                                    "kind": "officer" if desc.get("is_officer_discard") else "card",
                                    "face": face,
                                }
                            )
                        d = (
                            tf(
                                "log.choose_action",
                                label=action_mod.unit_log_label(unit),
                                options=" ".join(
                                    f'{i}:"{possible[i][1].get("name")}"' for i in labels
                                ),
                            )
                        )
                        pick = yield ChoiceRequest(
                            player_id=unit.player.agent_id(),
                            choicetype=ChoiceType.CHOOSE_ACTION,
                            options=labels,
                            num_choices=1,
                            description=d,
                            payload={
                                "unit_index": unit.index(),
                                "unit_type_label": unit_type_label(unit.unittype),
                                "card_id": actioncard,
                                "actions": action_choices,
                            },
                        )
                        choice_i = pick[0]
                    else:
                        yield ChoiceRequest(
                            player_id=unit.player.agent_id(),
                            choicetype=ChoiceType.YES_NO,
                            options=[0],
                            num_choices=1,
                            description=t("log.frustration.none_available"),
                            payload={
                                "reason": "no_action",
                                "unit_index": unit.index(),
                                "unit_type_label": unit_type_label(unit.unittype),
                                "card_id": actioncard,
                                "blocked": blocked_faces,
                            },
                        )
                        choice_i = -1

                    unit.actiontaken[action_index] = choice_i
                    while len(unit.action_resolution) <= action_index:
                        unit.action_resolution.append(None)
                    if choice_i < 0:
                        unit.action_resolution[action_index] = {
                            "kind": "frustrated",
                            "face_index": None,
                            "option": -1,
                            "name": None,
                        }
                        unit.become_frustrated()
                        self.note_shaping("frustrated", unit.player.number)
                        label = action_mod.unit_log_label(unit)
                        msg = frustration_line(label, blocked_faces)
                        self.round_action_summaries.append(msg)
                        self._broadcast(
                            msg,
                            kind="frustrated",
                            unit_index=unit_idx,
                            card_id=actioncard,
                            zone=unit.zone(),
                            blocked=blocked_faces,
                            queues=action_mod.hidden_queue_summary(self),
                            event_type=EVENT_ACTION,
                            actor=unit.player.number,
                            target=unit_idx,
                            amount=-1,
                            card_visible=True,
                        )
                        yield from action_mod.pause_after_action(self, msg)
                    else:
                        face_i, desc = possible[choice_i]
                        kind = (
                            "officer"
                            if desc.get("is_officer_discard")
                            else "card"
                        )
                        unit.action_resolution[action_index] = {
                            "kind": kind,
                            "face_index": face_i if kind == "card" else None,
                            "option": choice_i,
                            "name": desc.get("name"),
                            "action_name": desc.get("action_name"),
                        }
                        unit_idx = unit.index()
                        summary = yield from action_mod.resolve_action(
                            self, unit_idx, desc, actioncard
                        )
                        self.note_resolved_action(
                            unit.player.number, desc.get("action_name")
                        )
                        self._broadcast(
                            summary,
                            event_type=1,
                            actor=unit.player.number,
                            card_id=actioncard,
                            card_visible=True,
                            amount=choice_i,
                        )
                        early = self._finished_result()
                        if early is not None:
                            return early
                        yield from action_mod.pause_after_action(self, summary)

                action_index += 1

            self.acting_unit_index = None

            # Advance / mauling / resistance EOR (combined event queue)
            self.rounds.next_stage()
            yield from self._resolve_end_of_round_events()

            # Bookkeeping
            self.rounds.next_stage()
            self._broadcast(t("log.bookkeeping"))
            lost = initial_units - len(self.convoy.units)
            self.stats.units_lost = max(self.stats.units_lost, lost)

            for pl in self.players:
                card_limit = MIN_PLAYER_CARD_LIMIT
                for u in self.convoy.units:
                    if u.player is pl and UNIT_TYPE_STR[u.unittype] == "logistics":
                        card_limit += sum(1 for c in u.carry if c == 0)
                        break
                if len(pl.action_cards) > card_limit:
                    to_discard = len(pl.action_cards) - card_limit
                    discard = yield ChoiceRequest(
                        player_id=pl.agent_id(),
                        choicetype=ChoiceType.CHOOSE_CARDS_TO_DISCARD,
                        options=list(pl.action_cards),
                        num_choices=to_discard,
                        description=(
                            tf("log.hand_limit", limit=card_limit, n=to_discard)
                        ),
                    )
                    pl.discard(list(discard))

            for pl in self._players_earning_promotion():
                if self.promotion_pool_size > 0 and self.promotion_pool_remaining <= 0:
                    break
                pl.promotion_points += 1
                if self.promotion_pool_size > 0:
                    self.promotion_pool_remaining = max(
                        0, self.promotion_pool_remaining - 1
                    )
                if self.balance_trace:
                    self.trace_promotion_income.append(
                        {
                            "player": pl.number,
                            "round": self.rounds.count if self.rounds else 0,
                            "sources": dict(self.round_cash_sources[pl.number]),
                        }
                    )
                self._broadcast(
                    tf("log.promotion_point", name=player_log_name(pl)),
                    event_type=EVENT_PROMOTE,
                    actor=pl.number,
                    amount=1,
                )

            from .configs import get_config as _get_config

            if self.promotion_pool_size > 0 and self.promotion_pool_remaining <= 0:
                early = self._end_most_promotion(reason="promotion_pool")
            elif bool(getattr(_get_config(), "CASH_WIN_AT_END_OF_ROUND", False)):
                early = self._check_end_of_round_victories()
            else:
                early = self._check_promotion_victory()
            if early is not None:
                return early

            if not self.resistance.active and self.round_resistance_damage > 0:
                # count kills when resistance was destroyed this round
                if self.resistance.status == "destroyed":
                    self.stats.record_resistance_kill()

            if len(self.convoy.units) <= len(self.players):
                return self._end_game(None, t("log.convoy_collapsed"), reason="convoy")

            if self.rounds.count + 1 >= self.max_rounds:
                return self._end_game(None, t("log.max_rounds"), reason="max_rounds")

            for unit in self.convoy.units:
                # Action cards (and tiring marks) stay until Rest; only clear stance.
                unit.clear_round_flags()

            score_parts = [
                tf(
                    "log.score_player",
                    name=player_log_name(pl),
                    pp=pl.promotion_points,
                    cash=raha(pl.total_cash),
                )
                for pl in self.players
            ]
            self._broadcast(tf("log.score", parts=", ".join(score_parts)))

            self._broadcast(tf("log.round_end", n=self.rounds.count))
            if getattr(self, "pause_after_actions", True):
                yield ChoiceRequest(
                    player_id=f"player_{getattr(self, 'human_seat', 0)}",
                    choicetype=ChoiceType.LOG_PAUSE,
                    options=[0],
                    num_choices=1,
                    description=t("log.press_continue")
                )
            self.rounds.next_round()

        return self._end_game(None, t("log.game_over"), reason="other")

    def _players_earning_promotion(self) -> list[Player]:
        """Players who receive a promotion point for this round's cash.

        With ``SOLE_CASH_LEAD_FOR_PROMOTION``, only a player who earned strictly
        more than every other player gets the point. Otherwise every player
        tied for the highest amount (above zero) gets one.
        """
        from .configs import get_config

        if not self.players:
            return []
        best = max(pl.this_round_cash for pl in self.players)
        if best <= 0:
            return []
        leaders = [pl for pl in self.players if pl.this_round_cash == best]
        sole = bool(getattr(get_config(), "SOLE_CASH_LEAD_FOR_PROMOTION", True))
        if sole and len(leaders) != 1:
            return []
        return leaders

    def _compute_ranking(self) -> list[dict]:
        rows = [p.to_json() for p in self.players]
        return sorted(rows, key=lambda k: (-k["promotion_points"], -k["total_cash"]))

    def _ranking_with_winner(self, winner: Player) -> list[dict]:
        """Force ``winner`` to 1st; others by normal PP then cash."""
        rest = [p.to_json() for p in self.players if p is not winner]
        rest.sort(key=lambda k: (-k["promotion_points"], -k["total_cash"]))
        return [winner.to_json()] + rest

    def sell_income(self) -> tuple[int, bool]:
        """Cash a sell action pays, and whether those cards leave the game."""
        from .configs import get_config

        cfg = get_config()
        reward = int(getattr(cfg, "CASH_IN_REWARD", 1))
        remove = bool(getattr(cfg, "CASH_IN_REMOVES_FROM_PLAY", False))
        return reward, remove

    def apply_card_cash(self, player: Player, cards: list[int]) -> int:
        """Turn cards into cash. Retire profile removes them from the game."""
        reward, remove = self.sell_income()
        chosen = list(cards)
        if remove:
            player.remove_from_play(chosen)
            source = "retire cards"
        else:
            player.discard(chosen)
            source = "cash in cards"
        player.get_cash(reward, source=source)
        if self.balance_trace:
            deck = player.action_deck
            self.trace_cash_ins.append(
                {
                    "player": player.number,
                    "reward": reward,
                    "removed": remove,
                    "cards": [
                        {
                            "id": int(card),
                            "name": deck.label(card) if deck is not None else str(card),
                        }
                        for card in chosen
                    ],
                }
            )
        return reward

    def _end_game(
        self, winner: Player | None, message: str, *, reason: str = "other"
    ) -> StepResult:
        """Mark terminal. If ``winner`` is set, they are ranked first."""
        self.end_reason = reason
        if winner is not None:
            ranking = self._ranking_with_winner(winner)
        else:
            ranking = self._compute_ranking()
        self.terminal = True
        self.ranking = ranking
        self._end_message = message
        rounds = self.rounds.count if self.rounds else 0
        self.stats.finalize(ranking, rounds)
        self._broadcast(message)
        return StepResult(terminal=True, ranking=ranking, message=message)

    def _finished_result(self) -> StepResult | None:
        if not self.terminal:
            return None
        return StepResult(
            terminal=True,
            ranking=self.ranking,
            message=self._end_message or t("log.game_over"),
        )

    def _leaders_by(self, key) -> list[Player]:
        if not self.players:
            return []
        best = max(key(p) for p in self.players)
        return [p for p in self.players if key(p) == best]

    def _end_most_cash(self, *, reason: str = "money_pool") -> StepResult:
        leaders = self._leaders_by(lambda p: p.total_cash)
        if len(leaders) == 1:
            winner = leaders[0]
            return self._end_game(
                winner,
                tf(
                    "log.win_money_pool",
                    name=player_log_name(winner),
                    cash=raha(winner.total_cash),
                ),
                reason=reason,
            )
        return self._end_game(
            None,
            t("log.win_money_pool_tie"),
            reason=f"{reason}_tie",
        )

    def _end_most_promotion(self, *, reason: str = "promotion_pool") -> StepResult:
        leaders = self._leaders_by(lambda p: p.promotion_points)
        if len(leaders) == 1:
            winner = leaders[0]
            return self._end_game(
                winner,
                tf(
                    "log.win_pp_pool",
                    name=player_log_name(winner),
                    pp=winner.promotion_points,
                ),
                reason=reason,
            )
        return self._end_game(
            None,
            t("log.win_pp_pool_tie"),
            reason=f"{reason}_tie",
        )

    def check_money_pool_exhausted(self) -> StepResult | None:
        """End when the damage/money deck has no cards left to draw."""
        if self.terminal:
            return self._finished_result()
        if not self.damage_deck_exhausted():
            return None
        return self._end_most_cash()

    def _on_cash_gained(self, player: Player, before: int) -> None:
        """Instant win when total_cash first crosses CASH_TO_WIN (mid-round OK)."""
        if self.terminal:
            return
        from .configs import get_config
        from .config import CASH_TO_WIN

        if bool(getattr(get_config(), "CASH_WIN_AT_END_OF_ROUND", False)):
            return
        if CASH_TO_WIN <= 0:
            return
        if before < CASH_TO_WIN <= player.total_cash:
            self._end_game(
                player,
                tf(
                    "log.win_cash",
                    name=player_log_name(player),
                    cash=raha(player.total_cash),
                    target=raha(CASH_TO_WIN),
                ),
                reason="cash",
            )

    def _cash_threshold_leaders(self) -> list[Player]:
        """Players tied for most cash, if anyone has reached CASH_TO_WIN."""
        from .config import CASH_TO_WIN

        if CASH_TO_WIN <= 0 or not self.players:
            return []
        best = max(p.total_cash for p in self.players)
        if best < CASH_TO_WIN:
            return []
        return [p for p in self.players if p.total_cash == best]

    def _sole_promotion_winner(self) -> Player | None:
        """Sole promotion winner this check, or None (may enter sudden death)."""
        from .config import PROMOTION_POINTS_TO_WIN

        if PROMOTION_POINTS_TO_WIN <= 0:
            return None
        at_target = [
            p for p in self.players if p.promotion_points >= PROMOTION_POINTS_TO_WIN
        ]
        if not self.sudden_death_pp:
            if len(at_target) == 1:
                return at_target[0]
            return None
        max_pp = max(p.promotion_points for p in self.players)
        leaders = [p for p in self.players if p.promotion_points == max_pp]
        if len(leaders) == 1:
            return leaders[0]
        return None

    def _check_end_of_round_victories(self) -> StepResult | None:
        """End-of-round cash race plus promotion, with cross-win ties."""
        if self.terminal:
            return self._finished_result()
        from .config import CASH_TO_WIN, PROMOTION_POINTS_TO_WIN

        cash_leaders = self._cash_threshold_leaders()
        cash_winner = cash_leaders[0] if len(cash_leaders) == 1 else None
        cash_tied = len(cash_leaders) >= 2
        pp_winner = self._sole_promotion_winner()

        if cash_winner is not None and pp_winner is not None and cash_winner is not pp_winner:
            return self._end_game(None, t("log.win_tie"), reason="tie")

        if cash_tied:
            if pp_winner is not None:
                # No sole cash winner; promotion can still decide alone.
                return self._end_game(
                    pp_winner,
                    tf(
                        "log.win_pp",
                        name=player_log_name(pp_winner),
                        pp=pp_winner.promotion_points,
                        target=PROMOTION_POINTS_TO_WIN,
                    ),
                    reason="promotion",
                )
            return self._end_game(
                None,
                tf("log.win_cash_tie", target=raha(CASH_TO_WIN)),
                reason="cash_tie",
            )

        if cash_winner is not None:
            return self._end_game(
                cash_winner,
                tf(
                    "log.win_cash",
                    name=player_log_name(cash_winner),
                    cash=raha(cash_winner.total_cash),
                    target=raha(CASH_TO_WIN),
                ),
                reason="cash",
            )

        if pp_winner is not None:
            reason = "sudden_death" if self.sudden_death_pp else "promotion"
            key = "log.win_sudden" if self.sudden_death_pp else "log.win_pp"
            kwargs = {
                "name": player_log_name(pp_winner),
                "pp": pp_winner.promotion_points,
            }
            if not self.sudden_death_pp:
                kwargs["target"] = PROMOTION_POINTS_TO_WIN
            return self._end_game(pp_winner, tf(key, **kwargs), reason=reason)

        # Contested promotion threshold → sudden death (same as before).
        if PROMOTION_POINTS_TO_WIN > 0 and not self.sudden_death_pp:
            at_target = [
                p
                for p in self.players
                if p.promotion_points >= PROMOTION_POINTS_TO_WIN
            ]
            if len(at_target) >= 2:
                self.sudden_death_pp = True
                names = ", ".join(player_log_name(p) for p in at_target)
                self._broadcast(
                    tf(
                        "log.sudden_death",
                        names=names,
                        target=PROMOTION_POINTS_TO_WIN,
                    )
                )
        return None

    def _check_promotion_victory(self) -> StepResult | None:
        """
        First sole player to PROMOTION_POINTS_TO_WIN wins.

        If several reach the threshold on the same award, enter sudden death
        until one player has strictly more PP than every other.
        """
        if self.terminal:
            return self._finished_result()
        from .config import PROMOTION_POINTS_TO_WIN

        if PROMOTION_POINTS_TO_WIN <= 0:
            return None

        at_target = [
            p
            for p in self.players
            if p.promotion_points >= PROMOTION_POINTS_TO_WIN
        ]

        if not self.sudden_death_pp:
            if len(at_target) == 1:
                return self._end_game(
                    at_target[0],
                    tf(
                        "log.win_pp",
                        name=player_log_name(at_target[0]),
                        pp=at_target[0].promotion_points,
                        target=PROMOTION_POINTS_TO_WIN,
                    ),
                    reason="promotion",
                )
            if len(at_target) >= 2:
                self.sudden_death_pp = True
                names = ", ".join(player_log_name(p) for p in at_target)
                self._broadcast(
                    tf(
                        "log.sudden_death",
                        names=names,
                        target=PROMOTION_POINTS_TO_WIN,
                    )
                )
                return None
            return None

        # Sudden death: sole leader (any PP) wins.
        max_pp = max(p.promotion_points for p in self.players)
        leaders = [p for p in self.players if p.promotion_points == max_pp]
        if len(leaders) == 1:
            return self._end_game(
                leaders[0],
                tf(
                    "log.win_sudden",
                    name=player_log_name(leaders[0]),
                    pp=max_pp,
                ),
                reason="sudden_death",
            )
        return None
