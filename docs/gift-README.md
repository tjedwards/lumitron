# You got a Lumitron panel: getting started

The same guide, phone-friendly: **https://tjedwards.github.io/lumitron/** (QR code: `docs/guide-qr.png`). This file
is a printable copy of that page (`web/index.html`); when they disagree, the page is right.

## The panel

The panel is built into your PC and gets its power from it. It plays its animated scenes (forest, desert, fire,
aquarium and more, with a clock on top if you like) by itself, with or without the app.

It has two power sources: the PC's power supply (a Molex cable) for full brightness while the PC is on, and a USB
header on the motherboard. Most motherboards keep USB power on while the PC is asleep or shut down (but still plugged
in and switched on at the wall), so the panel keeps going in a dimmer low-power mode then.

Connect it to your Wi-Fi once (below) and it also shows the right time on its clock, updates itself with new scenes
and fixes, and can be controlled from the PC app.

## Install the PC app (Windows)

1. On the PC, open **https://github.com/tjedwards/lumitron/releases/latest** and download
   `Lumitron-Setup-<version>.exe` (under *Assets*).
2. Run it. It installs just for you, with no administrator password, and adds *Lumitron* to the Start menu.

### "Windows protected your PC"

The installer isn't code-signed (this is a hobby project), so the first time Windows shows a blue box. Click
**More info**, check the file is `Lumitron-Setup-...exe`, then **Run anyway**. You only see this once: later updates
come from inside the app.

No **Run anyway** button? Smart App Control is on, and it blocks every unsigned program. Ask whoever gave you the
panel before changing it: on some PCs it can't be turned back on without reinstalling Windows.

### Firewall question

Windows may ask whether Lumitron may use networks. Allow **Private networks** (your home Wi-Fi) only. Clicked
*Cancel* by mistake? Windows Security -> Firewall & network protection -> *Allow an app through firewall* -> tick
Lumitron under *Private*.

## Connect the panel

### Plug it in

With the PC shut down and switched off at the wall, connect both of the panel's cables inside the PC:

- **USB:** the panel's USB lead goes on a spare USB 2.0 header on the motherboard (a 9-pin header, usually labelled
  `USB` or `F_USB`; your motherboard manual shows where). It runs the panel's controller, and it's how the app sets up
  the panel's Wi-Fi and gets it going again if Wi-Fi stops working. (Everyday control goes over your home network.)
  A header is best: it's inside the case, and it keeps the panel going in low-power mode while
  the PC is off. (A USB port on the PC also works, with a 9-pin to USB-A adapter, but it's often switched off with
  the PC.)
- **Molex power:** a 4-pin Molex plug from the PC's power supply goes on the panel's power lead. It powers the LEDs
  at full brightness, and the panel only updates itself while it has it. It only has power while the PC is on.

Without the Molex cable the panel still works, dimmed, on USB power alone, but it won't update by itself. Without
the USB lead it stays dark: the Molex cable doesn't power the controller.

### Set up Wi-Fi and pair the app

Done once, over the USB lead, with the PC on.

1. Start Lumitron. The first time, its window opens with **Set up panel over USB**. (Closed it? Click the Lumitron
   icon in the taskbar tray, then **Pair over USB...** in the yellow bar at the top of the window.)
2. Pick the port marked *Lumitron* and click **Connect**. The panel's lights pause while it's being set up.
3. If the app has already found the panel on your network, **Keep the panel's Wi-Fi** is on: leave it. Otherwise pick
   your home network and type its password. Only 2.4 GHz networks work; most home routers offer one.
4. Check the **Timezone** and **US daylight saving**, so the clock shows your local time. They're filled in from your
   PC; the timezone is hours from UTC in standard time (Eastern -5, Central -6, Mountain -7, Pacific -8).
5. Click **Save and restart panel**. The panel goes dark for a few seconds; the window says **Done** when the app has
   found it on the network.

The PC and the panel must be on the same home network. New PC, or the app says *Not paired with this panel*? Do
these steps again.

## Everyday use

Lumitron lives in the taskbar tray (the little computer icon; it may be under the **^** arrow). Click it to open
the app, right-click it for the menu.

- **Scenes and the clock:** open Lumitron and click a scene to make it the panel's choice; it stays on it, even after
  a restart. The **Clock** tile shows or hides the small clock and sets its look and colours, for every scene or
  just one.
