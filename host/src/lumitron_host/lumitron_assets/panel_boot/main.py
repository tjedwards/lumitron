# main.py on the board (installed from slot_main.py) -- frozen OTA boot layer (protocol/OTA.md section 5).
# Runs the active slot's app: trial + watchdog, machine.reset() on a crash, the REPL on Ctrl-C.
import slotboot

slotboot.run()
