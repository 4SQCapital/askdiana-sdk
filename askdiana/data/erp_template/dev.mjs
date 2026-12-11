// npm run dev: a preview with hot reload, and static/ rebuilt on every save for askdiana dev.
import { spawn } from "node:child_process";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";

const require = createRequire(import.meta.url);
const vite = join(dirname(require.resolve("vite/package.json")), "bin", "vite.js");

const children = [[], ["build", "--watch"]].map((args) =>
  spawn(process.execPath, [vite, ...args, "--clearScreen", "false"], { stdio: "inherit" }),
);

// If one stops, stop the other too.
for (const child of children) {
  child.on("exit", (code) => {
    for (const other of children) other.kill();
    process.exitCode ||= code ?? 0;
  });
}
