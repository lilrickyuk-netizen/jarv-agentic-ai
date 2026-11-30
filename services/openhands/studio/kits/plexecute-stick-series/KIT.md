# Kit: the Plexecute stick-figure series

The series Richard approved (episodes 1 and 2, November 2026): `ep01-motivation-vs-plan.jpg`,
`ep02-action-beats-waiting.jpg`, `ep02-execution-beats-depression.jpg` and `ep02-just-the-door.jpg` are frames of
the approved episodes. A new episode keeps this look and format with a different topic and story.

## Rules (Richard's playbook, binding for every episode)
- Plain black background (#000000); white stick figures and white line drawings, 6 px round-cap strokes, no fills.
- One accent only: lime #AAFB44, used for the one thing the episode is about (the plan, the action, the step).
  Secondary text #9D9F99.
- Nothing else on screen: no footage, photos, gradients or logo.
- One mechanism per episode, shown as it happens; numbers on screen are labelled illustrative or sourced.
- Hook in the first 2 seconds with the figure already in the situation. 20 to 45 s, 9:16, 1080x1920 at 30 fps.
- No voice or a natural voice; no music (sound effects); no call to action and no end card.
- Type: Space Grotesk 700 for labels and numbers, 500 for small notes, nothing under 28 px. Speech bubbles and texts
  (episode 2) are lime with dark text.
- Everything with text inside x 120 to 780 and y 288 to 1248; the bottom 474 px (24.7%) stays empty.

## Figures and motion
- Figures move with OpenMontage's ink-theater (`/opt/openmontage/ink-theater`: ink-puppet.js plays its motion-capture
  clips in mocap/clips.js; read `/opt/openmontage/skills/creative/ink-theater.md`), or a two-bone arm and leg solver
  for seated work as in episode 1.
- Every frame is a pure function of timeline time (seek-safe HyperFrames composition).
- Camera: one stage, scaled and centred; speed ramps for time skips; one signature device per episode.
