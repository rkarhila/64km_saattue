"""Card decks, queues, and CSV loaders."""

from __future__ import annotations

import csv
import os
import random
from dataclasses import dataclass, field
from typing import Any

from .constants import ActionName

_DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "cards")


def _cards_dir() -> str:
    """Package decks, unless a version directory was chosen before import."""
    override = os.environ.get("CONVOY_CARDS", "").strip()
    if override:
        return override
    version = os.environ.get("CONVOY_VERSION", "").strip()
    if version:
        from .versions import version_cards_dir

        return str(version_cards_dir(version))
    return _DATA_DIR


def _cards_path(name: str) -> str:
    return os.path.join(_cards_dir(), name)


# Mauling `target` column grammar (selectors case-insensitive):
#   A|B|C|E              all units in zone
#   A1|B-1               relative unit in zone (1 = frontmost in zone)
#   first:TYPE|last:TYPE first/last of troop type in convoy order
#                        TYPE ∈ P|I|L|panzer|infantry|logistics
#   first:atrocity       frontmost among units with the most atrocities
#   last:atrocity        rearmost among units with the most atrocities
# Type ints match UnitType / UNIT_TYPE_LETTER (0=P, 1=I, 2=L).
_MAULING_TYPE_KEYS = {
    "p": 0,
    "pnz": 0,
    "panzer": 0,
    "i": 1,
    "inf": 1,
    "infantry": 1,
    "l": 2,
    "log": 2,
    "logistics": 2,
}
_MAULING_ATROCITY_KEYS = frozenset({"atrocity", "atrocities", "atr"})


def parse_mauling_target(target: str) -> dict[str, Any]:
    """Parse a mauling CSV `target` string into a structured selector."""
    text = (target or "").strip()
    if not text:
        raise ValueError("mauling target is empty")
    if text == "-":
        return {"kind": "none"}

    lower = text.lower()
    if lower.startswith("first:") or lower.startswith("last:") or lower.startswith("second:") or lower.startswith("second_last:"):
        which, _, key = lower.partition(":")
        key = key.strip()
        if key in _MAULING_ATROCITY_KEYS:
            return {"kind": "atrocity", "which": which}
        if key in _MAULING_TYPE_KEYS:
            return {
                "kind": "type",
                "which": which,
                "unit_type": _MAULING_TYPE_KEYS[key],
            }
        raise ValueError(
            f"unknown mauling selector '{text}'; "
            "use first|last|second|second_last:(P|I|L|panzer|infantry|logistics|atrocity)"
        )

    if text in "ABCE":
        return {"kind": "zone", "zone": text}

    if text[0] in "ABCE":
        rel_text = text[1:]
        if rel_text and (
            rel_text.isdigit()
            or (rel_text[0] in "+-" and rel_text[1:].isdigit())
        ):
            return {"kind": "zone_rel", "zone": text[0], "rel": int(rel_text)}

    raise ValueError(
        f"invalid mauling target '{text}'; "
        "expected zone (A/B/C/E), relative (A1/B-1), "
        "or first|last|second|second_last:(type|atrocity)"
    )


# ---------------------------------------------------------------------------
# Generic deck / queue
# ---------------------------------------------------------------------------


class CardDeck:
    """Draw/discard pile with optional name/effect lookup by card id."""

    def __init__(
        self,
        card_ids: list[int] | None = None,
        *,
        shuffled: bool = True,
        names_and_effects: dict[int, Any] | None = None,
        rng: random.Random | None = None,
    ):
        self.rng = rng or random.Random()
        self.names_and_effects = names_and_effects or {}
        if card_ids is None:
            card_ids = list(self.names_and_effects.keys())
        self.deck = list(card_ids)
        self.discard: list[int] = []
        # Cards taken out of the game (cash-in retire). Never reshuffled.
        self.removed: list[int] = []
        if shuffled:
            self.rng.shuffle(self.deck)

    def get_card(self, shuffle_if_necessary: bool = True) -> int:
        if not self.deck:
            if not shuffle_if_necessary or not self.discard:
                raise RuntimeError("Deck empty and cannot reshuffle")
            self.reshuffle()
        return self.deck.pop(0)

    def return_card(self, card: int) -> None:
        self.deck.insert(0, card)

    def discard_card(self, card: int) -> None:
        self.discard.append(card)

    def remove_from_play(self, card: int) -> None:
        """Take a card out of the game. It is not added to the discard."""
        self.removed.append(card)

    def reshuffle(self) -> None:
        self.deck = self.discard
        self.rng.shuffle(self.deck)
        self.discard = []

    def get_sizes(self) -> tuple[int, int]:
        return len(self.deck), len(self.discard)

    def to_json(self) -> dict:
        return {"deck": len(self.deck), "discard": len(self.discard)}

    def label(self, card: int) -> str:
        """Short name for logs and balance statistics."""
        named = self.get_name(card)
        if named:
            return named
        try:
            desc = self.describe(card)
        except KeyError:
            return str(card)
        if isinstance(desc, list):
            names = [
                str(face.get("name"))
                for face in desc
                if isinstance(face, dict) and face.get("name")
            ]
            if names:
                return " / ".join(names)
        if isinstance(desc, dict) and desc.get("name"):
            return str(desc["name"])
        return str(card)

    def get_name(self, card: int) -> str | None:
        data = self.names_and_effects.get(card)
        if data is None:
            return None
        if hasattr(data, "name"):
            return data.name
        if isinstance(data, dict):
            return data.get("name")
        return None

    def describe(self, card: int) -> Any:
        data = self.names_and_effects[card]
        if hasattr(data, "describe"):
            return data.describe()
        return data


