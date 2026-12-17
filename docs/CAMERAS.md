# Cameras

Which cameras Lobster Roll can control, how to set them up, and what to do when one will not
connect. For installing and running the app, see the [README](../README.md).

Lobster Roll takes each frame with your camera over a USB cable. It talks to the camera through
[libgphoto2](http://www.gphoto.org/proj/libgphoto2/), the same library NegPy's tethered capture
uses. The copy that comes with Lobster Roll is libgphoto2 2.5.34 (in python-gphoto2 2.6.4), so a
camera added to libgphoto2 after that version is not known yet.

> **Not tested with a real camera yet.** Lobster Roll is not released. The camera code is built and
> tested against simulated bodies; a Nikon D810 is the first real camera it will be tried with.
> Until then, the tiers below are what libgphoto2 and NegPy's experience lead us to expect.

## Supported cameras

| Tier | Cameras | What to expect |
|---|---|---|
| **1** | **Nikon** (the D810 first, then D800, D850 and the Z series), **Sony** Alpha in PC Remote mode, **Canon** EOS DSLRs and EOS R | Live view, shutter, aperture, ISO and white balance, RAW straight to the computer. These are the cameras we test with first. |
| **2** | **Fujifilm** X and GFX (X-H2, X-H2S, X-T5, X-S20, X-T50, X-M5, GFX100 II, GFX100S), **OM System / Olympus** (E-M1, E-M1 II, E-M5 II, OM-1, OM-1 II) | Expected to work the same way, with a few quirks (below). Reports welcome. |
| **3** | **Panasonic** Lumix GH5 (and G9), GX8 | libgphoto2 lists these two for tethered shooting. Other Lumix bodies may connect but are not expected to work well. |
| **Not supported on macOS** | **Pentax / Ricoh** | See [Pentax](#pentax-and-ricoh) below. |

Some cameras of a supported brand are still missing from libgphoto2 2.5.34, for example the
**Sony A7C II** and the **OM System OM-5**. They may show up in the camera list but cannot take a
picture.

A camera that is not in the table may still work: libgphoto2 has a general entry that tries any
camera speaking PTP. Try it, and tell us how it went (see [Reporting a camera that does not work](#reporting-a-camera-that-does-not-work)).

## Set up the camera

Do this once on the camera before you plug it in.

1. **Image quality: RAW only.** Not RAW + JPEG, not JPEG. Lobster Roll refuses anything that is not
   a RAW file, because a JPEG cannot be converted well: "The camera sent a JPEG or another non-RAW
   file. Set its image quality to RAW only (not RAW + JPEG), then try again."
2. **The USB mode for your brand** (next section).
3. **Manual exposure and manual focus.** Set shutter, aperture and ISO on the camera or in Lobster
   Roll, and focus once on the film. Auto ISO is not offered: every frame of a roll should be shot
   the same way.
4. **Turn off auto power off**, or set it long, so the camera does not fall asleep halfway through a
   roll.
5. **Use a direct cable.** Plug the camera into the Mac itself, not into a hub or a monitor's USB
   port, if it drops out.

### USB mode by brand

| Brand | Camera setting |
|---|---|
| **Nikon** | Nothing to set. Plug it in and switch it on. |
| **Sony** | **PC Remote** on, connection method **USB**, USB mode **Remote Shoot** (the menu names differ slightly between bodies). Where the camera asks where to save stills, choose **PC Only**. In any other USB mode (Mass Storage, MTP) the camera connects but cannot take pictures. |
| **Canon** | Nothing to set. **Turn off Wi-Fi**: on many EOS bodies the USB port does not work while Wi-Fi is on. |
| **Fujifilm** | **USB TETHER SHOOTING AUTO**. The FIXED mode refuses with "Access denied". |
| **OM System / Olympus** | **RAW/Control** (the camera asks when you plug it in on most bodies). |
| **Panasonic** | **PC(Tether)**. |

### Capture to the computer, not the card

Each picture goes straight to your Mac, into the roll's folder, and is deleted from the camera
once it is safely on disk. You do not need to empty the card afterwards.

- **Nikon and Canon:** Lobster Roll sets the camera to save into its own memory, so a card is not
  needed.
- **Sony:** with PC Only, nothing is written to the card.
- **Fujifilm:** these bodies cannot be told where to save. Lobster Roll deletes each shot from the
  camera after downloading it, because otherwise the camera's buffer fills up and live view stops.
- **OM System:** keep a memory card in the camera. libgphoto2 has a report of capture failing with
  an empty card.

### Quirks worth knowing

- **Sony:** the first picture of a session waits about 3 seconds; later ones do not. On older bodies
  the shutter speed changes one step at a time, so a big change takes a moment.
- **Fujifilm:** if autofocus is on and fails to find focus, the camera takes the picture again.
  Use manual focus.
- **Panasonic:** some bodies (the S5 II, the G9 II) take 30 seconds or more per picture.

## White balance

White balance only changes how **live view** looks. Lobster Roll keeps the RAW file, and the
converter balances every frame on the film base itself, never on the camera's white balance. So
the setting is marked "Live view only", and Lobster Roll leaves your camera's white balance as it
is when it connects.

If live view looks too orange or too blue to judge, turn on **Neutral live view** (off by default).
While Lobster Roll holds the camera, it sets the camera to daylight; when it lets go, it puts your
setting back. A colour temperature in Kelvin is offered on Canon, Sony, Fujifilm, OM System and
Panasonic bodies; Nikon bodies only have their white balance presets over USB.

A setting the camera does not offer over USB is shown as unavailable rather than as an error.

## macOS: when the camera is "in use"

macOS has a camera service of its own (`ptpcamerad`). When an app that watches for cameras is
running, macOS takes the camera as soon as it is plugged in, and Lobster Roll cannot connect.
Lobster Roll then names the app it finds, for example:

> Photos is holding the camera. Quit Photos, then click Reconnect.

Apps that take the camera, or wake the service that does:

- **Photos**, **Preview** and **Image Capture**;
- **NX Studio** and **NX Tether** (Nikon), **Lightroom** and **Lightroom Classic**, **Capture One**;
- **Google Drive** and **Dropbox**, including when they only run in the menu bar;
- **D810 Remote**.

What to do:

1. **Quit the apps it names**, then click **Reconnect**. Lobster Roll tries a few times over the next
   few seconds, because macOS takes a moment to let go.
2. **Stop them from starting with your Mac.** Sync apps such as Google Drive and Dropbox start at
   login: remove them in System Settings › General › Login Items, or quit them before a scanning
   session.
3. **Stop Photos from opening by itself.** Open Image Capture with the camera plugged in, choose
   the camera, and set "Connecting this camera opens" to "No application". Then quit Image Capture.
4. **Still in use?** Unplug the camera, plug it back in, and click Reconnect straight away. Once
   Lobster Roll has the camera, it keeps it until you unplug it.

If no app is found, Lobster Roll says "The camera is connected, but macOS is holding it", and the
same steps apply.

**Take the camera from macOS (experimental).** This setting, off by default, stops macOS's camera
service and connects in the same moment, before macOS starts it again. It needs no administrator
password. It has not been tried with a real camera yet, so use it only when the steps above do
not help.

## Pentax and Ricoh

Pentax and Ricoh cameras **cannot be controlled on macOS**. In PTP mode libgphoto2 can see them
but not take pictures. Tethered shooting needs a different USB connection that libgphoto2 only
supports on Linux. On a Mac, Ricoh's own [IMAGE Transmitter 2](https://www.ricoh-imaging.co.jp/english/products/imagetransmitter2/)
is the way to shoot tethered; Lobster Roll cannot drive it.

## Reporting a camera that does not work

Open an issue at <https://github.com/michaelruml/lobster-roll/issues> and include:

- **The camera:** make, model and firmware version (in the camera's setup menu).
- **The USB mode** it was in (see [USB mode by brand](#usb-mode-by-brand)), and the image quality.
- **Your Mac:** model, macOS version, and how the camera is connected (straight in, a hub, an
  adapter).
- **Lobster Roll's version** (Settings › About).
- **What you did and what happened**, with the exact message Lobster Roll showed.
- **The camera list.** With the camera plugged in and on, run this in Lobster Roll's folder and copy
  what it prints:

  ```sh
  .venv/bin/python -W ignore -c "import gphoto2 as gp; l = gp.Camera.autodetect(); print([(l.get_name(i), l.get_value(i)) for i in range(l.count())])"
  ```

  An empty list `[]` means libgphoto2 does not see the camera at all (cable, USB mode or the camera
  is asleep). For a Sony, the name shows the mode: "(PC Control)" is right, "(MTP mode)" is not.
- **The log.** When you start Lobster Roll from Terminal (`.venv/bin/python -m lobster_roll`), copy
  what Terminal shows. When it was started without a terminal, attach `dumbconvert.log` from
  `~/Library/Application Support/Lobster Roll/` (the previous run's is `dumbconvert.old.log`).

Reports about cameras we have not tested are just as welcome as bug reports: a line saying "the
X-T5 works" helps the next person.
