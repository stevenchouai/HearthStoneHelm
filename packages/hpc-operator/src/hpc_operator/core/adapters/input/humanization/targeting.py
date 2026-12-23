"""UI bounding boxes (1920x1080 client reference) and constrained 2D Gaussian targeting."""

from __future__ import annotations

import random
from dataclasses import dataclass

from .config import ClickConfig


@dataclass(frozen=True)
class Rect:
    """Axis-aligned bounding box in 1920x1080 client coordinates."""

    left: float
    top: float
    right: float
    bottom: float

    @property
    def width(self) -> float:
        return max(0.0, float(self.right) - float(self.left))

    @property
    def height(self) -> float:
        return max(0.0, float(self.bottom) - float(self.top))

    @property
    def center(self) -> tuple[float, float]:
        return ((self.left + self.right) * 0.5, (self.top + self.bottom) * 0.5)

    def contains(self, x: float, y: float) -> bool:
        return self.left <= x <= self.right and self.top <= y <= self.bottom

    def inset(self, margin: float) -> "Rect":
        mx = min(max(0.0, margin), self.width * 0.45)
        my = min(max(0.0, margin), self.height * 0.45)
        return Rect(
            self.left + mx,
            self.top + my,
            self.right - mx,
            self.bottom - my,
        )


HAND_CARD_X: tuple[tuple[int, ...], ...] = (
    (),
    (885,),
    (820, 980),
    (750, 890, 1040),
    (690, 820, 970, 1130),
    (680, 780, 890, 1010, 1130),
    (660, 750, 840, 930, 1020, 1110),
    (660, 733, 810, 885, 965, 1040, 1120),
    (650, 720, 785, 855, 925, 995, 1060, 1130),
    (650, 710, 765, 825, 880, 950, 1010, 1070, 1140),
    (647, 700, 750, 800, 860, 910, 970, 1020, 1070, 1120),
    (644, 692, 740, 788, 836, 884, 932, 980, 1028, 1076, 1124),
    (642, 686, 730, 774, 818, 862, 906, 950, 994, 1038, 1082, 1126),
)

MY_HERO_BOX = Rect(912, 795, 1008, 905)
OPPO_HERO_BOX = Rect(912, 145, 1008, 255)
END_TURN_BOX = Rect(1525, 482, 1595, 518)
# Retry click zones shifted left onto the inner-left half of the End Turn button
# to avoid right-side embedded overlay panels (e.g. NetEase Box right deck tracker / turn timer).
END_TURN_RETRY_BOXES: tuple[Rect, ...] = (
    Rect(1500, 484, 1544, 516),
    Rect(1512, 488, 1556, 518),
)
HERO_POWER_BOX = Rect(1114, 814, 1186, 886)
MIDDLE_PLAY_BOX = Rect(780, 440, 1140, 560)
MY_DECK_BOX = Rect(1595, 580, 1675, 700)
OPPO_DECK_BOX = Rect(1595, 290, 1675, 410)
OPPO_SECRET_BOX = Rect(900, 90, 1020, 140)
HISTORY_BAR_BOX = Rect(215, 310, 275, 620)
RESET_PARKING_BOX = Rect(135, 45, 170, 75)

# Safe clickable corner & side toy areas for opponent-turn board interactions (State A).
# Kept well inside the 1920x1080 Hearthstone board and left of the top-right log overlay.
BOARD_CORNER_BOXES: tuple[Rect, ...] = (
    Rect(270, 105, 430, 255),
    Rect(1420, 105, 1565, 255),
    Rect(275, 745, 440, 895),
    Rect(1435, 745, 1580, 895),
    Rect(300, 430, 410, 560),
    Rect(1445, 625, 1545, 710),
)

# Unobstructed board side margins where the cursor can rest naturally in-match.
NEUTRAL_REST_BOXES: tuple[Rect, ...] = (
    Rect(340, 500, 460, 620),
    Rect(1360, 560, 1470, 670),
    Rect(520, 740, 640, 830),
)

# Legacy AFK edge zones kept for compatibility; runtime uses quiet in-place rest.
AFK_EDGE_BOXES: tuple[Rect, ...] = (
    Rect(140, 40, 210, 140),
    Rect(1660, 820, 1760, 960),
    Rect(140, 860, 220, 990),
)

UI_BOXES: dict[str, Rect] = {
    "my_hero": MY_HERO_BOX,
    "oppo_hero": OPPO_HERO_BOX,
    "end_turn": END_TURN_BOX,
    "hero_power": HERO_POWER_BOX,
    "middle_play": MIDDLE_PLAY_BOX,
    "my_deck": MY_DECK_BOX,
    "oppo_deck": OPPO_DECK_BOX,
    "oppo_secret": OPPO_SECRET_BOX,
    "history_bar": HISTORY_BAR_BOX,
    "reset_parking": RESET_PARKING_BOX,
}


def hand_card_box(card_index: int, card_num: int) -> Rect:
    """Return safe bounding box for a hand card, narrowed by neighbor spacing and fan arc."""
    if not (1 <= card_num < len(HAND_CARD_X) and 0 <= card_index < card_num):
        return Rect(910, 985, 1010, 1048)
    row = HAND_CARD_X[card_num]
    cx = float(row[card_index])
    spacing = 110.0
    if card_num > 1:
        dists = []
        if card_index > 0:
            dists.append(abs(cx - row[card_index - 1]))
        if card_index + 1 < card_num:
            dists.append(abs(row[card_index + 1] - cx))
        if dists:
            spacing = min(dists)
    half_w = min(40.0, max(12.0, spacing * 0.34))
    if card_num >= 7:
        half_span = max(1.0, (card_num - 1) * 0.5)
        edge_ratio = abs(card_index - half_span) / half_span
        arc_drop = 18.0 * (edge_ratio ** 2)
        top = 990.0 + arc_drop
        bottom = 1046.0 + min(14.0, arc_drop)
    else:
        top = 985.0
        bottom = 1048.0
    return Rect(cx - half_w, top, cx + half_w, bottom)


def my_minion_box(index: int, count: int) -> Rect:
    """Return safe bounding box for a friendly board minion."""
    count = max(1, count)
    cx = 960.0 - (count - 1) * 70.0 + index * 140.0
    return Rect(cx - 42.0, 548.0, cx + 42.0, 652.0)


def oppo_minion_box(index: int, count: int) -> Rect:
    """Return safe bounding box for an opponent board minion."""
    count = max(1, count)
    cx = 960.0 - (count - 1) * 70.0 + index * 140.0
    return Rect(cx - 42.0, 348.0, cx + 42.0, 452.0)


def sample_point_in_box(
    box: Rect,
    rng: random.Random,
    cfg: ClickConfig | None = None,
) -> tuple[float, float]:
    """Sample a constrained 2D Gaussian point strictly inside `box` (with safe margin)."""
    c = cfg or ClickConfig()
    safe = box.inset(c.safe_margin_px)
    if safe.width <= 1.0 or safe.height <= 1.0:
        return safe.center

    cx, cy = safe.center
    mean_x = cx + rng.gauss(0.0, safe.width * c.gaussian_center_bias_ratio)
    mean_y = cy + rng.gauss(0.0, safe.height * c.gaussian_center_bias_ratio)

    x = mean_x + rng.gauss(0.0, safe.width * c.gaussian_spread_ratio)
    y = mean_y + rng.gauss(0.0, safe.height * c.gaussian_spread_ratio)

    x = max(safe.left, min(safe.right, x))
    y = max(safe.top, min(safe.bottom, y))
    return (x, y)