class CardQueue:
    def __init__(self, deck: CardDeck | None = None):
        self.cards_and_visibilities: list[list] = []
        self.deck = deck

    def __len__(self) -> int:
        return len(self.cards_and_visibilities)

    def remove_card(self, index: int = 0) -> tuple[int, bool]:
        card, visibility = self.cards_and_visibilities.pop(index)
        return card, visibility

    def put_card(self, card: int, visible: bool = False) -> None:
        self.cards_and_visibilities.append([card, visible])

    def return_card(self, card: int, visible: bool = False) -> None:
        self.cards_and_visibilities.insert(0, [card, visible])

    def contains_hidden_cards(self) -> bool:
        return any(not vis for _, vis in self.cards_and_visibilities)

    def reveal_card(self, index: int = 0) -> None:
        self.cards_and_visibilities[index][1] = True

    def reveal_next_hidden(self) -> None:
        for entry in self.cards_and_visibilities:
            if not entry[1]:
                entry[1] = True
                break

    def to_arr(self) -> list:
        if self.deck is not None and self.deck.names_and_effects:
            return [
                self.deck.get_name(c) if vis else "?"
                for c, vis in self.cards_and_visibilities
            ]
        return [c if vis else "?" for c, vis in self.cards_and_visibilities]

    def to_json(self) -> list[dict[str, Any]]:
        """Queue cards for UI. Index 0 is the front (next to resolve)."""
        out: list[dict[str, Any]] = []
        for card_id, visible in self.cards_and_visibilities:
            if not visible:
                out.append({"visible": False})
                continue
            entry: dict[str, Any] = {
                "visible": True,
                "id": card_id,
                "name": None,
                "detail": None,
            }
            if self.deck is not None:
                entry["name"] = self.deck.get_name(card_id) or str(card_id)
                try:
                    desc = self.deck.describe(card_id)
                except KeyError:
                    desc = None
                entry["detail"] = queue_card_detail(desc)
                if isinstance(desc, dict):
                    if desc.get("kind"):
                        entry["kind"] = desc["kind"]
                    if "effect" in desc:
                        entry["effect"] = desc["effect"]
                    if desc.get("formations"):
                        entry["formations"] = desc["formations"]
                    if "reward" in desc:
                        entry["reward"] = desc["reward"]
                    # Officer (and similar) structured describe() fields for fancy UI.
                    for key in (
                        "officer_id",
                        "passive_effect",
                        "discard_effect",
                        "passive_description",
                        "discard_description",
                        "troop_type",
                        "zone",
                        "action_type",
                        "action_modifier",
                        "cost",
                        "tire",
                        "intoxicate",
                        "display",
                    ):
                        if key in desc and desc[key] is not None and desc[key] != "":
                            entry[key] = desc[key]
            else:
                entry["name"] = str(card_id)
            out.append(entry)
        return out

    def describe(self, index: int) -> Any:
        assert self.deck is not None
        return self.deck.describe(self.cards_and_visibilities[index][0])


def queue_card_detail(desc: Any) -> str | None:
    """Short secondary line for a revealed queue card."""
    if desc is None:
        return None
    if isinstance(desc, list):
        # Action cards are not normally queued; join face names if they are.
        names = [
            d.get("name") for d in desc if isinstance(d, dict) and d.get("name")
        ]
        return " · ".join(names) if names else None
    if not isinstance(desc, dict):
        return str(desc)
    for key in ("passive_description", "discard_description"):
        text = (desc.get(key) or "").strip()
        if text:
            return text
    for key in ("effect", "reward"):
        payload = desc.get(key)
        if isinstance(payload, dict) and payload:
            return ", ".join(f"{k}:{v}" for k, v in payload.items())
        if payload:
            return str(payload)
    return None


# ---------------------------------------------------------------------------
# Card types
# ---------------------------------------------------------------------------


@dataclass
class CardAction:
    cost: str
    action_name: str
    action_modifier: int
    zone: str
    troop_type: str
    tire: int
    intoxicate: int
    name: str
    limits: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.limits:
            if self.troop_type == "A":
                self.limits = {"I": self.zone, "P": self.zone, "L": self.zone}
            else:
                self.limits = {self.troop_type: self.zone}

    def describe(self) -> dict:
        return {
            "name": self.name,
            "cost": self.cost,
            "action_name": self.action_name,
            "action_modifier": self.action_modifier,
            "zone": self.zone,
            "troop_type": self.troop_type,
            "tire": self.tire,
            "intoxicate": self.intoxicate,
            "limits": self.limits,
        }


@dataclass
class ActionCard:
    id: int
    actions: list[CardAction]

    def describe(self) -> list[dict]:
        return [a.describe() for a in self.actions]


