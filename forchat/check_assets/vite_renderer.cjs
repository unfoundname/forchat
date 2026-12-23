const fs = require('node:fs');
const path = require('node:path');
const { createRequire } = require('node:module');
const { pathToFileURL } = require('node:url');

const wasmPackage = '@rollup/wasm-node';

function insideModules(candidate, name, modules) {
  const file = fs.realpathSync(candidate);
  const relative = path.relative(fs.realpathSync(modules), file);
  if (path.isAbsolute(relative) || relative.split(path.sep)[0] === '..') {
    throw new Error(`${name} resolved outside the isolated dependency copy`);
  }
  return file;
}

function resolveInsideModules(loader, name, modules) {
  return insideModules(loader.resolve(name), name, modules);
}

function resolveManifest(loader, name, modules) {
  const request = `${name}/package.json`;
  try {
    return resolveInsideModules(loader, request, modules);
  } catch (error) {
    if (error.code !== 'ERR_PACKAGE_PATH_NOT_EXPORTED') throw error;
  }

  // Resolve the public entry first, so pnpm's nested dependency copy is respected.
  const root = fs.realpathSync(modules);
  const entry = resolveInsideModules(loader, name, root);
  for (let directory = path.dirname(entry); directory !== root; directory = path.dirname(directory)) {
    const candidate = path.join(directory, 'package.json');
    if (!fs.existsSync(candidate)) continue;
    const file = insideModules(candidate, request, root);
    if (JSON.parse(fs.readFileSync(file, 'utf8')).name === name) return file;
  }
  throw new Error(`Could not locate ${request} inside the isolated dependency copy`);
}

function useRollupWasm(modules, viteEntry) {
  if (process.platform !== 'win32') return;
  const manifest = path.resolve(modules, '../package.json');
  const project = JSON.parse(fs.readFileSync(manifest, 'utf8'));
  if (!Object.hasOwn(project.dependencies ?? {}, wasmPackage) &&
      !Object.hasOwn(project.devDependencies ?? {}, wasmPackage)) return;

  const viteRequire = createRequire(viteEntry);
  let rollupManifest;
  try {
    rollupManifest = resolveManifest(viteRequire, 'rollup', modules);
  } catch (error) {
    // Newer Vite versions may use another bundler entirely.
    if (error.code === 'MODULE_NOT_FOUND') return;
    throw error;
  }
  const rollup = JSON.parse(fs.readFileSync(rollupManifest, 'utf8'));
  const wasmManifest = resolveManifest(createRequire(manifest), wasmPackage, modules);
  const wasm = JSON.parse(fs.readFileSync(wasmManifest, 'utf8'));
  if (rollup.name !== 'rollup' || wasm.name !== wasmPackage ||
      typeof rollup.version !== 'string' || !rollup.version || rollup.version !== wasm.version) {
    throw new Error(`Vite Rollup ${rollup.version} requires a matching ${wasmPackage} version (found ${wasm.version})`);
  }
  const bridge = resolveInsideModules(createRequire(rollupManifest), './dist/native.js', modules);
  const portable = resolveInsideModules(createRequire(wasmManifest), './dist/native.js', modules);
  // This dependency copy belongs to the frozen candidate's private build directory.
  // Select the declared portable backend before Vite has a chance to load Rollup.
  fs.writeFileSync(bridge, `module.exports = require(${JSON.stringify(portable)});\n`, 'utf8');
  console.log(`Rollup renderer backend: ${wasmPackage}@${wasm.version}`);
}

async function buildRenderer(configFile, dependencyDirectory) {
  const config = path.resolve(configFile);
  const modules = path.resolve(dependencyDirectory);
  const viteEntry = path.join(modules, 'vite/dist/node/index.js');
  useRollupWasm(modules, viteEntry);
  const vite = await import(pathToFileURL(viteEntry).href);
  const outDir = path.resolve('../web');
  if (path.basename(config).startsWith('electron.vite.config.')) {
    const loaded = await vite.loadConfigFromFile({ command: 'build', mode: 'production' }, config);
    if (!loaded?.config?.renderer) throw Error('missing renderer config');
    const { renderer } = loaded.config;
    return vite.build({ ...renderer, configFile: false, build: { ...renderer.build, outDir } });
  }
  return vite.build({ configFile: config, build: { outDir } });
}

buildRenderer(...process.argv.slice(2)).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
