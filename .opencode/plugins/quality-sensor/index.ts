import { Plugin } from "@opencode/plugin"
import { execFile } from "node:child_process"
import { appendFileSync, mkdirSync } from "node:fs"
import { promisify } from "node:util"

const execFileAsync = promisify(execFile)
const SENSOR = "sensor/quality_sensor.py"
const LOG = "/tmp/opencode/quality-sensor-plugin.log"

function log(line: string) {
  try {
    mkdirSync("/tmp/opencode", { recursive: true })
    appendFileSync(LOG, `${new Date().toISOString()} ${line}\n`)
  } catch {}
}

function splitSegments(command: string): string[] {
  const segments: string[] = []
  let current = ""
  let quote: string | null = null

  for (let index = 0; index < command.length; index++) {
    const char = command[index]
    if (quote) {
      if (char === quote) quote = null
      else current += char
      continue
    }
    if (char === '"' || char === "'") {
      quote = char
      continue
    }
    if (char === ";" || char === "|" || char === "&" || char === "\n") {
      if (current.trim()) segments.push(current.trim())
      current = ""
      if ((char === "&" || char === "|") && command[index + 1] === char) index++
      continue
    }
    current += char
  }
  if (current.trim()) segments.push(current.trim())
  return segments
}

function tokenize(segment: string): string[] {
  const words: string[] = []
  let current = ""
  let quote: string | null = null

  for (let index = 0; index < segment.length; index++) {
    const char = segment[index]
    if (quote) {
      if (char === quote) quote = null
      else current += char
      continue
    }
    if (char === '"' || char === "'") {
      quote = char
      continue
    }
    if (/\s/.test(char)) {
      if (current) {
        words.push(current)
        current = ""
      }
      continue
    }
    current += char
  }
  if (current) words.push(current)
  return words
}

const WRAPPERS = new Set([
  "env",
  "sudo",
  "command",
  "exec",
  "nohup",
  "time",
  "sh",
  "bash",
  "zsh",
  "dash",
  "-c",
  "-lc",
])

function gitTokenIndex(words: string[]): number {
  return words.findIndex((word) => /(^|\/)git(?:\.exe)?$/.test(word))
}

function isGitCommit(command: string): boolean {
  for (const segment of splitSegments(command)) {
    const words = tokenize(segment)
    const gitIndex = gitTokenIndex(words)
    if (gitIndex === -1) continue
    if (
      gitIndex > 0 &&
      !WRAPPERS.has(words[gitIndex - 1]) &&
      !words[gitIndex - 1].includes("=")
    ) {
      continue
    }

    let index = gitIndex + 1
    while (index < words.length) {
      const word = words[index]
      if (
        ["-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"].includes(
          word,
        )
      ) {
        index += 2
        continue
      }
      if (
        word.startsWith("--git-dir=") ||
        word.startsWith("--work-tree=") ||
        word.startsWith("--namespace=") ||
        word.startsWith("--exec-path=")
      ) {
        index++
        continue
      }
      if (word.startsWith("-")) {
        index++
        continue
      }
      if (word === "commit") return true
      break
    }
  }
  return false
}

function commitBypassReason(command: string): string | undefined {
  if (/\bcore\.hooksPath\b/i.test(command)) {
    return "core.hooksPath não pode ser sobrescrito"
  }

  for (const segment of splitSegments(command)) {
    const words = tokenize(segment)
    const gitIndex = gitTokenIndex(words)
    if (gitIndex === -1) continue
    if (!isGitCommit(segment)) continue

    let index = gitIndex + 1
    while (index < words.length) {
      const word = words[index]
      if (
        ["-m", "--message", "-F", "--file", "-C", "--reuse-message", "--author", "--date", "--cleanup", "--template", "-S", "--gpg-sign"].includes(
          word,
        )
      ) {
        index += 2
        continue
      }
      if (/^--no-v(?:er(?:if(?:y)?)?)?$/.test(word)) {
        return "--no-verify não é permitido; o sensor precisa rodar"
      }
      if (/^-[A-Za-z]*n[A-Za-z]*$/.test(word)) {
        return "a flag -n (--no-verify) não é permitida; o sensor precisa rodar"
      }
      index++
    }
  }
  return undefined
}

function isBaselineRefChange(command: string): boolean {
  return /(?:^|[\s;&|])(?:\S*\/)?git(?:\.exe)?\s+(?:tag|update-ref)\b[^\n]*sensor-baseline\b/i.test(
    command,
  )
}

export default Plugin.define({
  id: "quality.sensor",
  async setup(ctx) {
    const root = ctx.location.directory

    await ctx.permission.hook("evaluate", async (event) => {
      if (event.action !== "shell") return

      for (const command of event.resources) {
        if (isBaselineRefChange(command)) {
          event.effect = "deny"
          event.message =
            "A tag sensor-baseline é a raiz de confiança do sensor e não pode ser alterada."
          log(`denied ref change: ${command}`)
          return
        }
      }

      const commits = event.resources.filter((command) => isGitCommit(command))
      if (commits.length === 0) return

      for (const command of commits) {
        const reason = commitBypassReason(command)
        if (reason) {
          event.effect = "deny"
          event.message = `Commit bloqueado: ${reason}.`
          log(`denied bypass: ${command} (${reason})`)
          return
        }
      }

      let output = ""
      let code = 1
      try {
        const result = await execFileAsync(
          "python3",
          [SENSOR, "--mode", "plugin"],
          {
            cwd: root,
            timeout: 900_000,
            maxBuffer: 20 * 1024 * 1024,
          },
        )
        output = `${result.stdout}${result.stderr}`
        code = 0
      } catch (error) {
        const failure = error as {
          stdout?: string
          stderr?: string
          code?: number | string
          message?: string
        }
        output =
          `${failure.stdout ?? ""}${failure.stderr ?? ""}` ||
          failure.message ||
          String(error)
        code = typeof failure.code === "number" ? failure.code : 1
      }

      log(`commit sensor exit=${code} commands=${JSON.stringify(commits)}`)
      log(output.trim())

      if (code !== 0) {
        const message = [
          "QUALITY SENSOR REPROVOU O COMMIT",
          "",
          output.trim(),
          "",
          "Corrija os itens acima e tente novamente.",
        ].join("\n")
        event.effect = "deny"
        event.message = message
        try {
          await ctx.session.prompt({ sessionID: event.sessionID, text: message })
        } catch (error) {
          log(`session.prompt failed: ${String(error)}`)
        }
      }
    })
  },
})
