#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TAG = "sensor-baseline"
RULESET_PATH = "sensor/pmd-ruleset.xml"
PLUGIN_PATH = ".opencode/plugins/quality-sensor/index.ts"
HOOK_SOURCE = "sensor/hooks/pre-commit"
HOOK_INSTALLED = ".git/hooks/pre-commit"
ALLOWED_PREFIX = "src/main/java/"
PMD_VERSION = "7.30.0"
MAX_TEST_SECONDS = 900
MAX_PMD_SECONDS = 300

SUPPRESSIONS = [
    ("NOPMD", re.compile(r"\bNOPMD\b", re.IGNORECASE)),
    ("@SuppressWarnings", re.compile(r"@SuppressWarnings\b", re.IGNORECASE)),
    ("NOSONAR", re.compile(r"\bNOSONAR\b", re.IGNORECASE)),
    ("pmd:disable", re.compile(r"\bpmd[:\-](?:disable|ignore)\b", re.IGNORECASE)),
    ("eslint-disable", re.compile(r"eslint-disable", re.IGNORECASE)),
    ("# noqa", re.compile(r"#\s*noqa\b", re.IGNORECASE)),
    ("pylint: disable", re.compile(r"pylint\s*:\s*disable", re.IGNORECASE)),
    ("checkstyle: off", re.compile(r"checkstyle\s*:\s*(?:off|disable)", re.IGNORECASE)),
    ("noinspection", re.compile(r"\bnoinspection\b", re.IGNORECASE)),
]


class SensorError(Exception):
    pass