@dataclass
class OfficerCard:
    officer_id: int
    name: str
    passive_effect: str | None
    discard_effect: str | None
    passive_description: str = ""
    discard_description: str = ""
    troop_type: str | None = None
    zone: str | None = None
    action_type: str | None = None
    action_modifier: int | None = None
    cost: str | None = None
    tire: int | None = None
    intoxicate: int | None = None

    def describe(self) -> dict:
        return {
            "officer_id": self.officer_id,
            "name": self.name,
            "passive_effect": self.passive_effect,
            "discard_effect": self.discard_effect,
            "passive_description": self.passive_description,
            "discard_description": self.discard_description,
            "troop_type": self.troop_type,
            "zone": self.zone,
            "action_type": self.action_type,
            "action_modifier": self.action_modifier,
            "cost": self.cost,
            "tire": self.tire,
            "intoxicate": self.intoxicate,
            "display": self.display_face(),
        }

    def display_face(self) -> dict:
        from .card_display import (
            SYMBOL_PASSIVE,
            format_face,
            troop_label,
        )

        if self.discard_effect and self.action_type:
            face = format_face(self.get_discard_action_description())
            face["mode"] = "discard"
            face["detail"] = self.discard_description
            return face
        troop = self.troop_type or "A"
        return {
            "mode": "passive",
            "troop_label": troop_label(troop),
            "troop_key": {"P": "panzer", "I": "infantry", "L": "logistics", "A": "any"}.get(
                troop.upper()[:1], "any"
            ),
            "zone": self.zone or "",
            "title": self.name,
            "cost": "",
            "effects": SYMBOL_PASSIVE,
            "passive_mark": SYMBOL_PASSIVE,
            "detail": self.passive_description or self.passive_effect or "",
        }

    def get_discard_action_description(self) -> dict | None:
        if not self.discard_effect or not self.action_type:
            return None
        return {
            "name": self.name,
            "officer_name": self.name,
            "action_name": ActionName.normalize(self.action_type),
            "action_modifier": self.action_modifier if self.action_modifier is not None else 0,
            "zone": self.zone or "",
            "troop_type": self.troop_type or "A",
            "cost": self.cost or "0",
            "tire": self.tire if self.tire is not None else 0,
            "intoxicate": self.intoxicate if self.intoxicate is not None else 0,
            "is_officer_discard": True,
            "officer": self,
            "limits": (
                {"I": self.zone or "ABCE", "P": self.zone or "ABCE", "L": self.zone or "ABCE"}
                if (self.troop_type or "A") == "A"
                else {(self.troop_type or "P"): self.zone or "ABCE"}
            ),
        }


@dataclass
class PillageCard:
    id: int
    name: str
    reward: dict

    def describe(self) -> dict:
        return {"name": self.name, "reward": self.reward}


@dataclass
class MaulingCard:
    """
    Mauling effect fields (CSV):

      hit_category      — legacy enemy-hit category (1/3/5/10); also fallback damage
      big_damage        — printed damage when a player draws this card to attack
      discard           — force this many action-card discards from the target
      fail_hit_category — if discard > 0 and the player cannot pay, apply this damage
      attack_type       — A air / G ground / S sabotage (see AttackType)
      atrocity_threshold— reserved for atrocity rules
      target            — see grammar below

    Target grammar (CSV `target` column):
      A|B|C|E                 all units in that zone
      A1|B-1|E2               relative unit in zone (1 = frontmost in zone)
      first:P|last:I|…        first/last unit of type in convoy order
      first:atrocity|last:atrocity

    Modes:
      Pure hit:     hit_category=N, discard=0
      Discard-or:   hit_category=0, discard=N, fail_hit_category=M
      Both:         hit always applies; discard is separate with fail fallback
    """

    id: int
    name: str
    effect: dict
    formations: dict = field(default_factory=dict)

    def describe(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "effect": self.effect,
            "formations": self.formations,
        }

    def attack_damage(self) -> int | str:
        """Damage dealt when this card is drawn for a player attack.

        Returns a non-negative int, or ``\"T\"`` (tiredness / no HP damage).
        """
        effect = self.effect or {}
        if "big_damage" in effect:
            raw = effect.get("big_damage")
            if isinstance(raw, str) and raw.strip().upper() == "T":
                return "T"
            return int(raw or 0)
        return int(effect.get("hit_category") or 0)

    def attack_damage_rank(self) -> int:
        """Sort key for panzer (high) / logistics (low) attack draws."""
        dmg = self.attack_damage()
        return -1 if dmg == "T" else int(dmg)


@dataclass
class ResistanceCard:
    id: int
    name: str
    effect: dict
    min_players: int = 2
    starting: bool = False

    def describe(self) -> dict:
        return {
            "name": self.name,
            "effect": self.effect,
            "min_players": self.min_players,
            "starting": self.starting,
        }


def parse_hit_face(raw: str) -> int | str:
    """Hit-card face: non-negative damage, or ``T`` (tiredness on a unit hit)."""
    text = (raw or "").strip()
    if text.upper() == "T":
        return "T"
    value = int(text)
    if value < 0:
        raise ValueError(f"hit damage must be >= 0 or T, got {raw!r}")
    return value


