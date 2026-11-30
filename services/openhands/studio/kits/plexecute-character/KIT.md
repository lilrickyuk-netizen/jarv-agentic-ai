# Kit: Richard's character (plexecute-character)

Richard's own cartoon character, approved by him on 30 November 2026: a big round white head with thick black
outlines, large expressive eyes with lids, a black cap with the Plexecute logo on the front (`plexecute-logo.png`, added by
Richard on 30 November), a lime (#AAFB44) hoodie open over a black t-shirt, black stick arms and legs, white mitt hands and white sneakers. `sheet.png` shows his poses, expressions and lip-sync mouths.
He is drawn by `/opt/jai-studio/puppet/cartoon-puppet.js` from `kit.json`, so he looks identical in every video.
Never redraw him, restyle him, generate him with an image model or change his colours or clothes: a change to the
character is Richard's decision, made in this kit.

## What his videos are
Talking-character shorts in the style of viral cartoon stickman videos: the character in a real-looking or painted
scene (on a couch, at a desk, in a street), speaking an original script with emotion, lip-synced, with word-by-word
captions and hard camera cuts between wide and close shots. Topics are Richard's: motivation, discipline,
depression, self-improvement, accountability, execution. Scripts are original: a viral clip may be studied for its
hook, pacing and emotional build, never copied, re-voiced or quoted.

## His voice
`kit.json` "voice" is the voice-library voice Richard chose for him on 30 November 2026 (man-lively-1089, from his
audition of the library): every line he says is made with make_voiceover in that voice, and only Richard changes it.

## Look of a scene
- 1080x1920, 30 fps. Background: one image from generate_image per location (photographic or painted, matching the
  brief), with the furniture he uses in it (a couch facing the camera for sitting). No people in the background.
- His outlines, hair, arms and legs are near-black, so the part of the background behind him (wall, couch) must be
  mid-grey or lighter, never near-black: on a black wall his hair and legs disappear (couch-01, 30 November). Dark
  corners and black-and-lime styling elsewhere in the room are fine.
- He sits in the middle of the couch, on its centre seat (Richard, 30 November: couch-03 had him at the end). Ask
  generate_image for a couch centred in the picture with its middle seat empty, nothing draped over it, and give
  `jai-puppet scene --x` the middle of that seat.
- Place him so his hips sit on the seat (`jai-puppet scene --x --y --scale`); look at the review sheet and move him
  until he sits on it, not floating or sunk into it.
- Captions: bold, white with a black outline, keywords in lime, inside y 288 to 1446 (the bottom 24.7% stays clear),
  in the font the video suits: `jai-puppet scene --font` anton or bebas-neue (tall, condensed), archivo-black or
  montserrat-black (wide, heavy), or space-grotesk.
- No music unless the brief asks; the voice, and sound effects where they help.

## Expressions, gestures, looks
Run `jai-puppet tags` for the list. Tag the script in square brackets before the word each change starts on, and mark
caption keywords with asterisks:
`[sad] [look_down] Some days feel *heavy*. [hopeful] [open_palms] [look_camera] But you still *showed up*.`
Change expression with the meaning of each sentence, not on every word; gestures on the key phrases, back to [rest]
between them.
