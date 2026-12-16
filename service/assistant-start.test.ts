import { expect, test } from "bun:test";
import { mkdtempSync, mkdirSync, writeFileSync, readdirSync, readFileSync, chmodSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { execTemplate } from "./spaces.ts";

// #1051: a space's Assistant started from the web ran the stock template's `claude`, whatever Settings › Agents chose.
// A hub whose machine.exec runs here, with HOME a throwaway (its templates folder) and PATH only the CLIs given.
function machine(clis: string[]) {
  const home = mkdtempSync(join(tmpdir(), "shep-assistant-start-")), bin = join(home, "bin"), dir = join(home, ".config", "herdr-core", "templates");
  mkdirSync(bin); mkdirSync(dir, { recursive: true });
  writeFileSync(join(dir, "assistant.md"), "---\nname: assistant\ndescription: The Assistant\ncommand: claude\n---\nYou are the Assistant.\n");
  for (const c of clis) { writeFileSync(join(bin, c), "#!/bin/sh\n"); chmodSync(join(bin, c), 0o755); }
  const hub: any = {
    call: async (_: string, a: { argv: string[] }) => {
      // hermetic: where agents install system-wide (core/clean-env.js AGENT_PATH) left out, this VM has them there
      if (a.argv[2]?.includes('command -v "$1"')) return { code: clis.includes(a.argv.at(-1)!) ? 0 : 1, stdout: "", stderr: "" };
      const argv = a.argv.map((x) => x.replace(":/opt/homebrew/bin:/usr/local/bin", ""));
      const p = Bun.spawnSync(argv, { env: { HOME: home, PATH: `${bin}:/usr/bin:/bin` } });
      const b64 = (x: Uint8Array) => Buffer.from(x).toString("base64");
      return { code: p.exitCode, stdout: b64(p.stdout), stderr: b64(p.stderr) };
    },
  };
  const made = () => readdirSync(dir).filter((f) => f !== "assistant.md").map((f) => readFileSync(join(dir, f), "utf8"));
  return { hub, made };
}
const commandOf = (file: string) => /^command:(.*)$/m.exec(file)?.[1] ?? "";

test("the Assistant runs the agent its settings choose, with its model, effort and permissions", async () => {
  const { hub, made } = machine(["codex"]);
  const t = await execTemplate(hub, "assistant", null, { agent: "codex", model: "gpt-5.5", effort: "high", fast: false, perm: "full" });
  const [file] = made();
  expect(commandOf(file)).toContain("set -- codex --no-daemon -m gpt-5.5");
  expect(commandOf(file)).toContain("--dangerously-bypass-approvals-and-sandbox");
  expect(commandOf(file)).not.toMatch(/set -- claude/);
  expect(t.words).toBe("You are the Assistant.");
});

test("a machine with Claude alone announces the fallback", async () => {
  const { hub, made } = machine(["claude"]);
  const t = await execTemplate(hub, "assistant", null, null);
  expect(t.labels.join(" ")).toContain("shepherdr.fallback=");
  expect(commandOf(made()[0])).toContain("Using Claude Code");
  expect(commandOf(made()[0])).toMatch(/set -- claude.*; .*shepherdr-mcp --wrap .*exec "\$@"$/);
});

test("only an unconfigured start can use another CLI", async () => {
  const a = machine(["claude"]);
  await expect(execTemplate(a.hub, "assistant", null, { agent: "codex", perm: "read-only" })).rejects.toThrow("Codex isn't installed");
  expect(a.made()).toEqual([]);
  const b = machine([]);
  await expect(execTemplate(b.hub, "assistant", null, { agent: "codex", perm: "full" })).rejects.toThrow("Codex isn't installed on this computer");
  expect(b.made()).toEqual([]);
});

test("an Assistant without a pick starts with the displayed permission", async () => {
  const file = join(mkdtempSync(join(tmpdir(), "shep-perm-")), "settings.json");
  const old = process.env.SHEPHERDR_TASK_SETTINGS;
  process.env.SHEPHERDR_TASK_SETTINGS = file;
  try {
    const a = machine(["codex"]);
    await execTemplate(a.hub, "assistant", null);
    expect(commandOf(a.made()[0])).toContain("-s workspace-write -a on-request");
    writeFileSync(file, JSON.stringify({ everywhere: { agents: { codex_perm: "read-only" } } }));
    const b = machine(["codex"]);
    await execTemplate(b.hub, "assistant", null);
    expect(commandOf(b.made()[0])).toContain("-s read-only -a on-request");
    await expect(execTemplate(machine(["claude"]).hub, "assistant", null)).rejects.toThrow("Codex isn't installed");
  } finally {
    if (old === undefined) delete process.env.SHEPHERDR_TASK_SETTINGS;
    else process.env.SHEPHERDR_TASK_SETTINGS = old;
  }
});
