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
- The grabber points up and travels vertically (`grabber_z`; park reads ≈1.6 mm, grab
  height ≈27.8–28.0 mm). Its prongs straddle the peg flange; `gripper_close` locks it.
- `ll_z` does **not** reproduce, so slots are found by eye, never by remembered
  encoder values.
- The dock is **springy**: it lifts ≈0.1 mm on contact and dips ≈0.2 mm while a pin is
  pulled out. A lot more than that bends it out of place.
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
- **Hints, not setpoints.** Since 2026-04-08:
  - hole 1: LL Z 128.7–132.5;
  - hole 2: 144.5–146.6;
  - hole 3: 157.7–161.0;
  - hole 4 (other face): about 139.5, from older logs only;
  - hole 5: never logged.

  Start the search at the hint and align by eye in the slot view.
- **Faces.** Holes 1–3 point down at `ll_rot` -90 ("had to reset -86 to -90deg for the
  3 holes down position"). The 2-hole face is 90° around, about 0. Confirm it and teach
  it before use.
- **New hardware since 2026-10-20.** The gripper (larger chamfer, opens to 9 mm) and the
  dock (larger chamfers) were replaced. Grabs since then: 27.8–28.0 mm. Older grabs ran
  24.5–27.7 mm.
- **Grabber rotation sets the sample's orientation in the chamber** (Ron), nothing else
  in the exchange. It has ranged from -45° to 75°, and it is carried unchanged from the LL
  to the chamber. Ask the operator what orientation this sample needs, then set it while
  the grabber is parked, before the approach.
- **The grabber can get stuck in the dock.** Logged recoveries: rotate the grabber
  (to -40° or 45°) and nudge LL Z by about 1 mm (to 131 / 131.5) to unhook it. The
  interlocks refuse both moves while the grabber is up in the dock. If the grabber is
  stuck, stop, tell the operator and record it with `exchange_remark`. Recovery is
  manual for now.

### Tools

- `exchange_preflight`: the read-only pre-run check. Proposals are refused until it
  passes in this session.
- `exchange_status`, `exchange_procedure`, `exchange_trust_report`: read-only.
- `exchange_propose_move` / `exchange_propose_command`: **one** action each. Interlocks
  run first; a refusal comes back with its reasons and never reaches the operator.
  Otherwise the operator approves or rejects it in a dialog, it runs, it reads back,
  and the operator answers "As expected" or "Not as expected", with optional feedback.
- `exchange_teach`: save a value the automation will need (operator confirms).
- `exchange_remark`: record feedback the operator gives in chat.

Every action goes through these tools. Leave the generic Lightfall move tools for other
work: only these tools carry the interlocks, the approval dialog and the journal.

### Pre-run check

Run `exchange_preflight` first, every session, before anything else. It confirms:
- all five axes (`BL701:acr01:m3`–`m7`) are in the device catalog, with readable
  positions and soft limits;
- write access to them and to the EPS request PVs, where reported;
- the EPS flags read.

- **Blockers:** list them for the operator in plain words, then stop. Nothing can move
  until they are fixed, so the run ends here. Typical causes: catalog not connected,
  an axis missing from the catalog, no caproxy lease.
- **Warnings:** read each to the operator and ask whether to go on. An unreadable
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
1. `ll_rot` to the slot-view angle for the target slot's face (≈0° in the recordings),
   so the slots face the camera. At that angle the other face's pegs point down, so keep
  the grabber parked.
2. `ll_z` in small moves until the operator says the slot is centred on the
   grabber axis. Teach `ll_z.slot.<n>` only as a hint, since `ll_z` drifts.
3. `ll_rot` back to that face's exchange angle (≈-90° in the recordings).
Ask the operator to confirm the slot is still centred after rotating back. That check is
evidence for whether the rotation is repeatable enough to rely on.

### Approaching the peg

Above 23 mm the grabber moves in ≤1 mm steps (the interlocks enforce it). After each
step, ask the operator whether the dock lifted or the prongs touched. Stop climbing once
they report contact and seating. In the recordings seating came at 27.81–28.0 mm, not at
a fixed height. Extract the same way: ≤1 mm steps until 23 mm, watching for the dock
dragging down.

### Building trust

The operator's remarks are the most valuable output: quote them exactly in
`exchange_remark` and connect them to the step.

Trust ladder:
- **Now:** one approval per action.
- **Next:** one approval per step.
- **Then:** supervised automatic, stopping on any anomaly.
- **Finally:** automatic.

`exchange_trust_report` marks a step as a `promotion_candidate` after a streak of
confirmed clean runs. At the end of a session, summarise per step: runs, corrections,
open questions, and which steps look ready to move up a rung. Then ask the operator
whether they agree. Moving a step up is their decision, recorded as a remark.
