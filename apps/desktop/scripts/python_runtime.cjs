// One Python selection for development, the frontend build and packaging.
const fs = require("node:fs");
const path = require("node:path");
const { spawnSync } = require("node:child_process");

function desktopPython(env) {
  if (env.FORCHAT_PYTHON) return env.FORCHAT_PYTHON;
  if (process.platform === "win32" && env.LOCALAPPDATA) {
    const root = path.join(env.LOCALAPPDATA, "ForChat", "runtime");
    const local = path.join(root, "python", "python.exe");
    if (fs.existsSync(local)) {
      // The Windows venv redirector would change supervised PIDs and require
      // isolated children to read pyvenv.cfg. Only import its dependency layer.
      const packages = path.join(root, "venv", "Lib", "site-packages");
      if (fs.existsSync(packages)) {
        env.PYTHONPATH = [packages, env.PYTHONPATH].filter(Boolean).join(path.delimiter);
      }
      env.PYTHONNOUSERSITE = "1";
      env.PYTHONUTF8 = "1";
      return local;
    }
  }
  return "python";
}

module.exports = { desktopPython };

if (require.main === module) {
  const env = { ...process.env };
  const child = spawnSync(desktopPython(env), ["-B", path.join(__dirname, "build_sidecar.py"), ...process.argv.slice(2)],
    { env, stdio: "inherit", windowsHide: true });
  if (child.error) console.error(child.error.message);
  process.exitCode = child.status ?? 1;
}