def parse_mauling_draw_mode(raw: str | int | None) -> str:
    """
    How a mauling card draws from the damage deck when it hits.

    Together (sum faces): ``1``, ``2``, ``3``.
    Pick one: ``2L`` lesser of two, ``2H`` better of two, ``3H`` better of three.
    Also ``T`` tire, ``0`` none.
    """
    if raw is None:
        return "0"
    text = str(raw).strip().upper().replace(" ", "")
    if not text:
        return "0"
    aliases = {
        "T": "T",
        "0": "0",
        "1": "1",
        "1C": "1",
        "2": "2",
        "2S": "2",
        "2SUM": "2",
        "2H": "2H",
        "H2": "2H",
        "2MAX": "2H",
        "2+": "2H",
        "2L": "2L",
        "L2": "2L",
        "2MIN": "2L",
        "2-": "2L",
        "3": "3",
        "3S": "3",
        "3SUM": "3",
        "3H": "3H",
        "H3": "3H",
        "3MAX": "3H",
        "3+": "3H",
    }
    if text in aliases:
        return aliases[text]
    raise ValueError(
        f"mauling damage draw must be 1, 2, 3, 2L, 2H, 3H, T, or 0; got {raw!r}"
    )


def mauling_draw_count(mode: str) -> int:
    """How many damage cards this mauling mode draws."""
    return {"1": 1, "2": 2, "2L": 2, "2H": 2, "3": 3, "3H": 3}.get(mode, 0)


def mauling_draw_is_sum(mode: str) -> bool:
    """True when all drawn faces are added together."""
    return mode in ("1", "2", "3")


@dataclass
class HitCard:
    """
    Damage / money card.

    Unified deck (``damage``, ``min_num_players``): one shared pile. Face is
    printed damage (``0+`` or ``T``); ``cash`` is the money-token value when
    a player keeps the card after an attack.

    Legacy decks (``damage_1``…): one pile per attack category; ``cash`` equals
    the category (1 / 3 / 5 / 10).
    """

    id: int
    damage: int | str
    cash: int
    category: int = 0
    min_players: int = 2

    def describe(self) -> dict:
        return {
            "id": self.id,
            "category": self.category,
            "damage": self.damage,
            "cash": self.cash,
            "min_players": self.min_players,
        }

    def damage_value(self) -> int:
        """HP damage; ``T`` counts as 0 against resistance."""
        return 0 if self.damage == "T" else int(self.damage or 0)


# ---------------------------------------------------------------------------
# Loaders
# ---------------------------------------------------------------------------


# Grid action.csv rows: one action and one modifier per troop, card ids in columns.
_GRID_ACTION_ROWS = (
    ("p_action", "p_action_mod", "P"),
    ("i_action", "i_action_mod", "I"),
    ("l_action", "l_action_mod", "L"),
    ("a_action", "a_action_mod", "A"),
)


def _load_action_rows(rows: list[dict[str, str]]) -> dict[int, ActionCard]:
    """Classic action.csv: one face per row, with zone and cost on that row."""
    deck: dict[int, dict[int, CardAction]] = {}
    for row in rows:
        zone = (row.get("zone") or "").strip()
        if not zone:
            continue
        action_type = (row.get("action_type") or "").strip()
        if not action_type:
            continue
        card_id = int(row["card_id"])
        action_index = int(row["action_index"])
        action = CardAction(
            cost=(row.get("cost") or "0").strip() or "0",
            action_name=ActionName.normalize(action_type) or action_type,
            action_modifier=int((row.get("action_modifier") or "0").strip() or 0),
            zone=zone,
            troop_type=(row.get("troop_type") or "").strip(),
            tire=int((row.get("tire") or "0").strip() or 0),
            intoxicate=int((row.get("intoxicate") or "0").strip() or 0),
            name=((row.get("name") or "").strip() or action_type),
        )
        deck.setdefault(card_id, {})[action_index] = action
    return {
        cid: ActionCard(id=cid, actions=[bucket[i] for i in sorted(bucket)])
        for cid, bucket in sorted(deck.items())
    }


def _action_csv_is_grid(fieldnames: list[str], rows: list[dict[str, str]]) -> bool:
    label_col = fieldnames[0] if fieldnames else ""
    labels = {(row.get(label_col) or "").strip() for row in rows}
    return "p_action" in labels


