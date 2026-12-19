# Lobster Roll User Guide

Lobster Roll scans a roll of film with your camera, frame by frame, and hands the finished roll to
DumbConvert to turn into pictures. The **Robolobster** moves the film through the Lobster Holder AIO;
your camera takes each frame over USB.

> **Not released yet.** Nothing here has run on a built Robolobster yet. The app is built and tested
> against a simulated Robolobster and simulated cameras. Numbers marked *est.* are estimates that will
> be tuned on the bench.

Contents: [Install](#install) · [Try it without hardware](#try-it-without-hardware) ·
[Connect the Robolobster and the camera](#connect-the-robolobster-and-the-camera) ·
[Change the film format](#change-the-film-format) · [Manual mode](#manual-mode) ·
[Set Up Robolobster](#set-up-robolobster) · [Frame advance settings](#frame-advance-settings) ·
[Roll scan](#roll-scan) · [Short strips and the leader](#short-strips-and-the-leader) ·
[Converting](#converting) · [Troubleshooting](#troubleshooting)

## Install

1. Download the zip and unzip it.
2. Move **Lobster Roll** to Applications.

Lobster Roll is for Macs with Apple Silicon.

### Signed or ad hoc

Every build is one of two kinds, and it matters the first time you open it.

- **Signed and notarised** (signed with a Developer ID and checked by Apple): opens normally, like any
  app from the internet. Public releases are always this kind.
- **Ad hoc** (signed on the build Mac only, for testing): macOS blocks it the first time. Open it once
  like this:
  1. Right-click (or Control-click) **Lobster Roll.app**, choose **Open**, then **Open** again.
  2. Or: open it, click **Done** when macOS says it cannot be opened, go to **System Settings ›
     Privacy & Security**, scroll down and click **Open Anyway**, then confirm.

  You do this once for each copy of the app. A new download is a new copy, so it asks again.

Not sure which one you have? In Terminal, `codesign -dv "/Applications/Lobster Roll.app"` shows
`Signature=adhoc` for an ad-hoc build and `Authority=Developer ID Application: …` for a signed one.

To run Lobster Roll from source instead, see the [README](../README.md).

## Try it without hardware

You do not need a Robolobster or a camera to try Lobster Roll. A simulated Robolobster moves a
simulated strip of film, and a simulated camera looks at it. You can scan a whole roll on your desk.

- **The built app:** in Terminal, `open -a "Lobster Roll" --args --simulate`.
- **From source:** double-click `run-lobster-roll-sim.command`.

Whenever the app is on a simulator, the Capture page shows a **Simulated Robolobster** badge under the
firmware line, and the window title reads "Lobster Roll (simulated Robolobster)". A scan made on the
simulator can never be mistaken for a real one. A real Robolobster never gets the badge.

The **Simulator window** shows where the film really is, loads other film and makes things go wrong on
purpose: a jam, a slip, the end of the film, a pulled cable. Open it from **Simulator › Show
Simulator…** or the **Simulator…** button on the Capture page.

You can also run the simulator on its own and connect the app to it by address:

```sh
open -n -a "Lobster Roll" --args --robolobster-sim                # the Simulator window, on port 5555
open -a "Lobster Roll" --args --device socket://localhost:5555    # the app, connected to it
```

`--robolobster-sim --tcp PORT` picks another port. Closing the Simulator window stops the simulator.
More, including what each fault does: [SIMULATOR.md](SIMULATOR.md).

## Connect the Robolobster and the camera

1. **Plug the Robolobster into the Mac.** Use a USB port that supplies at least 900 mA; avoid unpowered
   hubs. The Robolobster draws about 0.5 A at its peak (est.), which leaves no margin on an older
   500 mA port.
2. **Set up the camera.** RAW only (not RAW + JPEG), the USB mode your brand needs, capture to the
   computer. Which cameras work and how to set each brand up: [CAMERAS.md](CAMERAS.md).
3. **Connect it** with its USB cable and switch it on.
4. Open the **Capture** tab and click **Connect**. The Robolobster answers first ("Connected",
   with its firmware and protocol), then the camera opens and live view starts.

If the Robolobster says "Not calibrated yet. Use Set Up Robolobster… for accurate frame spacing.", see
[Set Up Robolobster](#set-up-robolobster). The app still works, with estimated spacing.

If the cable comes out, the panel says so and offers **Reconnect**.

## Change the film format

The holder is set up by hand for 35 mm or for 120. When you switch between them:

- **O-rings:** move them to the **inner grooves** for 35 mm and the **outer grooves** for 120. The
  O-rings touch only the film edges.
- **35 mm:** fit the two entry adapters and the 35 mm Insert.
- **120:** remove the two entry adapters and the 35 mm Insert, and fit the Insert for 120.

Then choose the same format in **Settings › Frame advance › Film format**. When you change from 35 mm
to 120 or back, the app reminds you: "Check the O-rings, the film Insert and the 35 mm adapters match
the film." Every Roll scan asks the same before the film moves.

## Manual mode

The **Manual** panel on the Capture page moves the film and takes single pictures, for one frame, a
test, or a frame a roll scan missed.

| Button | Key | What it does |
|---|---|---|
| Move back 10 mm / 1 mm | <kbd>Shift</kbd>+<kbd>←</kbd> / <kbd>←</kbd> | Moves the film back |
| Move forward 1 mm / 10 mm | <kbd>→</kbd> / <kbd>Shift</kbd>+<kbd>→</kbd> | Moves the film forward |
| | <kbd>Alt</kbd>+<kbd>←</kbd> / <kbd>Alt</kbd>+<kbd>→</kbd> | Nudges the film about 0.02 mm back or forward, for centring a frame |
| Advance One Frame | <kbd>Space</kbd> | Moves the film by one frame of the chosen format |
| Capture Frame | <kbd>Return</kbd> | Takes one picture and saves it in the Manual folder |
| Open in Convert | | Adds the frame you captured last to Convert, as a single frame |
| Stop | <kbd>Esc</kbd> | Stops the film |
| Emergency Stop | | Stops the film at once. Click **Reset** to carry on |

The keys work only while the Capture tab shows. When a roll scan asks you to centre a frame,
<kbd>Return</kbd> confirms it instead of taking a picture, and during a scan <kbd>C</kbd> (as
**Re-centre**) asks to centre the next frame ([Re-centre](#re-centre)).

Live view shows a line across the film at the centre of the gate, and the outline of one frame of the
format chosen in Settings. Centre a frame by moving it until it sits evenly on the line, inside the
outline. After **Set Up Robolobster…** the outline is drawn to what the set-up measured with your
camera; before that, Lobster Roll sizes it from the frame it sees, so it can be missing until a whole
frame is in view.

Single frames go to `~/Pictures/Lobster Roll/Manual`. Choose another folder in **Settings ›
Scanning setup › Manual captures**.

The **Camera** panel sets the shutter, aperture and ISO for each frame. White balance there changes
only how live view looks: the scan is balanced on the film base when it converts.

## Set Up Robolobster

The Robolobster cannot see the film. It only knows how far it has turned its rollers, and each roller
has a little play in its gears. **Set Up Robolobster…** measures all of that from live view, once, and
stores it on the Robolobster itself. You never measure anything.

1. On the Capture page, click **Set Up Robolobster…**.
2. "Put film in from the left until a frame is in the gate. Any film works: a strip of at least 6
   frames or a whole roll." Then click **Continue**.
3. "Setting up… the film moves a few millimetres back and forth. Don't touch it." Live view measures
   each roller's play, both ways, and how well the two rollers agree. The film comes back to where you
   put it.
4. The result ("Robolobster is set up: gear play 0.6 mm, the two rollers agree to 0.1 %."). Click
   **Save to Robolobster**.

Use a cut strip when you can: only a strip whose end leaves the first roller lets the set-up compare the
two rollers. With a whole roll it says so, and a roll scan of cut strips then asks you to centre one
frame after the second roller takes over ([Re-centre](#re-centre)). On 35 mm the perforations also set
the scale.

It needs live view, and an exposed frame in the gate: it stops with "Live view is needed for set-up…"
or "Put an exposed frame in the gate. Clear film or an empty gate has nothing to measure.", and
**Try Again** starts over once that is fixed. Nothing is written to the Robolobster before you save, so
**Cancel**, at any point, leaves it as it was.

The frame spacing is not part of the set-up: every Roll scan learns it from the first frames you
centre ([Teaching the frame spacing](#teaching-the-frame-spacing)), in the Robolobster's own units, so
a small error in the set-up cancels out.

**Check Calibration…** advances the film five frames and measures in live view how far the frames
drift ("Drift after 5 frames: 0.3 mm."). It changes nothing. If the drift jumps at the third advance,
that is where the strip passes from the first roller to the second, not a calibration error.

**Measuring by hand (Advanced…)** is for bench testing and needs a ruler: **Set Up Robolobster…** ›
**Advanced…** opens the old measuring steps. It takes a strip of at least 228 mm (a 6-frame strip of
35 mm); you mark the film, let it move, and read where your mark is now. Nothing is written before
**Save to Robolobster**.

## Frame advance settings

**Settings › Frame advance** sets how the film moves between frames.

- **Advance by:** **Fixed** moves the film the same distance every frame. **Detect** will find the
  gap between frames in live view; frame detection is coming in a later version, so until then it
  moves by the fixed distance too.
- **Film format:** 35 mm, or 120 in 6×4.5, 6×6, 6×7 or 6×9. It sets the distance and the frames per
  strip.
- **Distance:** one frame along the film. 35 mm is standard (38 mm). Every 120 distance depends on the
  camera that shot the film (typically 47, 63, 77 and 92 mm). A Roll scan learns the real distance
  from the first frames you centre ([Teaching the frame spacing](#teaching-the-frame-spacing)), so this
  only has to be close.
- **Frames per strip:** how many frames you cut each strip to. A Roll scan asks for the next strip
  after this many.
- **Leader:** the length of your clear leader (the kit's is 70 mm). See
  [Short strips and the leader](#short-strips-and-the-leader).
- **Frames to teach:** how many frames a Roll scan asks you to centre at the start, to learn the
  distance between frames: 3, or 2 to 5. More frames give a more exact distance.

Your own distance and frames per strip are kept for each format.

## Roll scan

A Roll scan takes a whole roll, frame by frame, into its own folder, then opens it in Convert.

1. In the **Roll scan** panel, give the roll a name and the number of **Frames** to scan. The
   Robolobster has no film sensors, so it cannot find the end of the film by itself: the scan stops
   after this many frames.
2. Check **Frames per strip** (or set it in Settings › Frame advance).
3. Click **Start Roll Scan**. Before the film moves, the app:
   - asks you to check the O-rings, the Insert and the adapters;
   - asks for a leader if your strips need one ([below](#short-strips-and-the-leader));
   - takes one test picture and stops if it is not a RAW;
   - sets the exposure once and keeps it for the whole roll.
4. "Load the first strip, leader first, then click Continue." Feed the strip in until the first
   roller holds it, then click **Continue**. The film moves to frame 1.
5. "Centre frame 1 on the lines with ← →, then press Return." The first few frames teach the scan
   the distance between frames ([below](#teaching-the-frame-spacing)). Then the scan runs by itself.
6. After the last frame of a strip, the strip comes out and the app asks for the next one.
7. "Roll scanned: 36 frames." The roll opens in Convert.

### Keys while centring a frame

| Key | What it does |
|---|---|
| <kbd>←</kbd> / <kbd>→</kbd> | Moves the film 1 mm back or forward |
| <kbd>Shift</kbd>+<kbd>←</kbd> / <kbd>Shift</kbd>+<kbd>→</kbd> | Moves it 10 mm |
| <kbd>Alt</kbd>+<kbd>←</kbd> / <kbd>Alt</kbd>+<kbd>→</kbd> | Nudges it about 0.02 mm, for the last bit |
| <kbd>Return</kbd> | Confirms the frame is centred (as **Continue**) |
| <kbd>C</kbd> | During a scan: lets the next frame wait to be centred (as **Re-centre**) |

The keys work while the Capture tab shows. Centre a frame on the line across the film, inside the
frame outline.

### Teaching the frame spacing

Cameras space frames differently, especially on 120, and nobody can measure that to a tenth of a
millimetre. So the scan learns it: you centre the first 3 frames (**Frames to teach** in Settings ›
Frame advance), and the app measures how far it moved the film from one to the next.

- Each frame stops a little short of the lines. Bring it forward with <kbd>→</kbd>, and
  <kbd>Alt</kbd>+<kbd>→</kbd> for the last bit, until it sits evenly on the centre line, then press
  <kbd>Return</kbd>. Coming forward is more exact than going back, so if you go past the line, go back
  a little more than you need and come forward again.
- "Centre frame 2, then press Return." Each frame you centre is scanned as usual: none is wasted.
- "Frame spacing learned: 77.3 mm." The rest of the roll moves by that distance. A resumed roll keeps it.

Tick **Remember for this camera and format** to keep the distance for your camera and this film
format. The next roll then offers **Use Saved Spacing (77.3 mm)** at frame 1 (<kbd>Return</kbd>); centre
frame 1 and the scan runs on at once. **Teach Again** learns it anew.

If the frames you centred are far apart from the distance expected (more than a fifth of it), the
scan says so and goes on at the distance in Settings: you may have centred the wrong frame.

**An uncut roll** goes through in one piece and needs no leader. Set Frames per strip to at least the
roll's frame count (36 for a 36-exposure roll).

**Cut strips** are scanned one after another into the same roll. The usual cuts are 6 frames for
35 mm, and 4, 3, 2 and 2 frames for 6×4.5, 6×6, 6×7 and 6×9.

While a scan runs:

- **Pause** waits for the step under way to end, then holds.
- **Stop** ends the scan after the frame under way. The frames scanned are kept, and **Convert the …
  frames scanned** opens them in Convert.
- **Retake Frame** takes the frame in the gate again before the film moves on. The earlier take goes
  into `superseded/`. For an earlier frame, move the film back and use Capture Frame.
- **Re-centre** (<kbd>C</kbd>) lets the next frame wait for you to centre it ([below](#re-centre)).

### Re-centre

Frames can creep off the centre along a roll, most of all on 120 cameras whose frame spacing grows
towards the end of the roll. When you see a frame sitting off the lines, click **Re-centre** or press
<kbd>C</kbd>. The frame being scanned is finished first; the next one stops a little short and waits:
"Centre frame 7, then press Return." Bring it forward onto the lines as when teaching, then press
<kbd>Return</kbd>. It is scanned where you left it, and the frames after it follow: the scan keeps a
running frame spacing from the frames you centred (the middle value of the last few), and says so
("Frame spacing now 77.4 mm."). A frame centred far from where the spacing so far puts it (more than
3 mm) is scanned there but does not change the spacing.

**Cut strips and the second roller.** Partway along each strip the second roller takes the film over.
If **Set Up Robolobster…** measured both rollers on a cut strip, the scan allows for the difference by
itself. If not, it asks once on the roll: "Centre this frame, then press Return. The film has moved to
the second roller." Centre it as above; the frames the second roller carries, on this strip and the
later ones, follow what you set. A whole uncut roll is not asked.

**When something goes wrong,** the scan pauses and says what happened and what to do: the picture did
not move after an advance (a jam), the cable came out, the camera's exposure changed. Fix it, then
click **Resume**. Before the film moves again, the app asks you to confirm which frame is in the gate.

**If the app closes mid-roll,** it offers **Resume Roll** at the next start ("Roll_012 can be resumed
at frame 14.").

Each roll goes into `~/Pictures/Lobster Roll/<date>_<roll name>/`: the frames
(`<roll name>_F01`, `_F02` …), and nothing else at the top. Retaken frames' earlier takes are in
`superseded/`, the test picture in `liveview/`.

## Short strips and the leader

The film is held by two sets of rollers, 203 mm apart. Half-way along the strip it passes from the
first to the second, so for a moment both must hold it. A short strip cannot reach across.

- **Strips of 228 mm or more** run on their own. A 6-frame strip of 35 mm is exactly 228 mm.
- **Shorter strips need a leader** in front, so that strip plus leader is at least **215 mm** (est.,
  to be tuned on the bench). Between 215 and 228 mm the app warns that the hand-over has little margin.
  Under 215 mm it refuses to start, before the film moves.
- **Every usual 120 strip needs one:** 2 or 3 frames are 154 to 189 mm long.

**The leader** is scrap film base of the same width, or clear PET 0.1–0.13 mm thick.

1. Butt the leader against the leading end of the strip, edge to edge, without overlap.
2. Join them with **10 mm tabs of Kapton tape on the film edges**. The tape must not overhang the film
   edge.
3. Feed the strip in leader first.

The kit comes with a 70 mm leader. Set your leader's length in **Settings › Frame advance › Leader**;
the Roll scan asks for the length you actually spliced on ("How long is the leader you spliced on?").

> **Not tested yet:** a taped splice running through the rollers and the 35 mm entry adapter has not
> been tried on the hardware. Check the first strip closely.

## Converting

When a Roll scan ends, the roll opens in the **Convert** tab under its own name, and DumbConvert
analyses it as one roll, so its frames share the same colour. From here it is DumbConvert as usual:
pick the film, adjust, export. Every key and setting is in [details.md](details.md).

Frames from Manual mode go to Convert one at a time with **Open in Convert**. You can also drop a roll
folder from `~/Pictures/Lobster Roll` onto Convert later.

## Troubleshooting

**The camera does not connect, or macOS says it is in use.** macOS's Photos or Image Capture may have
claimed it. See [CAMERAS.md › macOS: when the camera is "in use"](CAMERAS.md#macos-when-the-camera-is-in-use).

**"The camera sent a JPEG or another non-RAW file."** Set the camera's image quality to RAW only (not
RAW + JPEG), then try again.

**The Robolobster is not found.** Check the cable and the port (at least 900 mA, no unpowered hub),
then click **Connect** again.

**"This Robolobster has not been set up yet."** Its firmware is not a release. Update it, then click
**Reconnect**.

**The scan says the picture did not move.** The film jammed or slipped. Look at the strip, free it,
then click **Resume**. The Robolobster has no sensors: only the camera can tell that the film stopped.

**Frames creep along the strip.** Run **Check Calibration…**; if the drift is more than you want,
run **Set Up Robolobster…**. For 120, check the Distance in Settings › Frame advance against your camera.

**"This strip is too short to cross between the rollers."** Splice on a leader: see
[Short strips and the leader](#short-strips-and-the-leader).

**The film will not move after Emergency Stop.** Click **Reset**.

**Still stuck? Send us a report.**

1. Turn on **Settings › About › Robolobster traffic** (a detailed device and camera log).
2. Do what went wrong again.
3. Click **Copy Diagnostics…** (Settings › About, or the Robolobster panel on the Capture page). It
   saves one zip with the logs, the versions, the Robolobster's firmware, the camera model and the
   last roll's state, and copies it, so you can paste it into an email. It never holds an image.

If the app hits an error it did not expect, it says "Something went wrong. Use Copy Diagnostics in
Settings › About and send the file to us." and keeps running.

The log itself is `lobster-roll.log` in `~/Library/Application Support/Lobster Roll/`.
