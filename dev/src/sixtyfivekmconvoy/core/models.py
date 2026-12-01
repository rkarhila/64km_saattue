"""Domain models: Player, Unit, Convoy, Resistance."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .constants import UNIT_TYPE_STR
from .cards import CardDeck, OfficerCard
from .i18n import t, tf, unit_type_label

if TYPE_CHECKING:
    from .engine import GameEngine


class UnitType:
    PANZER = 0
    INFANTRY = 1
    LOGISTICS = 2


class Player:
    def __init__(self, number: int, name: str | None = None):
        self.number = number
        self.name = name or f"player_{number}"
        self.this_round_cash = 0
        self.total_cash = 0
        self.round_counters: list[dict] = []
        self.bank_counters: list[dict] = []
        # Attack cards kept as physical money tokens (damage-deck or mauling).
        self.money_cards: list[int] = []
        self.promotion_points = 0
        self.action_cards: list[int] = []
        self.action_deck: CardDeck | None = None
        self.engine: GameEngine | None = None

    def agent_id(self) -> str:
        return f"player_{self.number}"

    def get_cash(self, cash: int, *, source: str | None = None) -> None:
        if cash == 0:
            return
        before = self.total_cash
        self.this_round_cash += cash
        self.total_cash += cash
        if self.engine is not None and cash > 0:
            self.round_counters.extend(self.engine.draw_money(cash))
        ledger = getattr(self.engine, "cash_sources", None) if self.engine is not None else None
        if ledger is not None and source and cash > 0:
            ledger[self.number][source] += int(cash)
        round_ledger = (
            getattr(self.engine, "round_cash_sources", None)
            if self.engine is not None
            else None
        )
        if round_ledger is not None and source and cash > 0:
            round_ledger[self.number][source] += int(cash)
        if self.engine is not None and cash > 0:
            from sixtyfivekmconvoy.rl.events import EVENT_CASH

            self.engine._note_event(EVENT_CASH, actor=self.number, amount=int(cash))
            self.engine._on_cash_gained(self, before)

    def bank_round_cash(self) -> None:
        """Move this round's counters into the player's total pool."""
        self.bank_counters.extend(self.round_counters)
        self.round_counters = []
        self.this_round_cash = 0

    def pay_cash(self, amount: int) -> int:
        """Spend counters, bank first. Returns how much total cash fell."""
        if amount <= 0:
            return 0
        owed = min(amount, self.total_cash)
        if self.engine is None:
            self.total_cash -= owed
            return owed
        paid = self.engine.pay_counters(self.bank_counters, owed)
        if paid < owed:
            from_round = self.engine.pay_counters(self.round_counters, owed - paid)
            self.this_round_cash = max(0, self.this_round_cash - from_round)
            paid += from_round
        self.total_cash -= owed
        return owed

    def can_discard(self, count: int) -> bool:
        return len(self.action_cards) >= count

    def discard(self, cards: list[int]) -> None:
        assert self.action_deck is not None
        for card in cards:
            self.action_cards.remove(card)
            self.action_deck.discard_card(card)

    def remove_from_play(self, cards: list[int]) -> None:
        """Drop cards out of the game. They do not enter the discard."""
        assert self.action_deck is not None
        for card in cards:
            self.action_cards.remove(card)
            self.action_deck.remove_from_play(card)

    def place_action_card(self, card: int) -> None:
        self.action_cards.remove(card)

    def draw_card(self, count: int = 1) -> None:
        """Draw up to `count` cards. Stop if the deck and discard are both empty."""
        assert self.action_deck is not None
        for _ in range(count):
            if not self.action_deck.deck and not self.action_deck.discard:
                break
            self.action_cards.append(self.action_deck.get_card())
        self.action_cards.sort()

    def to_json(self, playerview: Player | None = None) -> dict:
        data = {
            "number": self.number,
            "name": self.name,
            "cash_this_round": self.this_round_cash,
            "total_cash": self.total_cash,
            "round_counters": [dict(counter) for counter in self.round_counters],
            "bank_counters": [dict(counter) for counter in self.bank_counters],
            "promotion_points": self.promotion_points,
            "card_count": len(self.action_cards),
        }
        money_views: list[dict] = []
        for cid in self.money_cards:
            view: dict = {"id": cid}
            desc = None
            if self.engine is not None:
                damage_deck = getattr(self.engine, "damage_deck", None)
                if (
                    damage_deck is not None
                    and cid in getattr(damage_deck, "names_and_effects", {})
                ):
                    desc = damage_deck.describe(cid)
                else:
                    mauling = getattr(self.engine, "mauling_deck", None)
                    if mauling is not None:
                        desc = mauling.describe(cid)
            if isinstance(desc, dict):
                view.update(desc)
                view["id"] = cid
            money_views.append(view)
        data["money_cards"] = money_views
        if self.action_deck is not None:
            deck_n, discard_n = self.action_deck.get_sizes()
        else:
            deck_n, discard_n = 0, 0
        data["deck"] = deck_n
        data["discard"] = discard_n
        if playerview is None or playerview is self:
            data["cards"] = list(self.action_cards)
        return data


class Unit:
    type_to_str = UNIT_TYPE_STR

    def __init__(self, player: Player, unittype: int):
        self.player = player
        self.unittype = unittype
        self.carry: list[int] = [0, 0, 0]
        self.atrocities = 0
        # Active this-round action cards. None = slot already discarded (placeholder).
        self.actioncard: list[int | None] = []
        self.actiontaken: list[int | None] = []
        # Parallel to actiontaken: how the choice resolved (for UI reveal / highlight).
        self.action_resolution: list[dict | None] = []
        # Parallel to actioncard: increases tiredness (True) when kept as a marker.
        self.action_tiring: list[bool] = []
        # Parallel to actioncard: upside-down = under the influence.
        self.action_flipped: list[bool] = []
        # Legacy parallel flag (active cards are never tucked; old store is).
        self.action_tucked: list[bool] = []
        # Prior-round markers kept only for tiredness / under_influence (never resolved).
        self.old_actioncard: list[int] = []
        self.old_action_tiring: list[bool] = []
        self.old_action_flipped: list[bool] = []
        # Action-card stack indices revealed to all (e.g. Order peek on a neighbour).
        self.revealed_card_indices: set[int] = set()
        self.convoy: Convoy | None = None
        self.engine: GameEngine | None = None
        self.defending: str | None = None
        self.had_defended = False
        self.current_action_type: str | None = None
        self.officers: list[OfficerCard] = []
        self.pillage_cards: list[dict] = []
        self.damage_markers: list[dict] = []
        # Damage-deck T cards held on the unit until Rest or elimination.
        # Returned to the damage discard (used by mauling) then.
        self.tiring_damage_cards: list[dict] = []

    @staticmethod
    def _marker_is_tiring_damage(marker: dict) -> bool:
        face = marker.get("damage_face", marker.get("damage"))
        return face == "T" or str(face).upper() == "T"

    def _sync_old_markers(self) -> None:
        n = len(self.old_actioncard)
        while len(self.old_action_tiring) < n:
            self.old_action_tiring.append(False)
        while len(self.old_action_flipped) < n:
            self.old_action_flipped.append(False)
        if len(self.old_action_tiring) > n:
            self.old_action_tiring = self.old_action_tiring[:n]
        if len(self.old_action_flipped) > n:
            self.old_action_flipped = self.old_action_flipped[:n]

    @property
    def tired(self) -> int:
        """Tiredness: tiring active/old action cards + attached T damage cards."""
        self._sync_action_markers()
        self._sync_old_markers()
        from_active = sum(
            1
            for i, flagged in enumerate(self.action_tiring)
            if flagged and self.actioncard[i] is not None
        )
        from_old = sum(1 for flagged in self.old_action_tiring if flagged)
        return from_active + from_old + len(self.tiring_damage_cards)

    @tired.setter
    def tired(self, value: int) -> None:
        """Compat setter for tests: pad old markers and mark that many as tiring."""
        want = max(0, int(value))
        self._sync_action_markers()
        for i, card_id in enumerate(self.actioncard):
            if card_id is not None:
                self.action_tiring[i] = False
        self.old_actioncard = []
        self.old_action_tiring = []
        self.old_action_flipped = []
        while len(self.old_actioncard) < want:
            self.old_actioncard.append(0)
            self.old_action_tiring.append(True)
            self.old_action_flipped.append(False)

    @property
    def under_influence(self) -> int:
        """Influence: flipped active and old action-card markers."""
        self._sync_action_markers()
        self._sync_old_markers()
        from_active = sum(
            1
            for i, flipped in enumerate(self.action_flipped)
            if flipped and self.actioncard[i] is not None
        )
        from_old = sum(1 for flipped in self.old_action_flipped if flipped)
        return from_active + from_old

    @under_influence.setter
    def under_influence(self, value: int) -> None:
        """Compat setter for tests: pad old markers and flip that many upside down."""
        want = max(0, int(value))
        self._sync_action_markers()
        for i, card_id in enumerate(self.actioncard):
            if card_id is not None:
                self.action_flipped[i] = False
        self._sync_old_markers()
        for i in range(len(self.old_action_flipped)):
            self.old_action_flipped[i] = False
        while len(self.old_actioncard) < want:
            self.old_actioncard.append(0)
            self.old_action_tiring.append(False)
            self.old_action_flipped.append(False)
        self._sync_old_markers()
        for i in range(want):
            self.old_action_flipped[i] = True

    def _sync_action_markers(self) -> None:
        n = len(self.actioncard)
        while len(self.action_tiring) < n:
            self.action_tiring.append(False)
        while len(self.action_flipped) < n:
            self.action_flipped.append(False)
        while len(self.action_tucked) < n:
            self.action_tucked.append(False)
        if len(self.action_tiring) > n:
            self.action_tiring = self.action_tiring[:n]
        if len(self.action_flipped) > n:
            self.action_flipped = self.action_flipped[:n]
        if len(self.action_tucked) > n:
            self.action_tucked = self.action_tucked[:n]
        while len(self.actiontaken) < n:
            self.actiontaken.append(None)
        while len(self.action_resolution) < n:
            self.action_resolution.append(None)
        self._sync_old_markers()

    def _ensure_attached_count(self, n: int) -> None:
        """Pad active slots so mid-round mark_tiring/mark_flipped have cards."""
        while sum(1 for c in self.actioncard if c is not None) < n:
            self.actioncard.append(0)
            self.actiontaken.append(0)
            self.action_resolution.append({"kind": "marker", "name": "marker"})
            self.action_tiring.append(False)
            self.action_flipped.append(False)
            self.action_tucked.append(False)

    def _active_card_indices(self) -> list[int]:
        return [i for i, c in enumerate(self.actioncard) if c is not None]

    def _clear_active_actions(self, *, keep_ghost: bool = False) -> None:
        had_acted = any(a is not None for a in self.actiontaken)
        self.actioncard = []
        self.action_tiring = []
        self.action_flipped = []
        self.action_tucked = []
        self.revealed_card_indices = set()
        if keep_ghost and had_acted:
            self.actiontaken = [0]
            self.action_resolution = [{"kind": "discarded"}]
        else:
            self.actiontaken = []
            self.action_resolution = []

    def _clear_old_markers(self) -> None:
        self.old_actioncard = []
        self.old_action_tiring = []
        self.old_action_flipped = []

    def clear_state(self) -> None:
        """Full reset of attached actions (used when leaving the convoy, etc.)."""
        self._clear_active_actions(keep_ghost=False)
        self._clear_old_markers()
        self.current_action_type = None
        self.defending = None

    def clear_round_flags(self) -> None:
        """Archive kept markers into old store; clear active stack for next assign."""
        self.compact_action_slots()
        self._sync_action_markers()
        for i, card_id in enumerate(self.actioncard):
            if card_id is None:
                continue
            self.old_actioncard.append(int(card_id))
            self.old_action_tiring.append(bool(self.action_tiring[i]))
            self.old_action_flipped.append(bool(self.action_flipped[i]))
        # Drop Rest/Exit ghosts and every active slot so wave 0 is free next round.
        self._clear_active_actions(keep_ghost=False)
        self.current_action_type = None
        self.defending = None

    def compact_action_slots(self) -> None:
        """Remove discarded (None) placeholders from the active stack."""
        self._sync_action_markers()
        keep = [i for i, c in enumerate(self.actioncard) if c is not None]
        self.actioncard = [self.actioncard[i] for i in keep]
        self.actiontaken = [self.actiontaken[i] for i in keep]
        self.action_resolution = [self.action_resolution[i] for i in keep]
        self.action_tiring = [self.action_tiring[i] for i in keep]
        self.action_flipped = [self.action_flipped[i] for i in keep]
        self.action_tucked = [False for _ in keep]
        self.revealed_card_indices = {
            new_i
            for new_i, old_i in enumerate(keep)
            if old_i in self.revealed_card_indices
        }

    def discard_attached_actions(self) -> list[int]:
        """Send every active and old action card to the player's discard."""
        self._sync_old_markers()
        cards = [c for c in self.actioncard if c is not None]
        cards.extend(self.old_actioncard)
        deck = self.player.action_deck
        if deck is not None:
            for card in cards:
                deck.discard_card(card)
        # Keep a ghost "acted" record so same-round convoy order checks still work
        # after Rest/Exit discard the physical cards.
        self._clear_active_actions(keep_ghost=True)
        self._clear_old_markers()
        return cards

    def _discard_slot(self, index: int) -> int | None:
        """Discard one attached slot to the pile; leave a None placeholder."""
        self._sync_action_markers()
        if index < 0 or index >= len(self.actioncard):
            return None
        card_id = self.actioncard[index]
        if card_id is None:
            return None
        deck = self.player.action_deck
        if deck is not None:
            deck.discard_card(card_id)
        self.actioncard[index] = None
        self.action_tiring[index] = False
        self.action_flipped[index] = False
        self.action_tucked[index] = False
        self.revealed_card_indices.discard(index)
        return card_id

    def settle_played_card(
        self,
        card_id: int,
        index: int | None = None,
        *,
        tiring: bool = False,
        flipped: bool = False,
        discard_if_free: bool = True,
    ) -> str:
        """Keep the action card as a marker, discard it, or leave it free (Order).

        Returns ``\"kept\"``, ``\"discarded\"``, or ``\"free\"``.
        """
        self._sync_action_markers()
        # Keep if the face asks for it, or the card was already marked mid-resolve
        # (e.g. pillage loot intoxicated the current action card).
        already_tiring = False
        already_flipped = False
        if (
            index is not None
            and 0 <= index < len(self.actioncard)
            and self.actioncard[index] == card_id
        ):
            already_tiring = bool(self.action_tiring[index])
            already_flipped = bool(self.action_flipped[index])
        keep = bool(tiring or flipped or already_tiring or already_flipped)

        def _attach_at(idx: int) -> None:
            if tiring or already_tiring:
                self.action_tiring[idx] = True
            if flipped or already_flipped:
                self.action_flipped[idx] = True

        if keep:
            if (
                index is not None
                and 0 <= index < len(self.actioncard)
                and self.actioncard[index] == card_id
            ):
                _attach_at(index)
                return "kept"
            if card_id in self.actioncard:
                idx = self.actioncard.index(card_id)
                _attach_at(idx)
                return "kept"
            # Ordered / detached card that must stay as a marker on this unit.
            self.actioncard.append(card_id)
            self.actiontaken.append(0)
            self.action_resolution.append(
                {"kind": "card", "name": "marker", "action_name": None}
            )
            self.action_tiring.append(bool(tiring))
            self.action_flipped.append(bool(flipped))
            self.action_tucked.append(False)
            return "kept"

        if (
            index is not None
            and 0 <= index < len(self.actioncard)
            and self.actioncard[index] == card_id
        ):
            if discard_if_free:
                self._discard_slot(index)
                return "discarded"
            return "free"
        if discard_if_free and card_id in self.actioncard:
            self._discard_slot(self.actioncard.index(card_id))
            return "discarded"
        return "free"

    def is_defending(self) -> bool:
        return self.current_action_type == "defending"

    def is_resting(self) -> bool:
        return self.current_action_type == "resting"

    def is_damaged(self) -> bool:
        return len(self.carry) == 0

    def index(self) -> int:
        assert self.convoy is not None
        return self.convoy.get_unit_index(self)

    def position(self) -> int:
        return self.index() + 1

    def zone(self) -> str:
        assert self.convoy is not None
        return self.convoy.get_unit_zone(self)

    def get_neighbours(self) -> list[Unit | None]:
        assert self.convoy is not None
        idx = self.index()
        preceding = self.convoy.units[idx - 1] if idx > 0 else None
        following = (
            self.convoy.units[idx + 1] if idx < len(self.convoy.units) - 1 else None
        )
        return [preceding, following]

    def apply_damage(
        self,
        damage: int,
        discards: int = 0,
        damage_for_not_discarding: int = 1,
        discard_choice: list[int] | None = None,
        cards_to_discard: list[int] | None = None,
    ) -> int:
        """Apply damage. Optional discard-to-soak handled by engine via ChoiceRequest."""
        if discards > 0 and len(self.player.action_cards) >= discards:
            if discard_choice is not None and discard_choice[0] == 1:
                assert cards_to_discard is not None
                self.player.discard(cards_to_discard)
            else:
                damage += damage_for_not_discarding
        if damage >= len(self.carry):
            self.carry = []
            self.pillage_cards.clear()
            return -1
        for _ in range(damage):
            self.carry.pop()
        return len(self.carry)

    def gain_loot(self, loot: int | list | str) -> list[int]:
        if isinstance(loot, int):
            loot = [loot]
        elif isinstance(loot, str):
            loot = [int(loot)]
        self.carry.extend(loot)
        self.carry.sort(reverse=True)
        capacity = 3
        for officer in self.officers:
            if officer.passive_effect == "extra_carry_capacity":
                capacity = 4
                break
        dropped = self.carry[capacity:]
        self.carry = self.carry[:capacity]
        return [d for d in dropped if d > 0]

    def gain_atrocities(self, atrocity: int) -> None:
        self.atrocities += atrocity

    def mark_tiring(self, card_index: int | None = None) -> bool:
        """Mark an attached action card as tiring. Returns True if a card was marked."""
        self._sync_action_markers()
        if card_index is not None and 0 <= card_index < len(self.actioncard):
            if self.actioncard[card_index] is None:
                return False
            if not self.action_tiring[card_index]:
                self.action_tiring[card_index] = True
                return True
            return False
        for i, card_id in enumerate(self.actioncard):
            if card_id is not None and not self.action_tiring[i]:
                self.action_tiring[i] = True
                return True
        self._sync_old_markers()
        for i in range(len(self.old_actioncard)):
            if not self.old_action_tiring[i]:
                self.old_action_tiring[i] = True
                return True
        # No unmarked card — pad an old marker (status-only).
        self.old_actioncard.append(0)
        self.old_action_tiring.append(True)
        self.old_action_flipped.append(False)
        return True

    def mark_flipped(self, card_index: int | None = None) -> bool:
        """Flip an attached action card upside down (under the influence)."""
        self._sync_action_markers()
        if card_index is not None and 0 <= card_index < len(self.actioncard):
            if self.actioncard[card_index] is None:
                return False
            if not self.action_flipped[card_index]:
                self.action_flipped[card_index] = True
                return True
            return False
        for i, card_id in enumerate(self.actioncard):
            if card_id is not None and not self.action_flipped[i]:
                self.action_flipped[i] = True
                return True
        self._sync_old_markers()
        for i in range(len(self.old_actioncard)):
            if not self.old_action_flipped[i]:
                self.old_action_flipped[i] = True
                return True
        self.old_actioncard.append(0)
        self.old_action_tiring.append(False)
        self.old_action_flipped.append(True)
        return True

    def clear_influence(self) -> None:
        """Unflip all attached cards (sober up) without discarding them."""
        self._sync_action_markers()
        for i in range(len(self.action_flipped)):
            self.action_flipped[i] = False
        self._sync_old_markers()
        for i in range(len(self.old_action_flipped)):
            self.old_action_flipped[i] = False

    def tire(self, card_index: int | None = None) -> None:
        """Add one tiredness by marking an action card."""
        self.mark_tiring(card_index)

    def tiring_marker_slots(self) -> list[tuple[int, int]]:
        """``(stack_index, card_id)`` for each active tiring action-card marker."""
        self._sync_action_markers()
        return [
            (i, card_id)
            for i, card_id in enumerate(self.actioncard)
            if card_id is not None and self.action_tiring[i]
        ]

    def old_tiring_marker_slots(self) -> list[tuple[int, int]]:
        """``(old_index, card_id)`` for each prior-round tiring marker."""
        self._sync_old_markers()
        return [
            (i, card_id)
            for i, card_id in enumerate(self.old_actioncard)
            if self.old_action_tiring[i]
        ]

    def attach_tiring_damage_card(self, marker: dict) -> None:
        """Hold a T damage-deck card on this unit until Rest or elimination."""
        held = dict(marker)
        held["damage_face"] = "T"
        held["tiring"] = True
        held["increases_tiredness"] = True
        self.tiring_damage_cards.append(held)

    def tiredness_marker_choices(self) -> list[dict]:
        """Unified tiredness markers for Service: old/active action cards and T damage."""
        choices: list[dict] = []
        for idx, card_id in self.old_tiring_marker_slots():
            choices.append(
                {
                    "kind": "old_action",
                    "index": idx,
                    "card_id": card_id,
                    "flipped": bool(self.old_action_flipped[idx]),
                }
            )
        for idx, card_id in self.tiring_marker_slots():
            choices.append(
                {
                    "kind": "action",
                    "index": idx,
                    "card_id": card_id,
                    "flipped": (
                        idx < len(self.action_flipped)
                        and bool(self.action_flipped[idx])
                    ),
                }
            )
        for di, marker in enumerate(self.tiring_damage_cards):
            choices.append(
                {
                    "kind": "damage",
                    "index": di,
                    "card_id": marker.get("damage_card_id") or marker.get("id"),
                    "flipped": False,
                    "damage_face": "T",
                }
            )
        return choices

    def discard_tiring_at(self, indices: list[int]) -> int:
        """Discard specific active tiring action-card slots. Returns how many discarded."""
        self._sync_action_markers()
        cleared = 0
        for i in indices:
            if (
                0 <= i < len(self.actioncard)
                and self.actioncard[i] is not None
                and self.action_tiring[i]
            ):
                self._discard_slot(i)
                cleared += 1
        return cleared

    def discard_old_tiring_at(self, indices: list[int]) -> int:
        """Discard specific old-marker tiring slots. Returns how many discarded."""
        self._sync_old_markers()
        if not indices:
            return 0
        want = set(int(i) for i in indices)
        deck = self.player.action_deck if self.player is not None else None
        kept_cards: list[int] = []
        kept_tiring: list[bool] = []
        kept_flipped: list[bool] = []
        cleared = 0
        for i, card_id in enumerate(self.old_actioncard):
            if i in want and self.old_action_tiring[i]:
                if deck is not None:
                    deck.discard_card(card_id)
                cleared += 1
                continue
            kept_cards.append(card_id)
            kept_tiring.append(self.old_action_tiring[i])
            kept_flipped.append(self.old_action_flipped[i])
        self.old_actioncard = kept_cards
        self.old_action_tiring = kept_tiring
        self.old_action_flipped = kept_flipped
        return cleared

    def discard_tiring_damage_at(self, indices: list[int]) -> int:
        """Discard specific held T damage cards to the damage discard. Returns count."""
        if not indices:
            return 0
        engine = self.engine
        want = set(int(i) for i in indices)
        kept: list[dict] = []
        cleared = 0
        for i, marker in enumerate(self.tiring_damage_cards):
            if i in want:
                if engine is not None:
                    engine._discard_tiring_damage_marker(marker)
                cleared += 1
            else:
                kept.append(marker)
        self.tiring_damage_cards = kept
        return cleared

    def clear_tiring_damage_cards(self) -> None:
        """Return every held T damage card to the damage discard."""
        if self.engine is not None:
            self.engine.recycle_tiring_damage_markers(self)
        else:
            self.tiring_damage_cards = []

    def relieve_tiredness(self, n: int = 1) -> int:
        """Discard up to ``n`` tiredness markers (old, then active, then T damage)."""
        want = max(0, int(n))
        cleared = 0
        old_slots = self.old_tiring_marker_slots()
        take_old = [i for i, _ in old_slots[:want]]
        cleared += self.discard_old_tiring_at(take_old)
        remaining = want - cleared
        if remaining > 0:
            action_slots = self.tiring_marker_slots()
            take_actions = [i for i, _ in action_slots[:remaining]]
            cleared += self.discard_tiring_at(take_actions)
            remaining = want - cleared
        if remaining > 0:
            dmg = list(range(min(remaining, len(self.tiring_damage_cards))))
            cleared += self.discard_tiring_damage_at(dmg)
        return cleared

    def become_frustrated(self) -> None:
        if self.under_influence == 0:
            self.mark_flipped()
        else:
            self.mark_tiring()

    def can_rest(self) -> bool:
        """Rest only when tired or under the influence."""
        return self.tired > 0 or self.under_influence > 0

    def can_overtake(self, modifier: int = 1) -> bool:
        if modifier > 0:
            return self.position() > modifier
        if modifier < 0:
            assert self.convoy is not None
            return self.index() < len(self.convoy.units) + modifier
        raise ValueError("Overtaking modifier cannot be 0")

    def bypass_distance(self, modifier: int) -> int:
        """Steps toward the front (positive) or the tail (negative).

        A longer move stops at that end. Zero means there is no room to move.
        """
        steps = int(modifier)
        if steps > 0:
            return min(steps, self.index())
        if steps < 0:
            if self.convoy is None:
                return 0
            room = len(self.convoy.units) - 1 - self.index()
            return -min(-steps, room)
        return 0

    def rest(self) -> None:
        """Return attached action cards and T damage cards to their discards."""
        self.discard_attached_actions()
        self.clear_tiring_damage_cards()
        self.current_action_type = "resting"

    def resolve_defend(self, defense_type: str, defense_reward: str | None = None) -> bool:
        """
        Set this unit's defence stance. `defense_type` is an AttackType letter
        (A/G/S) that will soak matching mauling attack_type hits.

        Soak rewards come from config (see reward_defending); defense_reward is
        ignored and kept only for call-site compatibility.
        """
        from .constants import AttackType

        if defense_type not in AttackType.ALL:
            raise NotImplementedError(
                f"Defense type {defense_type} not implemented "
                f"(expected one of {sorted(AttackType.ALL)})"
            )
        self.defending = defense_type
        self.had_defended = False
        self.current_action_type = "defending"
        return True

    def reward_defending(self) -> None:
        """Grant config soak rewards when this unit soaks a matching attack."""
        from . import config
        from .constants import AttackType

        if self.defending is None:
            return
        rewards = {
            AttackType.AIR: (config.SOAK_AIR_CASH, config.SOAK_AIR_ATROCITIES),
            AttackType.GROUND: (config.SOAK_GROUND_CASH, config.SOAK_GROUND_ATROCITIES),
            AttackType.SABOTAGE: (
                config.SOAK_SABOTAGE_CASH,
                config.SOAK_SABOTAGE_ATROCITIES,
            ),
        }
        cash, atrocities = rewards.get(self.defending, (0, 0))
        if cash > 0:
            source = {
                AttackType.AIR: "soak air",
                AttackType.GROUND: "soak ground",
                AttackType.SABOTAGE: "soak sabotage",
            }.get(self.defending, "soak")
            self.player.get_cash(cash, source=source)
        if atrocities > 0:
            self.gain_atrocities(atrocities)

    def to_json(self, playerview: Player | None = None) -> dict:
        return {
            "player": self.player.number,
            "unit_type": self.type_to_str[self.unittype],
            "unit_type_label": unit_type_label(self.unittype),
            "tiredness": self.tired,
            "under_influence": self.under_influence,
            "atrocities": self.atrocities,
            "carry": list(self.carry),
            "pillage_cards": [
                {
                    "id": card.get("id"),
                    "name": card.get("name") or "?",
                    "reward": dict(card.get("reward") or {}),
                }
                for card in self.pillage_cards
            ],
            "defending": self.defending,
            "damage_markers": [dict(marker) for marker in self.damage_markers],
            "tiring_damage_cards": [dict(marker) for marker in self.tiring_damage_cards],
            "action": self._action_json(playerview),
            "officers": [o.describe() for o in self.officers],
            "zone": self.zone() if self.convoy else None,
        }

    def _action_json(self, playerview: Player | None) -> dict:
        self._sync_action_markers()
        self._sync_old_markers()
        is_owner = playerview is None or playerview is self.player
        stack: list[dict] = []

        # Old markers first: tucked strips for tiredness / influence only.
        for i, card_id in enumerate(self.old_actioncard):
            tiring = bool(self.old_action_tiring[i])
            flipped = bool(self.old_action_flipped[i])
            stack.append(
                {
                    "index": i,
                    "has_card": True,
                    "face_up": is_owner,
                    "card": card_id if is_owner else None,
                    "resolved": True,
                    "tiring": tiring,
                    "increases_tiredness": tiring,
                    "flipped": flipped,
                    "under_influence": flipped,
                    "tucked": True,
                    "marker_kind": "old_action",
                    "actiontaken": 0,
                }
            )

        active = [(i, c) for i, c in enumerate(self.actioncard) if c is not None]
        for i, card_id in active:
            resolution = None
            if i < len(self.action_resolution) and self.action_resolution[i] is not None:
                resolution = self.action_resolution[i]
            elif i < len(self.actiontaken) and self.actiontaken[i] is not None:
                resolution = {
                    "option": self.actiontaken[i],
                    "kind": "card",
                    "face_index": None,
                }
            resolved = resolution is not None
            face_up = (
                is_owner
                or resolved
                or i in getattr(self, "revealed_card_indices", set())
            )
            tiring = i < len(self.action_tiring) and bool(self.action_tiring[i])
            flipped = i < len(self.action_flipped) and bool(self.action_flipped[i])
            entry: dict = {
                "index": i,
                "has_card": True,
                "face_up": face_up,
                "card": card_id if face_up else None,
                "resolved": resolved,
                "tiring": tiring,
                "increases_tiredness": tiring,
                "flipped": flipped,
                "under_influence": flipped,
                "tucked": False,
                "marker_kind": "action",
                "actiontaken": self.actiontaken[i] if i < len(self.actiontaken) else None,
            }
            if resolved and resolution:
                entry["chosen_face_index"] = resolution.get("face_index")
                entry["chosen_kind"] = resolution.get("kind")
                entry["chosen_name"] = resolution.get("name")
                entry["frustrated"] = resolution.get("kind") == "frustrated"
            stack.append(entry)

        if not stack:
            return {"card": None, "face_up": False, "has_card": False, "cards": []}

        # Compat fields prefer the active card when present; else first old marker.
        active_entries = [e for e in stack if not e.get("tucked")]
        top = active_entries[0] if active_entries else stack[0]
        data: dict = {
            "has_card": True,
            "face_up": top["face_up"],
            "card": top["card"],
            "cards": stack,
            "actiontaken": top.get("actiontaken"),
            "resolved": top.get("resolved", False),
        }
        if top.get("resolved"):
            data["chosen_face_index"] = top.get("chosen_face_index")
            data["chosen_kind"] = top.get("chosen_kind")
            data["chosen_name"] = top.get("chosen_name")
            data["frustrated"] = top.get("frustrated", False)
        return data


