"""Short path through place, assign, move, attack, and pillage.

Five cost-free cards are dealt each round. Attack money comes from the
damage deck (keep one card as cash). Destroying resistance still pays the
card's cash_for_destroying. Service, scout reveals, and first-unit advance
each pay 1. Game ends when the money deck or the promotion pool runs out
(most cash / most promotion points wins).
"""

from sixtyfivekmconvoy.core.configs.retire import *  # noqa: F403

CONFIG_NAME = "minimal"

CARDS_TO_DEAL_FIRST_ROUND = 5
CARDS_TO_DEAL = 5
ATTACK_CASH = 0
INCENTIVE_ATTACK_CASH = ATTACK_CASH
FIRST_UNIT_ADVANCE_CASH = 1
INCENTIVE_FIRST_UNIT_ADVANCE_CASH = FIRST_UNIT_ADVANCE_CASH
REVEAL_MAULING_CASH = 1
REVEAL_RESISTANCE_CASH = 1
INCENTIVE_SCOUT_CASH = REVEAL_RESISTANCE_CASH
SERVICE_CASH = 1
INCENTIVE_SERVICE_CASH = SERVICE_CASH
PROMOTION_POINTS_TO_WIN = 0
CASH_TO_WIN = 0
CASH_WIN_AT_END_OF_ROUND = False
PROMOTION_POOL = 11
USE_OFFICER_QUEUE = False
MAULING_QUEUE_FACE_UP = True
PILLAGE_QUEUE_FACE_UP = True
RESISTANCE_QUEUE_LENGTH = 1
SCOUT_RESISTANCE_DRAW = 1
