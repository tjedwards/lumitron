# boot.py -- frozen OTA boot layer (protocol/OTA.md section 5). Installed over USB, never over the air.
# Picks the app slot and puts it first on sys.path. Runs on every start, including raw-REPL soft resets.
import slotboot

slotboot.boot()
