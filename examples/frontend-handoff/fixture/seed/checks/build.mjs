import { mkdtemp, readFile, rm } from "node:fs/promises";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { pathToFileURL } from "node:url";

const toolchain = JSON.parse(await readFile("toolchain.json", "utf-8"));
const requireLocal = createRequire(join(toolchain.renderer, "package.json"));
const { build } = await import(pathToFileURL(requireLocal.resolve("vite")));
const target = process.argv[2] ? resolve(process.argv[2]) : await mkdtemp(join(tmpdir(), "queue-build-"));

try {
  await build({
    root: process.cwd(),
    configFile: false,
    logLevel: "warn",
    resolve: {
      alias: Object.fromEntries(
        ["react", "react-dom"].map(name => [name, dirname(requireLocal.resolve(name + "/package.json"))]),
      ),
    },
    build: { outDir: target, emptyOutDir: true },
  });
  console.log("Vite production build passed");
} finally {
  if (!process.argv[2]) await rm(target, { recursive: true, force: true });
}
