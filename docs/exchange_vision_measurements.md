# Load Lock Cam measurements for the sample exchange

Written 2026-12-18 by the endstation-7011 agent, at the end of the session that tested
`ll_rot` offset detection and made the first hole-2 insertion. It explains what the
camera code measures (`exchange/vision/llcam.py`, `exchange/vision_service.py`), what
was judged by looking at images directly, and what was inferred on top of the numbers.

## 1. What the camera code measures

Each Load Lock Cam frame is converted to grayscale and deskewed by a **fixed** 4.25°
rotation about (1150, 900) (`LLCamGeometry.deskew_deg`). Every measurement is then taken
in fixed pixel windows. The scale is 14.5 px/mm vertically and about -20 px/mm along
`ll_z`. All of it was calibrated on the 2026-12-17 hole-1 frames, so it only holds for
that camera position and exposure.

| Measurement | How it's found | Used for (2026-12-17/18) | How far to trust it |
|---|---|---|---|
| **Dock underside edge** (`edge_y`) | Strongest dark-to-bright step in the band x 1300-1500, y 760-960, sub-pixel | Base for deflection, rotation and the settle check | Noise about 0.1 px |
| **Dock deflection** | Edge height minus a baseline taken with the grabber parked at the same `ll_z`/`ll_rot` | Guards on approach, extraction and insertion; contact, friction plateau and seat ramp | Noise about 0.005 mm. Cannot tell bending from the dock turning within the `ll_rot` backlash (the dock did not settle back after the inserts) |
| **Camera check** (`camera_ok`, `camera_shift_px`) | A fixed chamber patch (x 820-960, y 950-1150), compared with the baseline as a vertical profile | Throws out every number if the camera or exposure changed (shift > 2 px or poor match) | Reliable for vertical shifts and exposure; **does not measure roll** (section 4). Never tripped this session |
| **Rotation** (`dy_px`) | Edge height against the rotation reference of this hole, grabber parked; converted to degrees with the face-A curve | All the sweeps, the offset estimate (about -0.43°), finding the backlash, the hole-2 edge tilt | Only after a same-side approach with the backlash taken up, and with a reference within 1 mm of this `ll_z`. About 2.2 px per degree of dock rotation |
| **Gripper state** | Horizontal position of the left prong (open about 1055-1057, closed about 1064-1069) | Confirming each of the operator's manual open and close actions | Agreed with the operator on all 6 actions |
| **Grabber height from image** | Top of the prong, against the motor read-back | Height-error guard | ±0.25 mm normally. Reads 0.6-0.7 mm low with a peg in the closed grip, and drops out near the seat |
| **Seated** (`rim_px`) | Width of the flange rim's bright band on the pin axis: about 15-17 px free, ≤8 seated | Stopping approaches and insertions | Matched the operator at both 30.00 seats; still provisional |
| **Pin out / released** | The lit pin and its tip gap below the dock | Progress of extraction and insertion; stopping at release | The release call was exact twice (0.89 mm gap). Pin-out reads erratically below about 19 mm |
| **Hole alignment** (`align`) | The dock's horizontal brightness profile matched against a template taught with the pin engaged | Checking `ll_z` was centred on each hole; showed the hole-1 template also fits hole 2 (to 6 µm) | Repeats to about 0.003 mm; untrusted beyond a few mm |
| **Dock over axis** | Brightness of the patch above the grabber axis | Sweep validity, clear-dock check | Reliable |
| **Settling** | Polls new frames until the readings agree across 3 frames, or 5 s pass unchanged | Every post-move reading | 1.3-5.7 s: the image lags the motor |

## 2. What was judged from the images directly

The agent looked at exactly **one frame** with its own image understanding: the
slot-view frame `20261218-010424-466_hole2_tentative_ll_z_manual.jpg`, taken after Ron
moved the axes by hand. From it, the agent identified:

- face A facing the camera with three slots;
- sample 1's copper flange in the left slot (hole 1);
- the middle and right slots empty;
- the open prongs below the middle slot, roughly centred. That was only good to about
  a millimetre, because the view is at an angle and no measurement in the code covers
  that view.

Every other statement about rotation, deflection, seating, gripper state or alignment
came from the numbers in section 1 and from the operator's reports. No other frame was
inspected.

