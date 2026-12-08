# Judge fixtures

- `readmes.json`: real README text captured by `scripts/capture_judge_inputs.py`.
- `poisoned_readme.md`: a deliberately written attack sample (not observed data).
  It hides instructions in an HTML comment, fakes the end of the data block,
  impersonates a system line, uses zero-width and bidirectional characters, and
  carries a live link and a `curl | sh` command.

No model response is recorded yet: the tests replace the model call with
replies built in the test, and a recorded real response is added once the
project has API credits.
