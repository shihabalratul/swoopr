# Long tasks: a 15-field registration form

Can Swoopr finish a long job on its own: fill in a two-page form and submit it?

## Setup (2026-12-18)

- **A simulated desktop**, so nothing touches a real screen
  ([scripts/long_task_form.py](scripts/long_task_form.py)). It is a 2-page event registration
  form:
  - page 1: name, surname, email, phone, organization and a Country dropdown, then Next;
  - page 2: a Ticket dropdown, Day radio buttons, Diet, a T-shirt dropdown, Arrival date,
    Accessibility needs, a Newsletter checkbox and a Terms checkbox, then Submit.
- The form behaves like a web form:
  - dropdowns open a list that floats over the fields below and take focus;
  - typing on a focused dropdown picks the matching option;
  - Next and Submit refuse while required fields are empty.
- Swoopr sees drawn screenshots plus the element list, the same way it works on a real desktop
  in screenshot mode.
- **One spoken-style request** gives every detail and ends with "Accept the terms and submit".
  Swoopr's confirmation before submitting is answered yes.
- **Graded:** submitted, with all 14 answers right. "None" counts as an empty "Accessibility
  needs" field.
- **Model:** ~openai/gpt-luna-latest without thinking, the planner Swoopr uses today. 5 runs per
  version.

## Results

| Version | Fully right | Median time | Actions (median) | Cost per run |
|---|---|---|---|---|
| Before the context work | 1/5 | 16.8 s* | 17 | $0.0018 |
| Full context only | 0/5 | 14.4 s* | 15 | $0.0019 |
| **Full context + long-task changes** | **5/5** | 20.2 s | 28 | $0.0012 |

\* Shorter only because the run stopped halfway.

## What made the difference

1. **Long requests are one job.** Swoopr split a request into separate small tasks and kept at
   most 6 of them. Here it dropped everything after the arrival date (terms, submit), and each
   small task "finished" on its own, so the form was left half done. Requests over 25 words
   are now one job, and splitting never drops a part.
2. **A to-do list for the whole job.** The planner writes the parts of the job once, and every
   later call sees which parts are finished. A "done" while parts are still open is sent back
   (twice at most).
3. **Stop when stuck, not after a count.** Before, 3 failed steps *in total* ended a task, and
   there were also 40-action and 12-round limits. Now Swoopr stops after several failures *in a
   row* with no progress. A safety net of 150 actions or 15 minutes remains.
4. **Look before picking from a list.** After clicking a dropdown or menu button, Swoopr plans
   the pick from the new screen instead of clicking where it guessed the option would appear.
5. **Fixing a field is allowed.** Typing the same text again was blocked as a "repeat" even when
   the field visibly held other text (for example "Vegetarian3 March").

**Tried and reverted:** prompt rules telling the planner to stop after opening a dropdown and
to click a field before typing. The planner then stopped naming target fields, and 0 of 10 runs
submitted (3 of 3 had before).
