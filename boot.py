"""
MicroPython boot.py (runs once on ESP32 power-on/reset before main.py).

Keep boot.py minimal so REPL/upload tools always stay responsive.
"""

import gc

gc.collect()
print("\n[boot] Aerator Monitor starting...")
