# You got a Lumitron panel: installing the PC app (Windows)

The panel works on its own: it shows its scenes and updates itself over Wi-Fi. The PC app is optional. It lets
you pick scenes, mirror part of your screen onto the panel and paste picture codes from friends.

## Install

1. Open **https://github.com/tjedwards/lumitron/releases/latest** and download `Lumitron-Setup-<version>.exe`
   (under *Assets*).
2. Run it. It installs just for you (no administrator password) into `%LOCALAPPDATA%\Programs\Lumitron` and adds
   *Lumitron* to the Start menu.

### "Windows protected your PC" (SmartScreen)

The installer isn't code-signed (a hobby project has no certificate), so the first time Windows shows a blue
*Windows protected your PC* box. Click **More info**, check that it says the file is `Lumitron-Setup-...exe`,
then **Run anyway**. You only see this for the first install: updates come from inside the app.

If the box has **no** *Run anyway* button, **Smart App Control** is on (Windows Security -> App & browser
control). It blocks every unsigned program and can't make an exception for one app. Ask whoever gave you the
panel before you change that setting. On some Windows versions it can't be turned back on without reinstalling Windows.

### Firewall prompt

The first time the app looks for the panel on your network, Windows Defender Firewall may ask whether Lumitron
may communicate on networks. Allow **Private networks** only (your home Wi-Fi), not Public ones. If you clicked
*Cancel* by mistake: Windows Security -> Firewall & network protection -> *Allow an app through firewall* ->
tick Lumitron under *Private*.

The panel and the PC must be on the same home network.

## Updates

- The panel updates itself while you're away from the PC (screen locked or idle for a while; the PC app tells it)
  or at night (03:00-05:00) if the PC is on, and only when it's on the PC's main power. The LEDs go dark for a few
  minutes while it does.
- The PC app checks once a day. When there's an update it asks first: **Install now** (the app closes, updates
  and reopens in a few seconds) or **Install at next start**. It never installs anything without your click.
- Updates only come from this project's GitHub releases and are signature-checked before they run.

## Uninstall

Settings -> Apps -> Installed apps -> Lumitron -> Uninstall. Your settings stay in `%APPDATA%\Lumitron`; delete
that folder too if you want them gone.
