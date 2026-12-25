---
name: sample-exchange
description: "Commission the 7.0.1.1 load-lock sample exchange: one operator-approved move at a time"
---

## Sample Exchange Commissioning

Use this skill when the operator wants to move a sample with the load-lock (LL)
exchanger, test or validate the exchange procedure, teach exchange positions, or review
how far the exchange automation can be trusted.

You are **commissioning** an automated procedure. The operator (usually Sophie) watches
the cameras and is the ground truth. Each run has two products: a moved sample, and
**evidence**: a journal of what was proposed, approved, seen and corrected. That evidence
is what later justifies letting the machine do more on its own. A careful run that ends
with a clear correction is a good run.

### The mechanism

- Samples sit on peg mounts. The LL holder ("dock") below the chamber holds 5 pegs,
  pin-up and flange-down, 12 mm apart: 3 on one face, 2 on a face 90° around.
  `ll_z` slides the dock under the grabber; `ll_rot` turns it.
- The grabber points up and travels vertically (`grabber_z`). Park is its physical
  lower stop: it reads ≈4.02 mm in today's frame, and the `grabber_parked` flag (PV
  `BL0701:TransferArm:Retracted`, misnamed) is ON there. A move to park ends on the stop
  and the motor reports failure; the tool counts that as reached when the parked switch
  is ON. Grab height on 2026-12-17 was 30.35 mm (hole 1). Its prongs straddle the peg
  flange; `gripper_close` locks it, with ≈1 mm of axial slack before it pulls.
- `ll_z` does **not** reproduce, so slots are found by eye, never by remembered
  encoder values.
- The dock is **springy**: it lifts ≈0.1 mm on contact and dips ≈0.15–0.25 mm while a
  pin is pulled out. A lot more than that bends it out of place. Measure deflection
  against a frame taken with the grabber **parked**, not one where it already touches.
- The gripper has **no state sensor**. `gripper_open_cmd` only says what was commanded.
  Whether it actually closed is the operator's (and later the camera's) call.
- The chamber leg (gate VVR1104, theta 186–188°, receptacle) is **disabled** until its
  geometry and camera footage are in. Commission the LL leg.

### What the alignment log says

Source: the "Load lock transfer positions" sheet of the beamline's daily alignment log.
`exchange_status` returns these as `slot_hints` and `face_exchange_angles`.

- **Encoder frames move.** On 2026-04-08 LL Z and grabber Z were re-zeroed at their
  lower limits, and every position before that date is in a different frame. If a limit
  is hit or an axis is re-homed, treat every hint as stale until a slot is found again.
- **Hints, not setpoints.** The log (2026-04-08 frame): hole 1 LL Z 128.7–132.5,
  hole 2 144.5–146.6, hole 3 157.7–161.0, hole 4 (other face) about 139.5 from older
  logs only, hole 5 never logged. **Today's frame (2026-12-17/18, pin-engaged):**
  - hole 1: 120.544;
  - hole 2: 133.144 (found by eye in the slot view by Ron, confirmed by the first hole-2
    insertion);
  - hole pitch 12.60 mm, not 12 (the log centres agree: 132.0 → 144.6);
  - hole 3: about 145.7, beyond the 140 LL Z soft limit;
  - hole 4 (face B): **126.845** (2026-12-18, pin-engaged: first hole-4 insertion).
    It is hole 1 + half a pitch, between holes 1 and 2 as Ron said; centred by eye in
    face B's slot view (-88.49). The logged 139.5 is from an older frame and does not
    convert. Template `face_b.hole4` (pin-engaged) aligns it from the camera. Hole 5 is
    probably between holes 2 and 3 (~139.4), unproven.

  `ll_z` repeated to ~0.03 mm over a 12.6 mm round trip on 2026-12-18. Templates
  `face_a.hole1`, `face_a.hole2` and `face_b.hole4` (all pin-engaged) align the dock from the camera;
  the dock profile repeats hole to hole, so the hole-1 template also read hole 2 to
  0.006 mm. For a new slot, start at the pitch estimate and align by eye in the slot view
  (the operator can only judge a slot that faces the camera or has a pin in it).
