# Hardware test scripts

Manual checks run against a real panel or from the PC (`test_platform.py` board facts, `test_solid.py` /
`test_fill.py` patterns, `test_subpixel.py` blending, `test_new_panel.py` wiring, `test_screen_sender.py` screen
mirror sender). They are not part of the panel bundle. The automated desktop checks are `tools/check_runtime.py`
(includes the protocol fixtures) and `tools/bundle.py`.

Desktop: `cd firmware/tests && PYTHONPATH=.. python3 test_<name>.py`
