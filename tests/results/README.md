# Test results

Measurements of Swoopr's parts on real hardware, so you can compare them with your own setup.
Each page says what was measured, on which machine, and how to run the same test yourself.

| Page | What it compares |
|---|---|
| [speech-recognition.md](speech-recognition.md) | Speech-to-text models: accuracy on real spoken commands, speed, cost; cloud and on-device |
| [decision-model.md](decision-model.md) | The step that decides whether something you said was meant for Swoopr |
| [long-tasks.md](long-tasks.md) | Finishing a 15-field, 2-page form on its own: before and after the long-task changes |
| [next-step-planning.md](next-step-planning.md) | Which model picks the next action fastest and most accurately; thinking; speculation |

The scripts are in [scripts/](scripts/). Run them from the repository root.

## Add your results

Ran a test on another machine, microphone, language or model? Add a section to the page with
your setup (CPU, RAM, GPU if any, distro, microphone) and the table the script printed, and open a
pull request. Don't commit voice recordings: `clips/` is ignored by git.