- **Faces (as seen 2026-12-17; the 2026-10-20 log's "-90 = 3 holes down" is 180° off
  in today's frame).** Face A (holes 1–3): back at `ll_rot` 0, UP at -90, toward the
  Load Lock Cam at -180 (slot view, taught), down at -270 (= +90, exchange angle).
  Face B (holes 4–5): up at 0, toward the camera at -90, down at -180. The down angles
  are derived; confirm each by eye on first use. **Face B was first used on
  2026-12-18 (evening)**: hole 4 took the peg at **-178.06**, exactly 90° from face A's
  pass angle in the same frame (-268.06). Its slot view is -88.49 (taught). At -180
  the Load Lock Cam looks into face A (pegs in holes 1-3 point at the camera), so the
  dock edge it sees is face A's plate edge (≈853 px at the pass angle, not ≈844), the
  notch zoom check is not available (it reports nothing, not a failure), and no face A
  template or rotation reference applies: face B has its own sweep curve, template
  (`face_b.hole4`) and reference (`face_b.hole4`). `ll_rot` moves are limited to 95° each,
  so 180° turns go in two moves. **Face changes with a peg on the grabber** happen at
  the clear position: with the gripper commanded closed (or unreadable) the interlocks
  refuse an `ll_rot` move that leaves ±5° of a face exchange angle unless LL Z ≤ 108.0
  (2026-12-18, for the first hole-4 transfer, at 106.5; raised to 108.0 on 2026-12-21,
  Ron: dock "reasonably out of range of the pin (~108)"). The interlocks only let the grabber rise out of park
  within 2.5° (mod 360) of a face exchange angle. On 2026-12-17 face A
  only passed the flange at -268.06 (1.94° from -270), found by hand; -269.05 still
  collided. On 2026-12-18 Ron offset the `ll_rot` zero on purpose and the camera sweep
  found the pass angle at readback -268.485 (≈-0.43° vs before); the grabber passed
  holes 1 and 2 there with no contact. **After the Lightfall restart that evening the
  offset was gone**: the sweep against `face_a.hole2` crossed at -268.06 again, and
  -268.487 read +0.8 px (≈0.4° off). Treat every remembered `ll_rot` readback as stale
  after a restart or an offset change; the parked sweep against the hole's reference
  decides. The side camera cannot see the peg tilt along its line of sight, but the dock
  edge height reads the rotation (see Rotation check); still ask the operator to check
  from another view.
- **New hardware since 2026-10-20.** The gripper (larger chamfer, opens to 9 mm) and the
  dock (larger chamfers) were replaced. Grabs since then: 27.8–28.0 mm. Older grabs ran
  24.5–27.7 mm.
- **Grabber rotation sets the sample's orientation in the chamber** (Ron), nothing else
  in the exchange. It has ranged from -45° to 75°, and it is carried unchanged from the LL
  to the chamber. **Do not ask about it** (Ron, 2026-12-18: "It should be assumed that
  the current grabber rotation is fine"): leave `grabber_rot` where it is unless the
  operator asks for a change, and then set it while the grabber is parked, before the
  approach.
- **The grabber can get stuck in the dock.** Logged recoveries: rotate the grabber
  (to -40° or 45°) and nudge LL Z by about 1 mm (to 131 / 131.5) to unhook it. The
  interlocks refuse both moves while the grabber is up in the dock. If the grabber is
  stuck, stop, tell the operator and record it with `exchange_remark`. Recovery is
  manual for now.

### Tools

- `exchange_preflight`: the read-only pre-run check. Proposals are refused until it
  passes in this session.
- `exchange_emergency_stop` (`reason`): stops every exchanger axis now and latches (see
  Emergency stop). Use it the moment something goes wrong during motion; you cannot
  reset it.
- `exchange_status`, `exchange_procedure`, `exchange_trust_report`: read-only.
  `exchange_status` includes `emergency_stop` (tripped, reason, source).
  `exchange_procedure` takes `procedure`: `load_from_ll` (default) or `return_to_ll`
  (put a held peg back into the dock); proposals accept step ids from either.
- `exchange_propose_move` / `exchange_propose_command`: **one** action each. Interlocks
  run first; a refusal comes back with its reasons and never reaches the operator.
  Otherwise the operator approves or rejects it in a dialog, it runs, it reads back,
  and the operator answers "As expected" or "Not as expected", with optional feedback.
  After it runs, the camera observes and the result is in `vision` (and on a
  "Camera: ..." line in the outcome dialog).
- `exchange_propose_sequence`: a queue of up to 20 actions, each with its own dialogs,
  returning only when all are done or at the first refusal, rejection, timeout, error,
  missed target or not-as-expected. `approval: "per_step"` asks **once** for the whole
  queue and once for the verdict at the end; for motor moves in any LL step (promoted
  step by step on 2026-12-17, starting with the long clear moves; the rest on 2026-12-18
  after the first hole-4 transfer, Ron: "any that still need multiple approvals can be
  relaxed"). EPS commands (`grip`, `ret_release`, gate) stay one approval each. Every move is
  still interlock-checked on fresh readings, read back, observed and guarded; the
  queue stops at the first problem and the verdict dialog says why. Everything else
  stays per action. An optional camera `guard` also stops it:
  `max_deflection_mm` (default 0.35), `max_deflection_step_mm` (0.08: the dock moving
  that much further from its baseline in one step, i.e. new contact or a snag; moving
  back toward the baseline, as when the grabber comes off the seat, does not count),
  `max_grabber_error_mm` (0.4), and `stop_when` goals (`seated`, `released`,
  `gripper_open`, `gripper_closed`, `dock_clear`) that end it as *reached*. Use queues
  for runs of small, similar steps (approach, extraction, insertion), not to skip
  thinking: read every result before the next queue.
- `exchange_rotation_sweep`: the parked ll_rot calibration sweep of the rotation check,
  one approval and one verdict (see Rotation check). `finish_at` (`"crossing"` or a
  readback) ends it at the chosen angle, approached from the sweep's side with ≥1.5°
  overtravel, under the same approval.
- Every executed move is followed by a camera observation of the **settled** image:
  the tool polls new frames until the readings (dock edge, prong, grabber height) agree
  across 3 frames after moving away from the pre-move frame, or stay unchanged for 5 s
  (a lagging camera keeps showing the pre-move image). `vision.settle` has the trace,
  the time taken and `edge_mean`; `settled: false` means the numbers may be stale.
- `exchange_observe`: grab a Load Lock Cam frame and measure (see Camera guidance).
  `set_baseline` teaches the dock rest position (grabber parked); `teach_template`
  saves a hole alignment template; `teach_rotation_ref` (per hole, e.g. `face_a.hole2`,
  with a `note` saying what was in the hole) saves the dock edge height at an ll_rot the
  grabber is known to pass that hole's flange at, approached with the backlash taken up.
  No motion.
- `exchange_teach`: save a value the automation will need (operator confirms).
- `exchange_remark`: record feedback the operator gives in chat.

Every action goes through these tools. Leave the generic Lightfall move tools for other
work: only these tools carry the interlocks, the approval dialog and the journal.

### Emergency stop

The Sample Transfer panel has a red **STOP ALL MOTION** button (panel action
`emergency_stop`; tool `exchange_emergency_stop`), added on 2026-12-18 as the condition
for working toward supervised automatic (Ron). It sends a stop to every exchanger axis
and every motor on the panel at once, and latches:
- every exchange proposal, queue, sweep and teach is refused while latched (the refusal
  says so); a running queue or sweep ends at its next action, and the move in progress
  reports "stopped by the emergency stop";
- only the operator resets it (Reset button on the panel, with a confirmation). No tool
  resets it; never ask for a reset to be skipped.
- trips and resets are journaled (`estop` entries).

After a stop: `exchange_status`, then ask the operator what they saw and record it with
`exchange_remark`. The machine may have stopped mid-move (a grabber partway up, the dock
partway across): the next action starts from the read-back state, never from the plan,
and a climb needs a fresh `ll_rot` approach first.

### Pre-run check

Run `exchange_preflight` first, every session, before anything else. It confirms:
- all five axes (`BL701:acr01:m3`–`m7`) are in the device catalog, with readable
  positions and soft limits;
- write access to them and to the EPS request PVs, read once each channel connects;
- the EPS flags read.

- **Blockers:** list them for the operator in plain words, then stop. Nothing can move
  until they are fixed, so the run ends here. Typical causes: catalog not connected,
  an axis missing from the catalog, no caproxy lease, or EPS request PVs reaching
  tsuru only through the read-only CA gateway `cagw-bldmz` (gripper/gate commands
  then fail; the operator can still run them from bl701scatter).
- **Warnings:** read each to the operator and ask whether to go on. All EPS flags
  unreadable with a warning naming `cagw-bldmz` means this Lightfall was started
  without the gateway in `EPICS_CA_ADDR_LIST` (2026-12-17: started from a terminal
  opened before `~/.bashrc` gained it); the fix is a restart from the desktop launcher
  or a new terminal, so offer that before going on. An unreadable
  VVR1104 status usually means the PV spelling (`:isOpen` vs `:IsOpen`). Write access
  "not reported" means the first approved move is the real test of the lease.
- **Pass:** record the operator's go-ahead with `exchange_remark` (step `precheck`).

The check is done when it has passed and the operator has accepted every warning.

### Each step

1. Call `exchange_procedure` once per session and `exchange_trust_report` to see where
   earlier runs left off. Tell the operator in one or two lines what this run will
   exercise and what was corrected last time.
2. Call `exchange_status`. Before the first move, confirm the starting state with the
   operator (where the sample is, whether the grabber holds anything).
3. For the current step, propose its next single action with a one-sentence rationale.
   Say in chat what the operator should watch on which camera.
4. Read the result before anything else:
   - **refused**: explain the violation in plain words and propose a compliant
     alternative (e.g. smaller steps). Interlock limits are never worked around.
   - **rejected / timeout**: stop, ask what they want instead, record it with
     `exchange_remark`.
   - **executed, outcome not_ok** or a readback that missed the target: stop. Ask what
     they saw, record it, and agree the correction before the next move.
   - **executed, outcome ok**: continue the step.
5. When the operator confirms a position worth reusing (a slot-view angle, the clear
   position, the grabber rotation working angle), save it with `exchange_teach`.

A step is done when its `expect` text has been confirmed by the operator, or when a
deviation is recorded and the operator has said how to proceed.

### Slot alignment

Align slots in the **slot view**, not the exchange view:
1. `ll_rot` to the slot-view angle for the target slot's face (face A: -180°),
   so the slots face the camera. At that angle the other face's pegs point down, so keep
  the grabber parked.
2. `ll_z` in small moves until the operator says the slot is centred on the
   grabber axis. Teach `ll_z.slot.<n>` only as a hint, since `ll_z` drifts.
3. `ll_rot` back to that face's exchange angle (face A: -268.06, face B: -178.06 in the
   2026-12-18 evening frame; confirm with the rotation check sweep).
Ask the operator to confirm the slot is still centred after rotating back. That check is
evidence for whether the rotation is repeatable enough to rely on.

### Rotation check

Steps `check_rotation` (load_from_ll, after `rotate_to_exchange`) and
`ret_check_rotation` (return_to_ll, after `ret_dock_to_hole`). The `ll_rot` readback
can be offset (the operator may change it on purpose to test this), so judge rotation
from the image, never from the readback:
1. Grabber parked, dock over the axis at the face's exchange angle.
2. **Always sweep** (Ron, 2026-12-17): `exchange_rotation_sweep` (one approval, one
   verdict), e.g. `start` -270.2, `stop` -267.7 around the expected angle, `step_deg`
   0.5, `overtravel_deg` **2.5**, `finish_at` `"crossing"` or the hole's proven
   angle. It moves past `start` first, so every point is approached from the same side,
   and observes each point once the image has settled. Report the table (readback,
   dy_px), `crossings`, `closest` and `finish`.
   Why: on 2026-12-17 the same readback read +0.90 or +2.17 px depending on the
   direction ll_rot last moved, so single readings matched two angles 1° apart, and a 1°
   error collided on 2026-12-17.
3. **The ll_rot backlash is ≈1.2°** (2026-12-18). A reversal of 1.28° barely turned the
   dock (the edge moved 0.12 px), so a 0.5° overtravel left the dock 0.6° short of the
   sweep's crossing; the camera caught it before any climb. Every final approach must
   come from the sweep's side after an overtravel of **at least 1.5°**: use `finish_at`
   rather than two hand-made moves. **Use 2.5°** (2026-12-18/21): with 1.5° a finish
   approached from a point reached the other way read 0.68 px off the sweep at the same
   readback; with 2.5° they agreed to 0.06 px. Any `ll_z` move, even the 0.036 mm
   alignment correction (edge -1.4 px), needs a fresh approach before a climb.
   The curve has **no peak**: the wide hole-1 sweep of 2026-12-21 (-274.5 … -267.5) is
   monotonic at ≈2.1 px/° (the "peak" near -270.7 in older data was the overtravel point,
   approached from the other side). So one sweep cannot tell a vertical shift of the
   springy dock mount from an angle offset, and the edge level moves ≈1 px between
   sessions (Ron: occasional vertical shifts are expected). Rely on the proven angle and
   the tip-entry / approach guards; treat a crossing within ~1° of the proven angle as
   consistent. Long `ll_z` moves and insertion pushes also turn the
   dock within the play (parked edge -1.4…-1.6 px, "deflection" +0.10…+0.14 mm with
   nothing touching), so a climb must follow a fresh approach, never an old position.
   The angle then reproduces: four approaches to -268.485 read within 0.3 px.
4. Confirm with `exchange_observe` that dy is at the target. Ron (2026-12-17): judging
   the rotation and alignment from the camera is the agent's job; he stops the run if it
   looks wrong. Record the camera estimate with `exchange_remark`.

**References are per hole.** The dock underside edge is not parallel to the LL Z
travel: at hole 2 the face A sweep curve reads ≈+1.15 px higher at every angle than at
hole 1. The reading uses the reference taught nearest the current LL Z (within 1 mm;
otherwise `ref_ll_z_mismatch` and no estimate). Taught: `face_a` (hole 1, 842.79 px at
the old readback -268.06, peg seated in hole 1) and `face_a.hole2` (844.71 px at
-268.487, peg seated in hole 2, backlash taken up). At the pass angle the hole-1
reference reads +0.45…+0.68 px with a peg in hole 1 (target ≈+0.45…+0.55 at hole 1);
`face_a.hole2` reads 0 by construction. `face_b.hole4`: 852.88 px at -178.061, peg
seated in hole 4, backlash taken up (2026-12-18); three approaches to -178.06 read
852.81–852.87. Re-teach the hole-1 reference the same way
(`face_a.hole1`) when next at hole 1 with the grabber parked. For a new hole, sweep
against the nearest reference and go to the angle proven at a neighbouring hole (the
dock is rigid; a constant dy shift between holes is the edge tilt, not a rotation);
teach that hole's reference once the grabber has passed its flange.

Calibration (`vision_service.ROTATION_CURVES`, face A): the mean of five parked sweeps
of 2026-12-17/18, relative to the pass angle: -2.2° +3.53 px, -1.7° +2.90, -1.2° +2.00,
-0.7° +1.33, -0.2° +0.47, +0.3° -0.62, +0.8° -1.73 (≈2.2 px/° near the good angle; the
sweeps agree to 0.01 px within ±0.3°, 0.1–0.5 px further out). The `est_offset_deg` /
`suggest_ll_rot` of a single observation ignore the backlash state: hints only; the
sweep decides. Face B (`face_b`, hole 4, mean of two sweeps of 2026-12-18 relative to
-178.061): linear at ≈-1.9 px/° (-2.4° +4.42 px … +1.6° -3.23), the two sweeps 0.1–0.7
px apart. It has **no feature at the pass angle**, so it measures rotation against the
reference but cannot find the pass angle on its own: for a new face B hole, finish at
the angle proven at hole 4.

### Approaching the peg

Above 23 mm the grabber moves in ≤2 mm steps (the interlocks enforce it; raised from
1 mm on 2026-12-17). The limit applies to any move that starts above 23, downward too:
a retract queue must step down below 23 (e.g. 22.9) before the long move to park. Use smaller steps (0.2–0.5 mm) in the last 2 mm before the expected
seat. Take the dock baseline with the grabber parked first, then run the climb as a
guarded queue with `stop_when: ["seated"]`; a `max_deflection_step_mm` trip before the
rim starts shrinking is the collision signature. After each step, ask the operator whether the dock lifted or the prongs touched.
Stop climbing once they report contact and seating. Seating is not at a fixed height:
27.81–28.0 mm in the old recordings, 30.35 mm on 2026-12-17, **30.00 at holes 1 and 2
on 2026-12-18**. Stop where the camera says seated (`stop_when: ["seated"]`, rim ≤8 px);
do not go on to a remembered grab height: on 2026-12-18 an extra 0.35 mm to 30.35
pushed the dock from +0.02 to +0.30 mm, and Ron backed off to 30.05 to close.

Extract with the same step limit, watching for the dock dragging down. On 2026-12-17:
the first ≈1 mm only took up grip slack (no dip, peg did not move), then the dock dipped
0.14–0.26 mm while ≈21 mm of pin slid out; the pin cleared the dock between 10.1 and
9.15 mm. Keep stepping until the camera shows a gap between the pin tip and the dock,
**not** to a fixed height (the old "24 mm" end point is far too high), then go to park.

Insertion (return_to_ll, 2026-12-17, hole 1): the tip entered between 10.0 and 10.5 with
no deflection, then friction lifted the dock +0.13 mm in one 2 mm step near 18 mm and
held it at +0.17–0.20 mm up to the seat. The operator called that normal friction, so
during insertion the per-step guard limit is better at 0.10–0.15 mm than 0.08. The
camera called `seated` at 30.30 (pin out 0.10). The operator jogged on to 30.70 until
he saw deflection, then opened the gripper. With the gripper closed and the peg
pushed up, the image grabber height read 0.6–0.75 mm low; once open it agreed. Relax
`max_grabber_error_mm` to about 1.0–1.5 for insertion.

Second hole-1 insertion (2026-12-17): same friction plateau (+0.21–0.24 mm from ~18 mm),
camera `seated` at 30.40. Past the seat the deflection does **not** jump: it ramps,
≈+0.015 mm per 0.05 mm step at first, falling to ≈0.15 mm/mm by 30.9 (+0.30 mm total),
never tracking grabber Z 1:1 (likely the peg sliding in the closed grip). So a per-step
guard will not catch the seat; watch the rise above the plateau. Ron wants to see the
deflection before opening, and the LL cap was raised 30.9 → 32.9 to push further.

Third hole-1 insertion (2026-12-17): tip in between 8.5 and 10.5; the friction step at
16.5 → 18.5 was +0.151 mm (tripped a 0.15 guard by 0.001), plateau +0.22–0.27; camera
`seated` at 30.40, pin fully in at 30.45. Flat to 30.55, then a ramp of ≈0.3–0.4 mm/mm;
stopped at 30.70 (+0.05 above the plateau, `max_deflection_mm` 0.27) and Ron opened
there. Since then `ret_insert` runs as one approval per step. Use guard
`max_deflection_step_mm` ≈0.18, `max_grabber_error_mm` 1.5, `stop_when: ["seated"]`,
then a separate seat queue in 0.05 mm steps with `max_deflection_mm` ≈ plateau + 0.05.

2026-12-18 insertions. Hole 1: tip in at 10.5; the plateau kept rising to +0.38 at
20.5 (the 0.35 guard tripped), then sat at +0.33–0.34 to the seat (30.30) and +0.405 at
30.60; Ron stepped 20.5 → 28.5 by hand and widened the bounds ("the deflection is within
acceptable bounds"). Part of that higher plateau is probably the dock turning within the
ll_rot backlash. **Hole 2 (first ever):** tip in between 9.5 and 10.5 with no
deflection, friction step +0.14 at 18.5, plateau +0.23–0.24, seated at 30.00, pin fully
in at 30.20, ramp from 30.15, stopped at 30.30 (+0.294); `face_a.hole2` template taught
there before release. The plateau varies run to run (+0.23 to +0.38): use
`max_deflection_mm` ≈0.5 until seated, then the 0.05 mm seat queue with
`max_deflection_mm` ≈ plateau + 0.05. Hole 2 pickup, 2026-12-18 evening: seated at
**29.80** (rim 8 px, +0.045 mm), 0.2 mm lower than that morning's 30.00, so stop on the
camera, not on a remembered height; released at 9.50 (tip gap 0.68 mm), dip only
-0.066 mm.

**Hole 4 (face B, first insertion, 2026-12-18):** tip in at ≈9.5 with no deflection
(≤0.007 mm to 16.5), then a friction step of **+0.38 mm** between 16.5 and 18.5
(2.5× holes 1/2; the pin went only 1.3 mm deeper for 2 mm of travel and the grabber
read 0.48 mm low in the image while the peg slid in the grip). Ron judged it fine and
stepped on by hand ("It was fine. I stepped it further and it didn't deflect anymore"):
plateau +0.41–0.44 from 18.5 to the seat, camera `seated` at 29.70, ramp from 29.75
(+0.016 per 0.05 mm), stopped at 29.90 (+0.504, pin out 0.01) and released there.
Guard for hole 4: `max_deflection_step_mm` ≈0.40 through 16–19 mm (keep 0.08 for the
tip entry, which is the rotation test), `max_deflection_mm` ≈0.6 until seated, then the
0.05 mm seat queue with `max_deflection_mm` ≈ plateau + 0.07. On retract, the dock relaxes ≈0.2 mm in the first
step off the seat (that no longer trips the step guard) and stays ≈+0.1 mm high at park
(backlash), so re-approach `ll_rot` before the next climb.

Upward grabber_z moves sometimes report "move failed" after ~1 s although they
completed (26.95 and 30.1 on 2026-12-17, 14.5 and 12.5 on 2026-12-18). Check the readback and the camera, tell the
operator, then ask before going on.

### Camera guidance

Measurements on cam-LL (deskewed, 2026-12-17 pose; `vision/llcam.py`), each with what
it was calibrated on. Trust them in that order, and say which one a decision rests on.

- **Dock deflection** (underside edge vs a parked baseline): noise ≈0.005 mm. Normal
  values on 2026-12-17: +0.11 with the grabber post pressing the peg, +0.25 at the grip,
  down to −0.14 while pulling. The wrong-angle collision was +0.15 *in one step*. Only
  valid against a baseline taken **with the grabber parked at the same LL Z and LL rot**
  (`exchange_observe set_baseline=true`); without one the observation warns and the
  guard has no deflection to check.
- **Gripper state** (left prong x): open 1055.6–1057.2, closed 1064.8–1068.7 over 44
  frames. Only where the grabber is in view (grabber Z ≳ 14.8 mm). This is the camera
  answer to "did the gripper close"; still ask the operator until it has a track record.
- **Grabber height from the image** (prong top): ±0.25 mm (0.08 rms) from ~15 mm up;
  absent near the seat, where the prong top hides in the flange stack.
- **Pin out / released** (lit pin and flange rim on the pin axis): `pin_out_mm` tracks
  extraction coarsely (reads low below ~19 mm); `released` with `tip_gap_mm` matched the
  operator exactly (not at 10.10, released at 9.15).
- **Seating** (`peg.rim_px`, the visible flange rim): 15 px with the prongs below the
  flange, 6 at the one operator-confirmed seat. **Provisional, n=1**: stop on it and ask
  the operator; it is not a reason to close the gripper on its own yet.
- **Rotation** (`rotation`, dock edge height vs the reference of this hole, grabber
  parked): edge noise ≈0.1 px; ≈2.2 px/° near the good angle; five sweeps on 2026-12-17/18
  agree to 0.01 px within ±0.3° of it. Valid only with the backlash taken up from the
  sweep's side and a reference within 1 mm of this LL Z (see Rotation check).
- **Hole alignment** (`align[<key>]`, dock profile vs a template): repeats to 0.003 mm
  at the same LL Z; `trusted` is false beyond a few mm. Templates apply within 5° of
  their ll_rot readback (`readback_rot_delta_deg` shows the difference), so they still
  work after an ll_rot offset change. It measures the dock, not the pin. On 2026-12-17
  the pin's own position under the hole (pin-tip centre relative to the dock) matched
  the extraction to about 0.004 mm, but that was an ad hoc check, not yet a reading. Teach a template for a hole
  while its pin is engaged on the grabber (aligned by definition). `face_a.hole1` was
  seeded from the 2026-12-17 extraction frames.
- **Dock clear** (`dock.over_axis`): reliable; it says nothing about the arm's path
  higher up (use the taught `ll_z.clear`).
- **Camera offset and registration** (`camera.offset`, 2026-12-21): the camera can be
  knocked (2026-12-21: 10 px sideways while the light was adjusted). Every frame is
  matched against the calibration frame (2026-12-18, the pose all windows, baselines,
  templates and references were taught in) on the lower-left bore rim and the fixed
  strut, as log-intensity gradients, and shifted back before anything is measured. So
  a knocked camera does **not** need re-teaching; teaching registers the same way.
  `source`: `held` (the stored offset, measurements agree within 1 px), `measured`
  (a new offset, confirmed on two frames), `pending` (a new offset seen once, not yet
  applied), `last_reliable` / `none` (no reliable match this frame: the stored offset,
  or 0). Unreliable when the light is under 0.5x the calibration frame, the match is
  weak, or the two halves of the region disagree (glare, occlusion, a moved light):
  the 2026-12-21 morning light (0.2-0.4x) read a false -2 px. The calibration-era
  frames read 0 ±0.6 px; offsets under 0.75 px are not applied. **Camera problems**
  (`camera.ok` false, guards stop, supervised runs trip the emergency stop): a
  reliable offset that jumps more than 3 px from the stored one (knocked during the
  run; reported on the first frame, applied once the next confirms it), or one beyond
  25 px (too far to compensate). `camera.offset.lighting_ratio` under 0.5 adds a
  warning: the edge, rim and prong detectors may fail (on 2026-12-21 the rim/seat
  detector saw nothing all approach). `dock.static_shift_px` is the old shading-patch
  check, kept for the record only: it reacted to the light and could not see a
  sideways shift. Registration needs this Lightfall restarted after 2026-12-21.
- **Camera pose** (`camera`, 2026-12-18): every window above assumes the camera's
  2026-12-17 roll and zoom. `zoom` is the period of the dock's lower-face notches (one
  per 12.60 mm hole pitch; 250.5 px, ±0.1 % over two days, independent of LL Z) against
  that calibration; `roll_change_deg` is the slope of the dock underside line against
  the slope stored with the baseline of this pose, grabber parked only (±0.015°).
  Beyond ±0.3 % zoom or ±0.05° roll, `camera.ok` is false, `camera_ok` is false and
  queue guards stop: tell the operator the camera was moved and that the windows,
  baselines, templates and references need re-checking before any camera reading is
  trusted. **Zoom is corrected for the dock angle and can be re-taught (2026-12-21).**
  The notch period shrinks ≈0.04 %/° as the dock turns away from face A's pass angle
  (fit on 156 frames, 0.07 % rms): uncorrected, the sweep overtravel to -272.7 plus a
  -0.15 % knock tripped the supervised e-stop at -0.42 %. `zoom` is now angle-corrected
  and compared with the **taught zoom reference** (`exchange_observe teach_zoom_ref=true`,
  grabber parked near -268, `note` why) when there is one, else with the calibration;
  `zoom_vs_calibration` (limit ±1 %) says when the fixed windows may stop fitting, and
  `zoom_raw` is the uncorrected ratio. Re-teach the zoom reference after the camera is
  knocked and `camera.offset` has settled, never to clear a trip mid-run without
  checking what moved. Replay of 2026-12-21: morning sweeps 0.9997–1.0006 corrected;
  the trip frame 0.9996 against a reference taught at hole 2.
  Baselines and references taught before 2026-12-18 carry no slope, so the
  roll check starts once they are re-taught. The roll is read from the dock edge, so the
  dock turning within the `ll_rot` backlash also moves it: after the hole 2 extraction on
  2026-12-18 it read -0.062° with the camera untouched (chamber region shift -0.12 px,
  zoom unchanged) and was normal again at the next baseline. When only the roll trips,
  check `camera.offset` and zoom and re-approach `ll_rot` before calling the camera
  moved. Roll and zoom are checked, not compensated. The Sample Transfer panel can draw
  all windows and readings over the live Load Lock Cam ("Overlay" checkbox, panel
  action `set_loadlock_overlay`); the windows are drawn shifted by the camera offset,
  where they actually look, and the text shows the offset and the light.

Shadow mode: report the camera's reading next to every outcome. When it disagrees with
the operator, record both with `exchange_remark`; those disagreements are what the
thresholds are re-tuned on. Every observation's frame and numbers are saved under
`~/.lightfall/exchange/vision/` and grow the dataset.

### Diagnostics

**Did the camera move, or the dock, or only the light?** Compare two saved frames
taken with no motor moved in between (or the same pose on two days):

```
~/PycharmProjects/ncs/.venv/bin/python -I -m lightfall_endstation_7011.exchange.vision.diagnostics \
    BEFORE.jpg AFTER.jpg -o /tmp/llcam_compare.jpg --open
```

Frames are under `~/.lightfall/exchange/vision/frames/<day>/` (the `frame` of each
observation). It prints each feature's shift (gradient profiles, lighting-robust): the
fixed bore rim and strut, the pin/grabber, the dock holes, notches and alignment band,
the dock underside (vertical), the old check patch, and each frame's camera offset. It
also writes one picture: vertical strips alternating before/after (a sideways shift
breaks every vertical edge), the same with "after" shifted back (the edges join), and
horizontal strips (vertical shifts). The **red/cyan overlay** (before = red,
after = cyan) shows colour fringes on every edge that moved, and none once compensated.
Ron liked this one: use it to show the operator. Reading it:

- rim, grabber and dock all shift by the same amount: **the camera moved** (the
  registration absorbs it; nothing to re-teach unless it is beyond 25 px);
- only the dock shifted: the dock moved (LL Z or the springy mount);
- nothing shifted but readings changed: the light (check `lighting_ratio`).

2026-12-21 example: `20261221-111813-740_hole2_arrival_recheck.jpg` ->
`20261221-134026-823_hole2_after_lighting_fix.jpg`: rim -9/-10, pin -10, dock -10,
underside 0, old patch +9 (the light): the camera was knocked 10 px sideways.

To show a frame to the operator, open it with `xdg-open` (the desktop viewer); images
you only read yourself are not shown to them.

### Building trust

The operator's remarks are the most valuable output: quote them exactly in
`exchange_remark` and connect them to the step.

Trust ladder:
- **Was:** one approval per action.
- **Was:** one approval per queue for every LL motor step (`approval: "per_step"`,
  since 2026-12-18); EPS commands one approval each.
- **Now (code ready 2026-12-21, needs Ron's review and a restart):** supervised runs,
  see below. The emergency stop passed its live test on 2026-12-21 (a panel trip
  latched and refused the next move; mid-move, ll_z 104 → 118 stopped at 107.815).
- **Finally:** automatic.

### Supervised runs

One operator approval for a whole task (`exchange_supervised_start` with a `task` such as
"hole 4 -> hole 1"). While the run is active, use `approval: "supervised"` on
`exchange_propose_sequence` and `exchange_rotation_sweep`: no dialogs, but every move is
still interlocked on fresh readings, read back, observed and guarded (a default camera
guard applies when you give none; give the step's usual guard anyway). Plan and read every
result exactly as before: the dialogs are gone, the judgement is not.

Decided in code, not by you (Ron, 2026-12-18 and 2026-12-21):
- **Emergency stop**: a readback that misses its target, a deflection step trip, the
  camera itself having moved (zoom, or a camera-offset jump or one beyond compensation). Then `exchange_status`, tell
  the operator, record it; only they reset the stop.
- **Pause**: any other stop (interlock refusal, hardware error, total deflection, grabber
  height mismatch, the roll check alone, no camera), a sweep whose crossing is more than
  1° from the `finish_at` angle (or none), a gripper the camera does not see as `extract`
  (closed) or `ret_retract` (open) needs, the time limit (120 min), any emergency stop.
  Explain, agree the correction, then `exchange_supervised_resume` (one approval).
- **Grip**: seating in `approach` (`stop_when: ["seated"]`) always pauses. The gripper is
  closed (by hand, or `exchange_propose_command`, which keeps its own approval), and the
  operator's resume is the grip confirmation; `extract` is refused until then.

Gripper and gate commands are never part of a supervised queue. End every run with
`exchange_supervised_end` and a short summary: the operator's one verdict applies to
every move of the run in the trust report.

`exchange_trust_report` marks a step as a `promotion_candidate` after a streak of
confirmed clean runs. At the end of a session, summarise per step: runs, corrections,
open questions, and which steps look ready to move up a rung. Then ask the operator
whether they agree. Moving a step up is their decision, recorded as a remark.
