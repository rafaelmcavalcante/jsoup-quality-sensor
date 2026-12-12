# Quality sensor for jsoup

This repository contains a quality gate for the open-source [jsoup](https://github.com/jhy/jsoup)
project, built for an OpenCode exercise. The gate is a single Python script that combines
PMD 7.30.0 with Git and Maven. It is invoked by an OpenCode permission hook and by a
Git `pre-commit` hook.

## Criterion

Target: `HtmlTreeBuilder.resetInsertionMode()` in
`src/main/java/org/jsoup/parser/HtmlTreeBuilder.java`.

The method starts with cognitive complexity **32**. The commit is accepted only when:

- the method's cognitive complexity is **at most 15**;
- no new `CognitiveComplexity` alert appears anywhere in `src/main/java`;
- no existing alert becomes more complex;
- all tests pass with `mvn test`;
- no new suppression (`NOPMD`, `@SuppressWarnings`, `NOSONAR`, `eslint-disable`, `# noqa`,
  and similar) is added;
- only `src/main/java/**` changes; tests, `pom.xml`, the ruleset, the baseline, the
  sensor, the plugin and the hook are protected.

`resetInsertionMode()` is a genuine maintainability problem, not a formatting issue. It
walks the open-element stack and selects the next parser state through a large `switch`
inside a loop, with early exits and a fragment-parsing special case. That is exactly the
kind of control flow cognitive complexity is meant to expose: it is hard to read, hard to
change safely, and hard to test in isolation.

## Files

- `sensor/quality_sensor.py`: the single verification script. Exit code `0` approves,
  any non-zero code rejects.
- `sensor/pmd-ruleset.xml`: PMD rule configuration. `reportLevel=16` means methods with
  complexity `>= 16` are reported, so the acceptance limit is `<= 15`.
- `sensor/baseline.json`: baseline generated from the original commit. It is read from
  the `sensor-baseline` tag, not from the working tree.
- `sensor/hooks/pre-commit`: source of the Git hook.
- `sensor/install.sh`: installs the hook into `.git/hooks/pre-commit`.
- `.opencode/plugins/quality-sensor/index.ts`: OpenCode plugin. It registers
  `ctx.permission.hook("evaluate")`, runs the sensor before a `git commit`, denies the
  command on failure, and sends the report back to the agent with `ctx.session.prompt`.
- `.opencode/opencode.jsonc`: denies edits to tests, build configuration and sensor files.
- `docs/quality-sensor/README.md`: report, evidence and review.

## Requirements

- Java 25 and Maven 3.10
- Python 3
- PMD 7.30.0 at `~/.local/share/quality-sensor/pmd-bin-7.30.0`, or `PMD_HOME` pointing
  to a PMD distribution
- OpenCode 2.1.2

```sh
./sensor/install.sh
python3 sensor/quality_sensor.py --mode manual
```

The hook mode (`--mode hook`) additionally requires every change to be staged, so the
tested working tree is exactly what will be committed. The plugin mode (`--mode plugin`)
runs before Git stages the commit and does not require staging; the hook remains the final
gate.

## Why the baseline is read from a tag

The sensor reads `sensor/baseline.json` from the `sensor-baseline` tag. Editing the
working copy of the baseline therefore does not change the baseline used by the check.
The tag is protected by the OpenCode permission hook: commands such as
`git tag -f sensor-baseline` and `git update-ref refs/tags/sensor-baseline` are denied.
A determined agent with unrestricted shell access could still rewrite the tag or the
hook; that is a residual risk discussed in the report.

## Bypasses blocked in OpenCode

The plugin denies:

- `git commit --no-verify` and abbreviations such as `--no-ver`;
- `git commit -n` and short-flag clusters that contain `n`;
- `git -c core.hooksPath=... commit`;
- modifications to the `sensor-baseline` tag.

The Git hook covers normal `git commit` outside OpenCode. `--no-verify` outside OpenCode
skips the hook; only a server-side hook or a sandbox closes that hole completely.

## Limitations

The criterion is intentionally narrow. It does **not** prove that the refactor preserved
behavior beyond the test suite. It does not measure duplication, coupling, naming,
parameter lists, or the cost of a deep helper-method call graph. A method can be split into
many small helpers that each stay below 15 while the overall design becomes harder to
follow. The sensor also collapses multiple `CognitiveComplexity` violations with the same
file and method signature into one key; the ten `process(Token, HtmlTreeBuilder)` methods
in `HtmlTreeBuilderState.java` are one such case. The target method itself has a unique
signature, so the acceptance criterion is unaffected.

PMD is a heuristic, and the threshold 15 is a convention. Passing the sensor is a
necessary gate, not a substitute for code review.
