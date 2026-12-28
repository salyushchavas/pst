"""Every made-up mailbox of the suite in one dict: those of worlds.py and the four whose people say things in many ways (worlds_a.py, worlds_b.py),
and those of the stress test (worlds_c.py, worlds_d.py)."""
from __future__ import annotations

from worlds import WORLDS
from worlds_a import WORLDS_A
from worlds_b import WORLDS_B
from worlds_c import WORLDS_C
from worlds_d import WORLDS_D

WORLDS.update(WORLDS_A)
WORLDS.update(WORLDS_B)
WORLDS.update(WORLDS_C)
WORLDS.update(WORLDS_D)