- **When you step away:** in **Settings**, choose what the panel does while the PC is locked or idle: nothing, dim,
  or go dark.
- **Mirror your screen:** open Lumitron, click the **Screen mirror** scene, then **Start**, and choose the part of the
  screen to show: the mouse wheel sizes the box, a left-click keeps a still picture, a right-click keeps it live, and
  Esc cancels. On Windows it mirrors your main monitor.
  Shortcut: pick a **Hot corner** in the tray menu. Pushing the mouse into that corner shows the Lumitron button
  (click it to open the app, right-click it to start or stop mirroring). Parking the mouse there also dims your
  monitor and keeps the PC awake until you move away.
- **Pictures from friends:** a Lumitron picture is a link or a code. Open the link to preview it, then press
  **Send to Lumitron**. Got just the code? Copy it, then choose **Paste image** from the tray menu, or paste it into
  **Share code** in the app. While you mirror your screen, **Save image** keeps what the panel shows as a picture.

## Updates

- The panel updates itself while you're away (PC locked or idle) or overnight, as long as the PC is on and the panel
  has its Molex power. Its lights go dark for a few minutes while it does.
- Molex cable not connected? The app says so instead of updating. Plug it in, or click **Update on USB power...** and
  keep the PC on and awake until the panel lights up again.
- If an update ever fails, the panel undoes it by itself and keeps running the previous version (2 magenta blinks on
  the status light). It skips that version and picks up the next one with a fix.
- The app checks once a day and asks first: **Update now** (it closes and reopens in a few seconds) or
  **Install at next start** (**At next start** in Settings). It never installs anything without your click.
- Updates only come from this project's GitHub releases and are signature-checked before they run.

## If something's wrong

- **Panel dark:** that's normal for a few seconds after the PC starts or the panel restarts, and for a few minutes
  while it updates. Dark for longer, or frozen: tray menu -> **Restart panel**.
- **App not responding:** tray menu -> **Restart Lumitron (PC app)**.
- **App can't find the panel:** check the PC is on your home network (not a guest network), then do
  *Connect the panel* again.
- **Clock shows no time:** the panel isn't on Wi-Fi yet; see *Connect the panel*.
- **Panel dim and never updates:** its Molex power cable isn't connected; see *Connect the panel*.
- **Panel acting up after an update:** Settings -> **Set up panel over USB...** -> **Connect** -> **Roll back to the
  previous firmware**. Automatic updates then pause until you click **Update now**.
- **Panel still dark or frozen after Restart panel:** shut the PC down, switch it off at the wall (or the power
  supply's switch) for 10 seconds, then start it again. Restarting Windows isn't enough: the panel keeps its USB power
  through a restart.
- **Panel dark while the PC is off:** the motherboard switches USB power off when the PC shuts down (some have a BIOS
  setting for this, often called ErP). The panel comes back when the PC starts.

### The little status light inside the PC

Steady colours first, then blinks (a short burst every 3 seconds). A single white flash means the panel just
accepted a change from the app.

| Light | Meaning |
|---|---|
| Aqua | All good, talking to the app |
| Green | All good, on its own |
| Blue | Updating: the panel is dark for a few minutes, leave the PC on |
| White | Paused for USB setup; restart the panel if it stays white |
| Red | A scene failed: pick another or restart the panel |
| Off | Normal for a few seconds while the panel starts or restarts. Off for more than a minute: restart the panel |
| 2 orange blinks | No Wi-Fi |
| 1 yellow blink | Doesn't know the time yet |
| 3 amber blinks | Low-power mode: the PC is asleep or off, or the Molex power cable isn't connected |
| 2 magenta blinks | An update didn't work and was undone; it keeps running the previous version |
| 3 violet blinks | An update needs a USB reinstall: tell whoever gave you the panel |
| 1 white blink | Starting up |

## Uninstall

Settings -> Apps -> Installed apps -> Lumitron -> Uninstall. Your settings stay in `%APPDATA%\Lumitron` and
`%LOCALAPPDATA%\Lumitron`; delete those folders too if you want them gone. The panel keeps playing its scenes without the app.

Still stuck? Ask whoever gave you the panel.
