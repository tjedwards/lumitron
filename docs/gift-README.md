# You got a Lumitron panel: installing the PC app (Windows)

The same instructions, phone-friendly: **https://tjedwards.github.io/lumitron/** (QR code: `docs/guide-qr.png`).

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

## Pair the app with your panel

The app has to be paired with your panel once, over USB. Until then it can't control the panel.

1. Check the panel's USB cable is plugged into the PC. Use a data cable: some phone-charging cables carry no data.
2. The first time the app starts, its window opens with **Set up panel over USB**. If you closed it, click the
   Lumitron tray icon. The yellow bar at the top says the PC isn't paired: click **Pair over USB...**.
3. Pick the port marked *Lumitron* and click **Connect**.
4. If the panel already works on your Wi-Fi, leave **Keep the panel's Wi-Fi** on. Otherwise turn it off and pick
   your home network (only 2.4 GHz networks work), then type its password.
5. Click **Save and restart panel**. The panel goes dark for a few seconds, and the window shows **Done** once the
   app has found it on the network.

If the app ever says *Not paired with this panel* again (the panel was set up again, or you got a new PC), do the
same steps.

## Updates

- The panel updates itself while you're away from the PC (screen locked or idle for a while; the PC app tells it)
  or at night (03:00-05:00) if the PC is on, and only when it's on the PC's main power (the Molex cable). The LEDs
  go dark for a few minutes while it does. Molex cable not connected? The app says so, and offers **Update on USB
  power...**: keep the PC on and awake until the panel lights up again.
- The PC app checks once a day. When there's an update it asks first: **Install now** (the app closes, updates
  and reopens in a few seconds) or **Install at next start**. It never installs anything without your click.
- Updates only come from this project's GitHub releases and are signature-checked before they run.

## Uninstall

Settings -> Apps -> Installed apps -> Lumitron -> Uninstall. Your settings stay in `%APPDATA%\Lumitron`; delete
that folder too if you want them gone.
