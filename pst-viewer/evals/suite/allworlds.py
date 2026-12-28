"""Every made-up mailbox of the suite in one dict: those of worlds.py and the four whose people say things in many ways (worlds_a.py, worlds_b.py)."""
from __future__ import annotations

from worlds import WORLDS
from worlds_a import WORLDS_A
from worlds_b import WORLDS_B

WORLDS.update(WORLDS_A)
WORLDS.update(WORLDS_B)
