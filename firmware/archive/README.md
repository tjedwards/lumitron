# Archived demos

Standalone demos that are not registered coordinator scenes.
They are not part of the panel bundle (`tools/bundle.py`) and are kept for reference and for porting to `run(ctx)`
scenes later.

Desktop: `cd firmware/archive && PYTHONPATH=.. python3 demo_<name>.py`
Board: `mpremote run archive/demo_<name>.py` (with the runtime modules already on the board).
