"""
Audible Windows Host Chime for Trade Entry & Exit Events.
Runs in a daemon thread so trade execution and HTTP handlers never block.
"""

import logging
import sys
import threading

logger = logging.getLogger(__name__)


def play_trade_beep(event: str = "ENTRY", blocking: bool = False) -> None:
    """
    Plays an audible winsound.Beep chime sequence on Windows:
    - ENTRY: rising two-tone chime
    - EXIT_WIN: ascending three-tone win chime
    - EXIT_LOSS: descending two-tone stop-loss alert
    """
    if not sys.platform.startswith("win"):
        return

    ev = str(event or "ENTRY").upper()
    if ev == "EXIT_WIN":
        notes = [(1046, 120), (1318, 120), (1568, 240)]
    elif ev == "EXIT_LOSS":
        notes = [(660, 180), (440, 280)]
    else:
        notes = [(880, 140), (1320, 220)]

    def _run():
        try:
            import winsound
            for freq, dur in notes:
                winsound.Beep(freq, dur)
        except Exception as e:
            logger.debug("Beep chime skipped: %s", e)

    if blocking:
        _run()
    else:
        threading.Thread(target=_run, daemon=True, name=f"Beep-{ev}").start()