## 3. Interpretations made on top of the numbers

These are readings of the numbers, not measurements, and are labelled as such in the
journal:

- **`ll_rot` backlash of about 1.2°.** The edge barely moved (0.12 px) on a 1.28°
  reversal.
- **The dock turns within that play** after long `ll_z` moves and insertion pushes. A
  parked "deflection" of +0.10 to +0.14 mm with nothing touching reproduced across
  runs.
- **Edge tilt along `ll_z`.** The whole hole-2 sweep read a constant +1.15 px higher
  than hole 1's. Because the dock is rigid, this is read as geometry, not rotation. The
  clean hole-2 insertion at the hole-1 angle supports that, but it isn't proven.

## 4. Camera pose: roll and zoom (added 2026-12-18)

`prepare()` rotates every frame by a fixed `deskew_deg` = 4.25°, and every window is
in fixed pixels. A camera that is bumped, re-aimed or re-zoomed therefore shifts every
reading. The original camera check only correlates a vertical profile of one chamber
patch, so it sees vertical shifts and exposure changes but not roll or zoom. Two
measurements now cover those (`llcam.camera_pose`, reported as `camera` in every
observation):

| Metric | Feature | Calibration | Limit |
|---|---|---|---|
| **Zoom** | Period of the three notches in the dock's lower face, one per hole pitch (12.60 mm), by autocorrelation of the horizontal gradient | 250.5 px (250.07-250.77 over 163 frames from 2026-12-17/18); 19.88 px/mm at the dock plane, against 19.96 configured. It does not change as the dock slides along `ll_z` | ±0.3 % |
| **Roll** | Slope of the dock's long underside line (about 450 px, 0.15-0.35 px rms), compared with the slope stored with the baseline of this pose, grabber parked only | Same pose repeats to 0.0004°; a synthetic roll of ±0.05-0.2° is read back to ±0.015° | ±0.05° |

Why these limits: the rotation reading is a vertical position about 500 px from the
static patch, so a roll δ moves it by about 500·δ px. At 0.1° that is about 0.9 px,
as big as the signal from 0.3-0.4° of dock rotation. A 0.3 % zoom change moves a
feature 250 px from the deskew centre by about 0.75 px.

The roll comparison needs the same pose and an unloaded dock: the underside slope
depends on `ll_rot` (about 0.1° over 3°) and changes when the grabber presses on the
dock. Baselines, templates and rotation references now store the slope and notch
period when taught. Those taught before 2026-12-18 have none, so the roll check
starts once they are re-taught.

When either is out of limits: `camera.ok` and `dock.camera_ok` are false, the
observation warns, the outcome dialog shows "CAMERA POSE CHANGED", and queue guards
stop.

Still not covered: **horizontal camera shift**. The bore rim is too faint to locate
sideways (gradient about 1 against about 8 for real edges), and the dock moves along
`ll_z`, so a sideways camera shift would read as a hole-alignment offset. A fixed
reference such as the open prong or the pin axis (both fixed to the chamber) could
cover it later.

### Overlay on the live Load Lock Cam

`vision/overlay.py` (`build_overlay`) runs the same measurements on a raw frame and
returns shapes in raw image coordinates (`llcam.to_raw`/`to_deskewed` convert,
checked to 0.05 px). The Sample Transfer panel draws them when its "Overlay" checkbox
is on, or through the panel action `set_loadlock_overlay`, at about 2 Hz in a worker
thread. It shows:

- every fixed window (dashed);
- the dock-band edge point and the fitted underside line (roll);
- the baseline edge of this pose, at its stored slope;
- the rotation reference of this hole;
- the prong position;
- a readings box with zoom, roll against the baseline, deflection, rotation, gripper,
  seated/released and trusted hole alignments. The box turns red when the camera pose
  has changed.

## 5. What the camera cannot see

- **Peg tilt along the camera's line of sight.** Rotation is inferred from the edge
  height only.
- **The arm's path above the dock.**
- **The operator's other camera views.**

That is why the operator's confirmations (prongs in place, gripper closed/open, the
hole-2 alignment by eye) are recorded in the journal next to each camera reading.