def _load_action_defs() -> dict[str, dict[str, Any]]:
    """Zone, cost, tiredness, and printed name for a grid action key."""
    path = _cards_path("action_defs.csv")
    if not os.path.isfile(path):
        raise FileNotFoundError(
            "grid action.csv needs action_defs.csv in the same card directory"
        )
    defs: dict[str, dict[str, Any]] = {}
    with open(path, encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            key = (row.get("key") or "").strip()
            if not key:
                continue
            action_type = (row.get("action_type") or "").strip()
            zone = (row.get("zone") or "").strip()
            if not action_type or not zone:
                raise ValueError(
                    f"action_defs.csv key {key!r} needs action_type and zone"
                )
            sign_text = (row.get("modifier_sign") or "1").strip() or "1"
            defs[key] = {
                "action_type": action_type,
                "zone": zone,
                "cost": (row.get("cost") or "0").strip() or "0",
                "tire": int((row.get("tire") or "0").strip() or 0),
                "intoxicate": int((row.get("intoxicate") or "0").strip() or 0),
                "name": (row.get("name") or "").strip() or action_type,
                "modifier_sign": int(sign_text),
            }
    return defs


def _load_action_grid(
    rows: list[dict[str, str]], fieldnames: list[str]
) -> dict[int, ActionCard]:
    """Card ids are columns. Each troop row names an action key and its modifier."""
    label_col = fieldnames[0]
    card_ids = [int(name.strip()) for name in fieldnames[1:] if name.strip()]
    by_label = {
        (row.get(label_col) or "").strip(): row
        for row in rows
        if (row.get(label_col) or "").strip()
    }
    defs = _load_action_defs()
    deck: dict[int, ActionCard] = {}
    for cid in card_ids:
        column = str(cid)
        faces: list[CardAction] = []
        for action_row, mod_row, troop in _GRID_ACTION_ROWS:
            action_key = (by_label.get(action_row, {}).get(column) or "").strip()
            mod_text = (by_label.get(mod_row, {}).get(column) or "").strip()
            if not action_key:
                if mod_text:
                    raise ValueError(
                        f"action.csv card {cid} {troop} has modifier {mod_text} and no action"
                    )
                continue
            spec = defs.get(action_key)
            if spec is None:
                known = ", ".join(sorted(defs))
                raise ValueError(
                    f"action.csv card {cid} {troop} action {action_key!r} "
                    f"is not in action_defs.csv (known: {known})"
                )
            if not mod_text:
                raise ValueError(
                    f"action.csv card {cid} {troop} action {action_key!r} has no modifier"
                )
            action_type = spec["action_type"]
            faces.append(
                CardAction(
                    cost=str(spec["cost"]),
                    action_name=ActionName.normalize(action_type) or action_type,
                    action_modifier=int(mod_text) * int(spec["modifier_sign"]),
                    zone=str(spec["zone"]),
                    troop_type=troop,
                    tire=int(spec["tire"]),
                    intoxicate=int(spec["intoxicate"]),
                    name=str(spec["name"]),
                )
            )
        if faces:
            deck[cid] = ActionCard(id=cid, actions=faces)
    return deck


def load_action_deck() -> dict[int, ActionCard]:
    path = _cards_path("action.csv")
    with open(path, encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = [name.strip() for name in (reader.fieldnames or [])]
        rows = [
            {key.strip(): value for key, value in row.items() if key is not None}
            for row in reader
        ]
    if _action_csv_is_grid(fieldnames, rows):
        return _load_action_grid(rows, fieldnames)
    return _load_action_rows(rows)


def load_officer_deck() -> dict[int, OfficerCard]:
    deck: dict[int, OfficerCard] = {}
    with open(_cards_path("officer.csv"), encoding="utf-8") as f:
        for row in csv.DictReader(f):
            oid = int(row["officer_id"].strip())
            deck[oid] = OfficerCard(
                officer_id=oid,
                name=row["name"].strip(),
                passive_effect=row["passive_effect"].strip() or None,
                discard_effect=row["discard_effect"].strip() or None,
                passive_description=row["passive_description"].strip(),
                discard_description=row["discard_description"].strip(),
                troop_type=row.get("troop_type", "").strip() or None,
                zone=row.get("zone", "").strip() or None,
                action_type=row.get("action_type", "").strip() or None,
                action_modifier=(
                    int(row["action_modifier"].strip())
                    if row.get("action_modifier", "").strip()
                    else None
                ),
                cost=row.get("cost", "").strip() or None,
                tire=int(row["tire"].strip()) if row.get("tire", "").strip() else None,
                intoxicate=(
                    int(row["intoxicate"].strip())
                    if row.get("intoxicate", "").strip()
                    else None
                ),
            )
    return deck


def load_pillage_deck() -> dict[int, PillageCard]:
    deck: dict[int, PillageCard] = {}
    with open(_cards_path("pillage.csv"), encoding="utf-8") as f:
        for row in csv.DictReader(f):
            loot_str = row["loot"].strip()
            loot = [int(x.strip()) for x in loot_str.split(",") if x.strip()] if loot_str else []
            cid = int(row["card_id"].strip())
            deck[cid] = PillageCard(
                id=cid,
                name=row["name"].strip(),
                reward={
                    "cash": int(row["cash"].strip() or 0),
                    "loot": loot,
                    "atrocities": int(row["atrocities"].strip() or 0),
                    "atrocities_if_under_influence": _int_or_zero(
                        row.get("atrocities_if_under_influence")
                    ),
                    "cards": _int_or_zero(row.get("cards")),
                    "intoxicate": _int_or_zero(row.get("intoxicate")),
                },
            )
    return deck


def _int_or_zero(value: str | None) -> int:
    text = (value or "").strip()
    return int(text) if text else 0


def _formation_column(card_id: int, num_players: int, raw: str | None) -> str:
    """1-based seat string: three blocks, each a permutation of 1..n."""
    text = (raw or "").strip()
    expected = 3 * num_players
    digits = "".join(str(n) for n in range(1, num_players + 1))
    if len(text) != expected or any(ch not in digits for ch in text):
        raise ValueError(
            f"mauling {card_id}: pos_{num_players} must be {expected} digits in {digits}, got {text!r}"
        )
    for third in range(3):
        block = text[third * num_players : (third + 1) * num_players]
        if sorted(block) != sorted(digits):
            raise ValueError(
                f"mauling {card_id}: pos_{num_players} third {third + 1} must contain each of {digits} once, got {block!r}"
            )
    return text


def load_mauling_deck() -> dict[int, MaulingCard]:
    deck: dict[int, MaulingCard] = {}
    with open(_cards_path("mauling.csv"), encoding="utf-8") as f:
        for row in csv.DictReader(f):
            raw_id = (row.get("card_id") or "").strip()
            if not raw_id:
                continue
            cid = int(raw_id)
            # Attack type: A=air (↔ human shields), G=ground (↔ defend),
            # S=sabotage (↔ patrol). First char of CSV value; see AttackType.
            from .constants import AttackType

            raw_hit = (row.get("hit_category") or "").strip()
            # R: category comes from the active resistance card, not a damage deck.
            hit_from_resistance = raw_hit.upper() == "R"
            hit_category = 1 if hit_from_resistance else _int_or_zero(raw_hit)
            attack_type = (row.get("attack_type") or row.get("type") or "G").strip() or "G"
            if len(attack_type) > 1:
                attack_type = attack_type[0].upper()
            else:
                attack_type = attack_type.upper()
            if hit_from_resistance:
                attack_type = AttackType.RESISTANCE
            if attack_type not in AttackType.ALL:
                raise ValueError(
                    f"mauling {cid}: attack_type must be A/G/S/R, got {attack_type!r}"
                )
            discard = _int_or_zero(row.get("discard"))
            fail_hit = _int_or_zero(row.get("fail_hit_category"))
            if hit_category not in (0, 1, 3, 5, 10):
                raise ValueError(f"mauling {cid}: hit_category must be 0, 1, 3, 5, or 10")
            if fail_hit not in (0, 1, 3, 5, 10):
                raise ValueError(
                    f"mauling {cid}: fail_hit_category must be 0, 1, 3, 5, or 10"
                )
            if discard > 0 and fail_hit <= 0:
                raise ValueError(
                    f"mauling {cid}: discard>0 requires fail_hit_category 1, 3, 5, or 10"
                )
            if hit_category <= 0 and discard <= 0:
                raise ValueError(
                    f"mauling {cid}: need hit_category and/or discard"
                )
            target = row["target"].strip()
            try:
                parse_mauling_target(target)
            except ValueError as exc:
                raise ValueError(f"mauling {cid}: {exc}") from exc
            from .i18n import format_mauling_target

            # Printed damage column: ``damage`` or ``big_damage``.
            # With the unified damage deck this is a draw mode
            # (1/2/3 together, 2L/2H/3H pick, T). Bare ints mean together.
            printed_raw = ""
            for key in ("damage", "big_damage"):
                if key in row and (row.get(key) or "").strip() != "":
                    printed_raw = (row.get(key) or "").strip()
                    break
            if printed_raw:
                damage_draw = parse_mauling_draw_mode(printed_raw)
            elif hit_category > 0:
                # Legacy fallback: category 1→1, 3→2 together, 5/10→3 together.
                damage_draw = (
                    "1" if hit_category <= 1 else "2" if hit_category <= 3 else "3"
                )
            else:
                damage_draw = "0"
            # Flat big_damage kept for legacy paths / features (T, or draw count).
            if damage_draw == "T":
                big_damage: int | str = "T"
            elif damage_draw == "0":
                big_damage = 0
            else:
                big_damage = mauling_draw_count(damage_draw)

            deck[cid] = MaulingCard(
                id=cid,
                name=row["name"].strip(),
                effect={
                    "target": target,
                    "target_label": format_mauling_target(target),
                    "hit_category": hit_category,
                    "big_damage": big_damage,
                    "damage_draw": damage_draw,
                    "attack_reward": 1,
                    "discard": discard,
                    "fail_hit_category": fail_hit,
                    "attack_type": attack_type,
                    "atrocity_threshold": _int_or_zero(row.get("atrocity_threshold")),
                },
                formations={
                    "2": _formation_column(cid, 2, row.get("pos_2")),
                    "3": _formation_column(cid, 3, row.get("pos_3")),
                    "4": _formation_column(cid, 4, row.get("pos_4")),
                    "5": _formation_column(cid, 5, row.get("pos_5")),
                },
            )
    return deck


def load_resistance_deck() -> dict[int, ResistanceCard]:
    deck: dict[int, ResistanceCard] = {}
    with open(_cards_path("resistance.csv"), encoding="utf-8") as f:
        for row in csv.DictReader(f):
            cid = int(row["card_id"].strip())
            ambush_damage = row.get("ambush_damage", "").strip()
            resistance_damage = row.get("resistance_damage", "").strip()
            for field, value in (
                ("ambush_damage", ambush_damage),
                ("resistance_damage", resistance_damage),
            ):
                if value.isdigit() and int(value) not in (0, 1, 3, 5, 10):
                    raise ValueError(
                        f"resistance {cid}: {field} must be 0, 1, 3, 5, or 10"
                    )
            min_players = int((row.get("min_players") or "2").strip() or 2)
            starting_raw = (row.get("starting") or "0").strip().lower()
            starting = starting_raw in ("1", "true", "yes", "y")
            from .i18n import format_mauling_target

            ambush_target = row.get("ambush_target", "").strip()
            res_attack = row.get("resistance_attack", "").strip()
            # No resistance attack of its own: the ambush attack is the counterattack.
            if not res_attack and not (
                resistance_damage.isdigit() and int(resistance_damage) > 0
            ):
                res_attack = row.get("ambush_attack", "").strip()
                if ambush_damage.isdigit() and int(ambush_damage) > 0:
                    resistance_damage = ambush_damage
            deck[cid] = ResistanceCard(
                id=cid,
                name=row["name"].strip(),
                effect={
                    "ambush_attack": row.get("ambush_attack", "").strip(),
                    "ambush_damage": ambush_damage,
                    "ambush_target": ambush_target,
                    "ambush_target_label": format_mauling_target(ambush_target),
                    "resistance_attack": res_attack,
                    "resistance_damage": resistance_damage,
                    # resistance_target is ignored: a counterattack's target is
                    # the mauling card that triggers it. Only ambush_target applies.
                    "attack": 0,
                    "target": ambush_target,
                    "loot": int(row["loot"].strip()) if row.get("loot") else 0,
                    "durability": int(row["durability"].strip()) if row.get("durability") else 0,
                    "cash_for_destroying": (
                        int(row["cash_for_destroying"].strip())
                        if (row.get("cash_for_destroying") or "").strip()
                        else 0
                    ),
                    "damage": {},
                },
                min_players=min_players,
                starting=starting,
            )
    starters = [c for c in deck.values() if c.starting]
    if len(starters) != 1:
        raise ValueError(
            f"resistance.csv must mark exactly one starting card, found {len(starters)}"
        )
    return deck


def select_resistance_deck(
    num_players: int,
    rng: random.Random,
    *,
    catalog: dict[int, ResistanceCard] | None = None,
    pool_size: int | None = None,
    shuffle: bool = True,
) -> tuple[int, list[int]]:
    """
    Build the in-game resistance deck for `num_players`.

    Returns (starting_card_id, shuffled_pool_ids).
    The starting card is always the same and is not part of the random pool.
    Eligible non-starting cards (min_players <= num_players) are sampled to
    `pool_size`; the rest are left out of the game.
    """
    from .constants import RESISTANCE_POOL_SIZE

    catalog = catalog if catalog is not None else RESISTANCE_CATALOG
    if pool_size is None:
        if num_players not in RESISTANCE_POOL_SIZE:
            raise ValueError(f"Unsupported player count for resistance deck: {num_players}")
        pool_size = RESISTANCE_POOL_SIZE[num_players]

    starters = [c for c in catalog.values() if c.starting]
    if len(starters) != 1:
        raise ValueError(f"Need exactly one starting resistance card, found {len(starters)}")
    starter = starters[0]
    if starter.min_players > num_players:
        raise ValueError(
            f"Starting resistance card requires {starter.min_players} players "
            f"(game has {num_players})"
        )

    eligible = [
        c.id
        for c in catalog.values()
        if (not c.starting) and c.min_players <= num_players
    ]
    take = min(pool_size, len(eligible))
    chosen = rng.sample(eligible, take) if take else []
    if shuffle:
        rng.shuffle(chosen)
    return starter.id, chosen


def load_hit_decks() -> dict[int, dict[int, HitCard]]:
    """Legacy category decks, or empty when hit.csv is the unified damage deck."""
    data = load_hit_data()
    if data["mode"] == "legacy":
        return data["decks"]
    return {}


def load_damage_catalog() -> dict[int, HitCard]:
    """Unified damage/money cards (filtered per game by min_players)."""
    data = load_hit_data()
    if data["mode"] == "unified":
        return data["catalog"]
    return {}


def load_hit_data() -> dict:
    """
    Load hit.csv as either:

    - unified: ``card_id,damage,min_num_players[,cash]``
    - legacy: ``card_id,damage_1,damage_3,damage_5,damage_10``
    """
    from .constants import ATTACK_CATEGORIES

    path = _cards_path("hit.csv")
    with open(path, encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fields = set(reader.fieldnames or [])
        rows = list(reader)

    if "damage" in fields:
        catalog: dict[int, HitCard] = {}
        for row in rows:
            raw_id = (row.get("card_id") or "").strip()
            if not raw_id:
                continue
            cid = int(raw_id)
            damage = parse_hit_face(row.get("damage") or "0")
            min_players = _int_or_zero(row.get("min_num_players") or row.get("min_players") or "2")
            if min_players <= 0:
                min_players = 2
            cash_raw = (row.get("cash") or "").strip()
            cash = int(cash_raw) if cash_raw else 1
            catalog[cid] = HitCard(
                id=cid,
                damage=damage,
                cash=cash,
                category=0,
                min_players=min_players,
            )
        if not catalog:
            raise ValueError("hit.csv unified deck is empty")
        return {"mode": "unified", "catalog": catalog, "decks": {}}

    columns = {1: "damage_1", 3: "damage_3", 5: "damage_5", 10: "damage_10"}
    allowed = {
        1: {0, 1, "T"},
        3: {0, 1, 2, "T"},
        5: {0, 1, 2, 3, "T"},
        10: {1, 2, 3, 4, "T"},
    }
    decks: dict[int, dict[int, HitCard]] = {cat: {} for cat in ATTACK_CATEGORIES}
    for row in rows:
        cid = int(row["card_id"].strip())
        for cat, column in columns.items():
            value = parse_hit_face(row[column])
            if value not in allowed[cat]:
                raise ValueError(
                    f"hit.csv card {cid} category {cat} has invalid damage {value}"
                )
            decks[cat][cid] = HitCard(
                id=cid, category=cat, damage=value, cash=cat, min_players=2
            )
    sizes = {cat: len(deck) for cat, deck in decks.items()}
    if any(n <= 0 for n in sizes.values()):
        raise ValueError(f"hit.csv must contain cards in every category, found {sizes}")
    if len(set(sizes.values())) != 1:
        raise ValueError(f"hit.csv categories must have equal size, found {sizes}")
    return {"mode": "legacy", "catalog": {}, "decks": decks}


# Cached catalogs (immutable definitions)
ACTION_CATALOG = load_action_deck()
OFFICER_CATALOG = load_officer_deck()
PILLAGE_CATALOG = load_pillage_deck()
MAULING_CATALOG = load_mauling_deck()
RESISTANCE_CATALOG = load_resistance_deck()
_HIT_DATA = load_hit_data()
HIT_DECKS = _HIT_DATA["decks"] if _HIT_DATA["mode"] == "legacy" else {}
DAMAGE_CATALOG = _HIT_DATA["catalog"] if _HIT_DATA["mode"] == "unified" else {}
HIT_DECK_MODE = _HIT_DATA["mode"]

# ---------------------------------------------------------------------------
# Combined event deck (resistance + mauling + pillage)
# Source CSV ids overlap, so event ids are namespaced.
# ---------------------------------------------------------------------------

EVENT_KIND_RESISTANCE = "resistance"
EVENT_KIND_MAULING = "mauling"
EVENT_KIND_PILLAGE = "pillage"

EVENT_ID_BASE = {
    EVENT_KIND_RESISTANCE: 10_000,
    EVENT_KIND_MAULING: 20_000,
    EVENT_KIND_PILLAGE: 30_000,
}


def event_id_for(kind: str, source_id: int) -> int:
    if kind not in EVENT_ID_BASE:
        raise ValueError(f"Unknown event kind {kind}")
    return EVENT_ID_BASE[kind] + int(source_id)


def parse_event_id(event_id: int) -> tuple[str, int]:
    eid = int(event_id)
    for kind, base in EVENT_ID_BASE.items():
        if base <= eid < base + 10_000:
            return kind, eid - base
    raise ValueError(f"Not an event card id: {event_id}")


@dataclass
class EventCard:
    """Unified table card with a kind tag and the original catalog payload."""

    event_id: int
    kind: str
    source_id: int
    payload: Any

    @property
    def name(self) -> str:
        return getattr(self.payload, "name", None) or str(self.source_id)

    @property
    def formations(self) -> dict:
        return getattr(self.payload, "formations", {}) or {}

    @property
    def starting(self) -> bool:
        return bool(getattr(self.payload, "starting", False))

    @property
    def min_players(self) -> int:
        return int(getattr(self.payload, "min_players", 2) or 2)

    def describe(self) -> dict:
        raw = self.payload.describe() if hasattr(self.payload, "describe") else {}
        data = dict(raw) if isinstance(raw, dict) else {"value": raw}
        data["kind"] = self.kind
        data["source_id"] = self.source_id
        data["id"] = self.event_id
        if "name" not in data:
            data["name"] = self.name
        return data

    def attack_damage(self) -> int | str:
        if hasattr(self.payload, "attack_damage"):
            return self.payload.attack_damage()
        return 0

    def attack_damage_rank(self) -> int:
        if hasattr(self.payload, "attack_damage_rank"):
            return self.payload.attack_damage_rank()
        dmg = self.attack_damage()
        return -1 if dmg == "T" else int(dmg or 0)


def build_event_catalog() -> dict[int, EventCard]:
    catalog: dict[int, EventCard] = {}
    for kind, source in (
        (EVENT_KIND_RESISTANCE, RESISTANCE_CATALOG),
        (EVENT_KIND_MAULING, MAULING_CATALOG),
        (EVENT_KIND_PILLAGE, PILLAGE_CATALOG),
    ):
        for source_id, payload in source.items():
            eid = event_id_for(kind, source_id)
            catalog[eid] = EventCard(
                event_id=eid,
                kind=kind,
                source_id=int(source_id),
                payload=payload,
            )
    return catalog


EVENT_CATALOG = build_event_catalog()


def event_kind(event_id: int, catalog: dict[int, EventCard] | None = None) -> str:
    cat = catalog if catalog is not None else EVENT_CATALOG
    card = cat.get(int(event_id))
    if card is not None and getattr(card, "kind", None):
        return str(card.kind)
    try:
        return parse_event_id(event_id)[0]
    except ValueError:
        # Test doubles may inject raw resistance/mauling/pillage payloads.
        if hasattr(card, "effect") and hasattr(card, "starting"):
            return EVENT_KIND_RESISTANCE
        if hasattr(card, "reward"):
            return EVENT_KIND_PILLAGE
        if hasattr(card, "effect") or hasattr(card, "attack_damage"):
            return EVENT_KIND_MAULING
        raise