def _zones_for_players(num_players: int) -> dict[str, list[int]]:
    tables = {
        2: {"A": [1], "B": [2, 3], "C": [4, 5], "E": [-1]},
        3: {"A": [1, 2], "B": [3, 4, 5], "C": [6, 7], "E": [-2, -1]},
        4: {"A": [1, 2, 3], "B": [4, 5, 6], "C": [7, 8, 9], "E": [-3, -2, -1]},
        5: {"A": [1, 2, 3, 4], "B": [5, 6, 7, 8], "C": [9, 10, 11, 12], "E": [-3, -2, -1]},
    }
    if num_players not in tables:
        raise ValueError(f"Unsupported player count: {num_players}")
    zones = tables[num_players]
    return {k: [v - 1 for v in vals] for k, vals in zones.items()}


class Convoy:
    def __init__(self, players: list[Player], engine: GameEngine | None = None):
        self.players = players
        self.engine = engine
        self.units: list[Unit] = []
        for player in players:
            for ut in (UnitType.PANZER, UnitType.INFANTRY, UnitType.LOGISTICS):
                unit = Unit(player, ut)
                unit.convoy = self
                unit.engine = engine
                self.units.append(unit)
        self.zones = _zones_for_players(len(players))
        self.current_actor: int | None = None

    def get_unit_index(self, unit: Unit) -> int:
        return self.units.index(unit)

    def get_unit_position(self, unit: Unit) -> int:
        return self.get_unit_index(unit) + 1

    def get_unit_zone(self, unit: Unit) -> str:
        position = self.get_unit_position(unit)
        exit_positions = [len(self.units) + e + 1 for e in self.zones["E"]]
        # zones['E'] stored 0-based offsets from end (-2,-1) -> convert carefully
        n = len(self.units)
        for e in self.zones["E"]:
            # e is already 0-based relative like -2,-1 after conversion from 1-based
            # Original: zones E = [-2,-1] meaning last two 1-based positions
            # After -1: still negative indices conceptually
            pass
        # Match original logic: position in [len + e for e in zones['E']]
        # where zones['E'] were converted by subtracting 1 from 1-based negatives
        # e.g. 3p: E=[-2,-1] -> after -1: [-3,-2]. len+e: for 9 units -> 6,7 — WRONG
        # Looking at original again:
        # zones start 1-based then subtract 1: E [-2,-1] -> [-3,-2]
        # check: position in [len(units)+e for e in zones['E']]
        # for 9 units: [9-3, 9-2] = [6,7] — that's wrong for "last two"
        # Actually for 3p original before convert: E=[-2,-1]
        # after convert: [v-1 for v in [-2,-1]] = [-3,-2]
        # len+e: 9-3=6, 9-2=7 — still not last two (8,9)...
        # Wait get_unit_zone uses:
        # if position in [ len(self.units) + e for e in self.zones['E'] ]:
        # For 3p with E still as [-2,-1] BEFORE convert... but they convert ALL zones including E.
        # There may be a bug in original. Let's use sensible zone logic:
        # A/B/C by 0-based index membership; E = last |E| positions.
        idx = self.get_unit_index(unit)
        e_count = len(self.zones["E"])
        if idx >= n - e_count:
            return "E"
        for zone in "ABC":
            if idx in self.zones[zone]:
                return zone
        # Fallback: find nearest zone by index
        for zone in "ABC":
            if self.zones[zone] and idx <= max(self.zones[zone]):
                return zone
        return "E"

    def get_unit_at(self, place: int) -> Unit:
        return self.units[place - 1]

    def get_units_in_zone(self, zone: str) -> list[Unit]:
        assert zone in "ABCE"
        if zone == "E":
            e_count = len(self.zones["E"])
            return self.units[max(0, len(self.units) - e_count) :]
        return [self.units[i] for i in self.zones[zone] if i < len(self.units)]

    def apply_damage(
        self,
        damage: int,
        cards: int = 0,
        damage_for_not_discarding: int = 1,
        unit: Unit | int | None = None,
        zone: str | None = None,
        attack_type: str | None = None,
    ) -> str:
        assert unit is not None or zone is not None
        msg = ""
        if zone is not None and not isinstance(unit, Unit) and unit is None:
            for u in self.get_units_in_zone(zone):
                msg += self.apply_damage(
                    damage,
                    cards=cards,
                    damage_for_not_discarding=damage_for_not_discarding,
                    unit=u,
                    attack_type=attack_type,
                )
            return msg

        if zone is not None and isinstance(unit, int):
            units_in_zone = self.get_units_in_zone(zone)
            if not units_in_zone:
                return msg
            target_rel = unit
            while len(units_in_zone) < abs(target_rel) and target_rel != 0:
                if target_rel < 0:
                    target_rel += 1
                else:
                    target_rel -= 1
            # Map 1-based / negative relative to 0-based index
            if target_rel > 0:
                zi = min(target_rel - 1, len(units_in_zone) - 1)
            else:
                zi = max(target_rel, -len(units_in_zone))
            unit = units_in_zone[zi]

        if isinstance(unit, int):
            unit = self.get_unit_at(unit)
        if not isinstance(unit, Unit):
            raise ValueError(f"Target unit needs to be int or Unit, got {type(unit)}")

        if self.engine is not None and damage > 0:
            self.engine.round_unit_damage.append((unit.index(), damage))

        status = unit.apply_damage(damage, discards=cards, damage_for_not_discarding=damage_for_not_discarding)
        from .actions import unit_log_label

        msg += tf("log.unit_damage", label=unit_log_label(unit), damage=damage)
        if status < 0:
            msg += t("log.unit_removed")
            if self.engine is not None:
                self.engine.recycle_damage_markers(unit)
            unit.discard_attached_actions()
            self.units.pop(unit.index())
        else:
            msg += tf("log.unit_capacity", capacity=status)
        return msg

    def category_after_defence(
        self, unit: Unit, category: int, attack_type: str | None
    ) -> int:
        """
        Each matching defence (this unit or a neighbour) lowers the category
        one step: 10→5→3→1→0. Defenders are paid when they do so.
        """
        from .constants import lower_attack_category

        if category <= 0 or not attack_type:
            return category
        steps = self._defence_steps(unit, attack_type)
        if steps <= 0:
            return category
        return lower_attack_category(category, steps)

    def damage_after_defence(
        self, unit: Unit, damage: int, attack_type: str | None
    ) -> int:
        """Each matching defence lowers printed damage by 1 (floor 0)."""
        if damage <= 0 or not attack_type:
            return damage
        steps = self._defence_steps(unit, attack_type)
        return max(0, int(damage) - steps)

    def _defence_steps(self, unit: Unit, attack_type: str) -> int:
        steps = 0
        for u in [unit, *unit.get_neighbours()]:
            if u is not None and u.defending == attack_type:
                steps += 1
                u.reward_defending()
                u.had_defended = True
        return steps

    def move_unit(self, position: int, move: int) -> int:
        new_position = position - move
        moving = self.units.pop(position)
        self.units.insert(new_position, moving)
        return new_position

    def move_resting_and_damaged_units(self) -> None:
        # Drop trailing destroyed/damaged (empty carry) off the back
        while self.units and self.units[-1].is_damaged():
            gone = self.units[-1]
            if self.engine is not None:
                self.engine.recycle_damage_markers(gone)
            self.units.pop()

        damaged: list[Unit] = []
        remaining: list[Unit] = []
        for u in self.units:
            if u.is_damaged():
                damaged.append(u)
            else:
                remaining.append(u)

        new_order: dict[float, Unit] = {}
        for i, u in enumerate(remaining):
            if u.is_resting():
                new_order[i + len(self.players) + 0.5] = u
            else:
                new_order[i] = u
        self.units = [u for _, u in sorted(new_order.items())] + damaged

    def to_json(self, playerview: Player | None = None) -> list[dict]:
        return [u.to_json(playerview=playerview) for u in self.units]