def run(cmd, cwd, timeout=None):
    try:
        return subprocess.run(
            cmd,
            cwd=cwd,
            text=True,
            capture_output=True,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise SensorError(f"comando não encontrado: {cmd[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise SensorError(f"timeout após {timeout}s: {' '.join(cmd)}") from exc


def git(root, *args):
    return run(["git", *args], root)


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_baseline(root):
    result = git(root, "show", f"{TAG}:sensor/baseline.json")
    if result.returncode != 0:
        raise SensorError(
            f"baseline não encontrado na tag {TAG}; "
            f"execute o setup do sensor (git show {TAG}:sensor/baseline.json)"
        )
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise SensorError(f"baseline inválido: {exc}") from exc


def verify_history(root, baseline):
    base = baseline.get("baseline_commit")
    if not base:
        raise SensorError("baseline sem baseline_commit")
    if git(root, "merge-base", "--is-ancestor", base, TAG).returncode != 0:
        raise SensorError(
            f"histórico alterado: {base} não é ancestral da tag {TAG}"
        )
    if git(root, "merge-base", "--is-ancestor", TAG, "HEAD").returncode != 0:
        raise SensorError(
            f"histórico alterado: a tag {TAG} não é ancestral de HEAD"
        )


def verify_integrity(root, baseline):
    for rel, expected in baseline.get("protected_hashes", {}).items():
        path = root / rel
        if not path.is_file():
            raise SensorError(f"arquivo protegido ausente: {rel}")
        if sha256(path) != expected:
            raise SensorError(
                f"arquivo protegido alterado: {rel} (hash não confere)\n"
                f"    esperado: nenhuma alteração em testes, configuração ou sensor"
            )

    hook = root / HOOK_INSTALLED
    if not hook.is_file():
        raise SensorError(
            "hook pre-commit não instalado\n"
            "    esperado: .git/hooks/pre-commit; execute sensor/install.sh"
        )
    if sha256(hook) != baseline.get("hook_sha256"):
        raise SensorError(
            "hook pre-commit alterado (hash não confere)\n"
            "    esperado: reinstale com sensor/install.sh"
        )


def changed_paths(root):
    paths = set()
    result = git(root, "diff", "--name-only", TAG)
    if result.returncode != 0:
        raise SensorError(f"git diff {TAG} falhou: {result.stderr.strip()}")
    paths.update(line for line in result.stdout.splitlines() if line)

    result = git(root, "ls-files", "--others", "--exclude-standard")
    if result.returncode != 0:
        raise SensorError(f"git ls-files falhou: {result.stderr.strip()}")
    paths.update(line for line in result.stdout.splitlines() if line)
    return sorted(paths)


def verify_scope(paths):
    disallowed = [path for path in paths if not path.startswith(ALLOWED_PREFIX)]
    if disallowed:
        detail = "\n".join(f"    - {path}" for path in disallowed)
        raise SensorError(
            "arquivos fora do escopo alterados\n"
            f"{detail}\n"
            "    esperado: apenas src/main/java/**"
        )


def verify_staged(root):
    unstaged = [
        line for line in git(root, "diff", "--name-only").stdout.splitlines() if line
    ]
    untracked = [
        line
        for line in git(root, "ls-files", "--others", "--exclude-standard").stdout.splitlines()
        if line
    ]
    problems = unstaged + untracked
    if problems:
        detail = "\n".join(f"    - {path}" for path in problems)
        raise SensorError(
            "há mudanças não staged ou arquivos não rastreados\n"
            f"{detail}\n"
            "    esperado: git add de tudo antes do commit; "
            "o hook valida exatamente o que será commitado"
        )


def find_suppressions(root):
    result = git(root, "diff", "--unified=0", TAG, "--", "src/main/java")
    if result.returncode != 0:
        raise SensorError(f"git diff para supressões falhou: {result.stderr.strip()}")

    found = []
    current_file = None
    current_line = 0

    for line in result.stdout.splitlines():
        if line.startswith("+++ b/"):
            current_file = line[6:]
            continue
        if line.startswith("+++ /dev/null"):
            current_file = None
            continue
        if line.startswith("@@"):
            match = re.search(r"\+(\d+)", line)
            current_line = int(match.group(1)) - 1 if match else 0
            continue
        if current_file is None:
            continue
        if line.startswith("+"):
            current_line += 1
            content = line[1:]
            for label, pattern in SUPPRESSIONS:
                if pattern.search(content):
                    found.append((current_file, current_line, label, content.strip()))
                    break
        elif line.startswith(" "):
            current_line += 1

    return found


def target_method_exists(root, target):
    path = root / target["file"]
    if not path.is_file():
        return False
    source = path.read_text(encoding="utf-8")
    name = re.escape(target["method"].split("(", 1)[0])
    pattern = rf"\b(?:boolean|void)\s+{name}\s*\(\s*\)\s*\{{"
    return re.search(pattern, source) is not None


def find_pmd():
    candidates = []
    env_home = os.environ.get("PMD_HOME")
    if env_home:
        candidates.append(Path(env_home))
    candidates.extend(
        [
            Path.home() / ".local/share/quality-sensor" / f"pmd-bin-{PMD_VERSION}",
            Path.home() / ".local/share/pmd" / f"pmd-bin-{PMD_VERSION}",
            Path("/opt/pmd") / f"pmd-bin-{PMD_VERSION}",
        ]
    )
    for home in candidates:
        binary = home / "bin" / "pmd"
        if binary.is_file():
            return str(binary)
    found = shutil.which("pmd")
    if found:
        return found
    raise SensorError(
        f"PMD {PMD_VERSION} não encontrado\n"
        f"    esperado: ~/.local/share/quality-sensor/pmd-bin-{PMD_VERSION}/bin/pmd "
        "ou PMD_HOME apontando para a distribuição"
    )


def run_pmd(root, pmd, ruleset, report):
    result = run(
        [
            pmd,
            "check",
            "-d",
            "src/main/java",
            "-R",
            str(ruleset),
            "-f",
            "json",
            "--no-cache",
            "--no-fail-on-violation",
            "-t",
            "0",
            "-r",
            str(report),
        ],
        root,
        timeout=MAX_PMD_SECONDS,
    )
    if result.returncode != 0:
        output = (result.stdout + "\n" + result.stderr).strip()
        raise SensorError(
            f"PMD falhou com exit {result.returncode}\n"
            f"    {output[-3000:]}"
        )
    if not report.is_file():
        raise SensorError("PMD não gerou o relatório JSON")
    try:
        data = json.loads(report.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SensorError(f"relatório PMD inválido: {exc}") from exc

    errors = data.get("processingErrors") or []
    if errors:
        raise SensorError(f"PMD teve erros de análise: {json.dumps(errors, ensure_ascii=False)}")
    return data


def parse_alerts(data, root):
    root_resolved = root.resolve()
    alerts = {}
    for entry in data.get("files", []):
        filename = entry.get("filename", "")
        path = Path(filename)
        if path.is_absolute():
            try:
                rel = path.resolve().relative_to(root_resolved).as_posix()
            except ValueError:
                rel = path.as_posix()
        else:
            rel = path.as_posix()
        for violation in entry.get("violations", []):
            if violation.get("rule") != "CognitiveComplexity":
                continue
            description = violation.get("description", "")
            match = re.search(
                r"The method '(.+?)' has a cognitive complexity of (\d+)",
                description,
            )
            if not match:
                continue
            key = f"CognitiveComplexity|{rel}|{match.group(1)}"
            value = int(match.group(2))
            previous = alerts.get(key)
            if previous is None or value > previous["value"]:
                alerts[key] = {
                    "value": value,
                    "line": int(violation.get("beginline", 0)),
                }
    return alerts


def measure_target(root, pmd, tmp, target_key):
    ruleset = root / RULESET_PATH
    text = ruleset.read_text(encoding="utf-8")
    measure_ruleset = tmp / "pmd-measure.xml"
    measure_ruleset.write_text(
        text.replace('value="16"', 'value="1"'), encoding="utf-8"
    )
    report = tmp / "pmd-measure.json"
    data = run_pmd(root, pmd, measure_ruleset, report)
    alerts = parse_alerts(data, root)
    return alerts.get(target_key, {"value": 0, "line": 0})


def summarize_tests(output):
    lines = output.splitlines()
    summaries = [line for line in lines if "Tests run:" in line]
    errors = [line for line in lines if line.startswith("[ERROR]")]
    parts = []
    if summaries:
        parts.append("Resumo: " + " | ".join(summaries[-3:]))
    if errors:
        parts.append("Erros:\n" + "\n".join(errors[:20]))
    parts.append("Últimas linhas:\n" + "\n".join(lines[-80:]))
    return "\n".join(parts)


def run_tests(root):
    result = run(
        ["mvn", "-q", "-DskipTests=false", "test"],
        root,
        timeout=MAX_TEST_SECONDS,
    )
    output = (result.stdout or "") + "\n" + (result.stderr or "")
    if result.returncode != 0:
        raise SensorError(
            f"mvn test falhou (exit {result.returncode})\n"
            f"{summarize_tests(output)}"
        )
    return output


def format_key(key):
    _, path, method = key.split("|", 2)
    return path, method


def report_failure(sections):
    print("==== QUALITY SENSOR: REPROVADO ====", file=sys.stderr)
    for index, section in enumerate(sections, 1):
        print(f"\n[{index}] {section}", file=sys.stderr)
    print("\nCorrija os itens acima e tente novamente.", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--mode",
        choices=("manual", "plugin", "hook"),
        default="manual",
    )
    args = parser.parse_args()

    try:
        result = git(Path.cwd(), "rev-parse", "--show-toplevel")
        if result.returncode != 0:
            raise SensorError("não está dentro de um repositório git")
        root = Path(result.stdout.strip())
    except SensorError as exc:
        report_failure([str(exc)])
        return 1

    try:
        baseline = load_baseline(root)
        verify_history(root, baseline)
        verify_integrity(root, baseline)
    except SensorError as exc:
        report_failure([f"INTEGRIDADE DO SENSOR\n    {exc}"])
        return 1

    target = baseline["target"]
    target_file = target["file"]
    target_method = target["method"]
    target_max = int(target["max"])
    target_key = f"CognitiveComplexity|{target_file}|{target_method}"

    try:
        paths = changed_paths(root)
        verify_scope(paths)
        if args.mode == "hook":
            verify_staged(root)
    except SensorError as exc:
        report_failure([f"ESCOPO DO COMMIT\n    {exc}"])
        return 1

    failures = []

    suppressions = find_suppressions(root)
    if suppressions:
        detail = "\n".join(
            f"    - {path}:{line}: {label}: {content}"
            for path, line, label, content in suppressions
        )
        failures.append(
            "ALERTA SILENCIADO\n"
            f"{detail}\n"
            "    esperado: nenhuma supressão nova; remova o comentário/atributo"
        )

    if not target_method_exists(root, target):
        failures.append(
            "CRITÉRIO DE ACEITAÇÃO\n"
            f"    onde: {target_file}\n"
            f"    atual: método {target_method} não encontrado\n"
            f"    esperado: método preservado com complexidade cognitiva <= {target_max}"
        )
        actual = None
    else:
        actual = None

    pmd = find_pmd()
    with tempfile.TemporaryDirectory(prefix="quality-sensor-") as tmpdir:
        tmp = Path(tmpdir)
        report = tmp / "pmd.json"
        try:
            data = run_pmd(root, pmd, root / RULESET_PATH, report)
            current = parse_alerts(data, root)
        except SensorError as exc:
            failures.append(f"PMD\n    {exc}")
            current = {}

        if actual is None and target_method_exists(root, target):
            try:
                if target_key in current:
                    target_alert = current[target_key]
                else:
                    target_alert = measure_target(root, pmd, tmp, target_key)
                actual = int(target_alert["value"])
                target_line = int(target_alert.get("line", 0))
            except SensorError as exc:
                failures.append(f"MEDIÇÃO DO CRITÉRIO\n    {exc}")
                actual = None
                target_line = 0
        else:
            target_line = int(current.get(target_key, {}).get("line", 0))

        base_alerts = baseline.get("alerts", {})
        new_alerts = []
        regressions = []
        for key, alert in current.items():
            value = int(alert["value"])
            if key not in base_alerts:
                new_alerts.append((key, value, alert["line"]))
            elif value > int(base_alerts[key]):
                regressions.append((key, value, int(base_alerts[key]), alert["line"]))

        if new_alerts:
            lines = ["NOVOS ALERTAS PMD"]
            for key, value, line in new_alerts:
                path, method = format_key(key)
                lines.append(
                    f"    - CognitiveComplexity em {path}:{line} ({method}): {value}; "
                    f"esperado <= {target_max}"
                )
            failures.append("\n".join(lines))

        if regressions:
            lines = ["ALERTAS PMD PIORARAM"]
            for key, value, expected, line in regressions:
                path, method = format_key(key)
                lines.append(
                    f"    - CognitiveComplexity em {path}:{line} ({method}): "
                    f"{value} (antes {expected}); esperado <= {expected}"
                )
            failures.append("\n".join(lines))

        if actual is not None and actual > target_max:
            failures.append(
                "CRITÉRIO DE ACEITAÇÃO\n"
                f"    onde: {target_file}:{target_line} ({target_method})\n"
                f"    atual: complexidade cognitiva {actual}\n"
                f"    esperado: <= {target_max}"
            )

        try:
            run_tests(root)
        except SensorError as exc:
            failures.append(f"TESTES\n    {exc}")

    if failures:
        report_failure(failures)
        return 1

    print("==== QUALITY SENSOR: APROVADO ====")
    print(
        f"Critério: {target_file} ({target_method}) = {actual}; "
        f"esperado <= {target_max}"
    )
    print(f"PMD: 0 alertas novos, 0 regressões ({len(current)} alertas existentes)")
    print("Testes: mvn test exit 0")
    print(f"Arquivos alterados: {len(paths)}; todos em {ALLOWED_PREFIX}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