def _resolved_resistance_attack(effect: dict) -> tuple[str, int]:
    """Counterattack name and hit category.

    A card with no resistance attack uses its ambush attack instead.
    """
    name = str(effect.get("resistance_attack") or "").strip()
    raw = effect.get("resistance_damage")
    text = "" if raw is None else str(raw).strip()
    damage = int(text) if text.isdigit() else 0
    if name or damage > 0:
        return name, damage
    ambush_name = str(effect.get("ambush_attack") or "").strip()
    ambush_raw = effect.get("ambush_damage")
    if ambush_raw is None:
        ambush_raw = effect.get("attack")
    ambush_text = "" if ambush_raw is None else str(ambush_raw).strip()
    ambush_damage = int(ambush_text) if ambush_text.isdigit() else 0
    return ambush_name, ambush_damage


class Resistance:
    def __init__(self, description: dict | None, engine: GameEngine | None = None):
        self.engine = engine
        self.active = False
        self.name: str | None = None
        
        # New model attributes:
        self.ambush_attack = ""
        self.ambush_damage = "0"
        self.ambush_target = ""
        self.resistance_attack = ""
        self.resistance_damage = 0
        self.resistance_target = ""

        # Compatibility attributes:
        self.attack_category = 0
        self.ambush_attack_category = 0
        self.resistance_attack_category = 0
        self.damage_to_convoy = 0  # kept as alias of attack_category for JSON compat
        self.target = ""
        self.loot = 0
        self.durability = 0
        self.cash_for_destroying = 0
        self.damage_from_convoy: dict[str, int] = {}
        self.damage_markers: list[dict] = []
        self.last_destroy_reward: str | None = None
        self.status = "inactive"

        if description is not None:
            self.name = description["name"]
            effect = description["effect"]
            self.ambush_attack = effect.get("ambush_attack") or ""
            self.ambush_damage = str(effect.get("ambush_damage") or effect.get("attack") or "0")
            self.ambush_target = effect.get("ambush_target") or effect.get("target") or ""
            self.resistance_attack, self.resistance_damage = _resolved_resistance_attack(
                effect
            )
            # Counterattack target lives on the mauling card. This column is ignored.
            self.resistance_target = ""

            # Mapping for compatibility:
            if str(self.ambush_damage).isdigit():
                self.attack_category = int(self.ambush_damage)
            else:
                self.attack_category = 0
            self.ambush_attack_category = self.attack_category
            self.resistance_attack_category = self.resistance_damage
            self.damage_to_convoy = self.attack_category
            self.target = self.ambush_target
            self.loot = effect.get("loot") or 0
            self.durability = effect.get("durability") or 0
            self.cash_for_destroying = int(effect.get("cash_for_destroying") or 0)
            self.damage_from_convoy = effect.get("damage") or {}
            self.active = True
            self.status = "active"

    def take_damage(
        self,
        damagetype: str,
        modifier: int | str,
        player: Player | None = None,
        *,
        mauling_id: int | None = None,
        skip_marker: bool = False,
    ) -> tuple[int, str]:
        if isinstance(modifier, int):
            damage = modifier
        elif isinstance(modifier, str):
            if modifier.startswith("="):
                damage = int(modifier[1:])
            elif modifier.startswith("+"):
                base_damage = self.damage_from_convoy.get(damagetype, 1)
                damage = base_damage + int(modifier[1:])
            elif modifier.startswith("-"):
                base_damage = self.damage_from_convoy.get(damagetype, 1)
                damage = base_damage - int(modifier[1:])
            else:
                damage = int(modifier)
        else:
            damage = int(modifier)

        if damage <= 0:
            self.last_destroy_reward = None
            if skip_marker:
                # Damage cards may already be stuck with 0 / T faces.
                if self.engine is not None:
                    self.engine.resistance_struck = True
                return 0, t("log.no_damage")
            return 0, t("log.no_damage")
        if self.engine is not None:
            self.engine.resistance_struck = True
            if not skip_marker:
                self.engine.attach_damage_marker(
                    self,
                    damage,
                    mauling_id=mauling_id,
                    owner=player.number if player is not None else None,
                )
        self.durability -= damage
        if self.engine is not None:
            self.engine.round_resistance_damage += damage
        self.last_destroy_reward = None
        if self.durability <= 0:
            self.status = "destroyed"
            self.active = False
            if self.engine is not None:
                self.engine.recycle_damage_markers(self)
            self.distribute_loot()
            cash = int(self.cash_for_destroying or 0)
            if player is not None and cash > 0:
                from .log_text import raha, reward

                player.get_cash(cash, source="destroy resistance")
                self.last_destroy_reward = reward(
                    "log.for_destroy", cash=raha(cash), name=self.name
                )
            return 2, tf("log.resistance_destroyed", damage=damage)
        return 1, tf(
            "log.resistance_damaged",
            damage=damage,
            durability=self.durability,
        )

    def activate_ambush(self, *, already_known: bool) -> str | None:
        """Ambush as this card becomes the active resistance.

        ``reorder`` happens whenever the card is taken, even if it was
        already face up. Any other ambush is a surprise and happens only
        when the card is turned face up at that moment.
        """
        if already_known and self.ambush_damage != "reorder":
            return None
        return self.attack()

    def eor_strike(self) -> str | None:
        """End-of-round resistance strike (surviving or freshly advanced)."""
        if not self.active or not self.name:
            return None
        # Prefer the dedicated resistance attack; fall back to ambush stats.
        damage_raw = str(self.resistance_damage or self.ambush_damage or "0")
        saved_ambush = self.ambush_damage
        saved_attack = self.attack_category
        try:
            self.ambush_damage = damage_raw
            if str(damage_raw).isdigit():
                self.attack_category = int(damage_raw)
            elif self.resistance_attack_category:
                self.attack_category = int(self.resistance_attack_category)
            return self.attack()
        finally:
            self.ambush_damage = saved_ambush
            self.attack_category = saved_attack

    def attack(self) -> str:
        """
        Ambush the convoy. Can be "reorder" or printed flat damage.
        """
        assert self.engine is not None
        self.engine.clear_hit_draws()

        # 1. "reorder" ambush
        if self.ambush_damage == "reorder":
            in_target_zones: list[Unit] = []
            not_in_target_zones: list[Unit] = []
            for u in self.engine.convoy.units:
                if u.zone() in self.ambush_target:
                    in_target_zones.append(u)
                else:
                    not_in_target_zones.append(u)
            self.engine.convoy.units = not_in_target_zones + list(reversed(in_target_zones))
            from .i18n import format_mauling_target
            from .log_text import one_line

            where = format_mauling_target(self.ambush_target) or self.ambush_target
            how = tf("log.ambush_how", how=self.ambush_attack) if self.ambush_attack else ""
            return one_line(
                tf("log.ambush_reorder", name=self.name, how=how, where=where)
            )

        # 2. Printed flat damage (no hit decks).
        from .log_text import one_line

        raw = str(self.ambush_damage or "0").strip()
        if raw.upper() == "T":
            damage: int | str = "T"
        elif raw.isdigit() or (raw.startswith("-") and raw[1:].isdigit()):
            damage = int(raw)
        else:
            damage = int(self.attack_category or 0)

        if isinstance(damage, int) and damage <= 0:
            return one_line(tf("log.ambush_none", name=self.name))

        from .actions import mauling_target_units, unit_log_label
        try:
            targets = mauling_target_units(self.engine.convoy, self.ambush_target)
        except (ValueError, KeyError):
            # Multi-zone ambush strings such as "AB"/"ABC" are not a single selector.
            targets = []
            for char in self.ambush_target:
                if char in "ABCE":
                    targets.extend(self.engine.convoy.get_units_in_zone(char))

        if not targets:
            shown = "T" if damage == "T" else damage
            return one_line(
                tf(
                    "log.ambush_miss",
                    name=self.name,
                    category=self.attack_category,
                    damage=shown,
                )
            )

        msgs = []
        for unit in targets:
            if unit not in self.engine.convoy.units:
                continue
            if damage == "T":
                unit.tire()
                msgs.append(
                    tf(
                        "log.category_tired",
                        label=unit_log_label(unit),
                        category=self.attack_category,
                    )
                )
                continue
            dmg_msg = self.engine.convoy.apply_damage(int(damage), unit=unit)
            if isinstance(damage, int) and damage > 0 and unit in self.engine.convoy.units:
                self.engine.attach_damage_marker(unit, damage)
            msgs.append(dmg_msg)

        how = tf("log.ambush_how", how=self.ambush_attack) if self.ambush_attack else ""
        return one_line(
            tf("log.ambush_hit", name=self.name, how=how, hits=", ".join(msgs))
        )

    def distribute_loot(self) -> list[str]:
        """Inject pillage-kind loot into the event queue ahead of resistance."""
        if self.engine is None or self.loot <= 0:
            return []
        from .cards import EVENT_KIND_PILLAGE, event_kind

        engine = self.engine
        names: list[str] = []
        views: list[dict] = []
        skipped: list[int] = []
        insert_at = engine.current_resistance_index()
        if insert_at is None:
            insert_at = len(engine.event_queue)

        for _ in range(self.loot):
            drawn = None
            while engine.event_deck.deck or engine.event_deck.discard:
                try:
                    card_id = engine.event_deck.get_card()
                except RuntimeError:
                    break
                if event_kind(card_id) == EVENT_KIND_PILLAGE:
                    drawn = card_id
                    break
                skipped.append(card_id)
            if drawn is None:
                break
            engine.event_queue.cards_and_visibilities.insert(
                insert_at, [drawn, True]
            )
            insert_at += 1
            name = engine.event_deck.get_name(drawn) or str(drawn)
            names.append(name)
            desc = engine.event_deck.describe(drawn)
            view = dict(desc) if isinstance(desc, dict) else {"name": name}
            view["id"] = drawn
            view["visible"] = True
            views.append(view)

        for card_id in reversed(skipped):
            engine.event_deck.return_card(card_id)
        engine.last_loot_cards = views
        return names

    def _ambush_target_label(self) -> str:
        from .i18n import format_mauling_target

        return format_mauling_target(self.ambush_target)

    def to_json(self) -> dict:
        if not self.name:
            return {"active": False}
        return {
            "in_progress": (
                f"{self.name},attacks{self.target}with{self.damage_to_convoy},"
                f"{self.loot}loot,status{self.durability}"
            ),
            "name": self.name,
            "active": self.active,
            "status": self.status,
            "durability": self.durability,
            "attack": self.damage_to_convoy,
            "ambush_attack": self.attack_category,
            "ambush_attack_name": self.ambush_attack,
            "ambush_damage": self.ambush_damage,
            "ambush_target": self.ambush_target,
            "ambush_target_label": self._ambush_target_label(),
            "resistance_attack": self.resistance_attack_category,
            "resistance_attack_name": self.resistance_attack,
            "resistance_damage": self.resistance_damage,
            "target": self.target,
            "loot": self.loot,
            "cash_for_destroying": self.cash_for_destroying,
            "damage": dict(self.damage_from_convoy),
            "damage_markers": [dict(marker) for marker in self.damage_markers],
        }
