import { mkdir, mkdtemp, readFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { spawn, spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const packageRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const smokeRoot = await mkdtemp(path.join(tmpdir(), 'stackemic-devtools-smoke-'))
const tarballDir = path.join(smokeRoot, 'tarball')
const installDir = path.join(smokeRoot, 'install')
await Promise.all([mkdir(tarballDir), mkdir(installDir)])

function run(command, args, cwd) {
  const result = spawnSync(command, args, { cwd, encoding: 'utf8', stdio: 'pipe' })
  if (result.status !== 0) throw new Error(`${command} ${args.join(' ')} failed:\n${result.stderr}`)
  return result.stdout.trim()
}

try {
  const packOutput = run('npm', ['pack', '--ignore-scripts', '--json', '--pack-destination', tarballDir], packageRoot)
  const packed = JSON.parse(packOutput.slice(packOutput.lastIndexOf('\n[') + 1))[0]
  const tarball = path.join(tarballDir, packed.filename)
  const packageJson = JSON.parse(await readFile(path.join(packageRoot, 'package.json'), 'utf8'))
  const packedPackageJson = JSON.parse(run('tar', ['-xOf', tarball, 'package/package.json'], packageRoot))
  if (packedPackageJson.dependencies && Object.values(packedPackageJson.dependencies).some((value) => String(value).startsWith('file:'))) {
    throw new Error('runtime dependencies contain a local path')
  }
  if (packedPackageJson.bin['stackemic-devtools'] !== './dist/server/cli.js') {
    throw new Error('unexpected executable path')
  }
  run('npm', ['init', '-y'], installDir)
  run('npm', ['install', '--engine-strict=false', '--ignore-scripts', '--no-audit', '--no-fund', '--offline', tarball], installDir)
  const bin = path.join(installDir, 'node_modules', '.bin', 'stackemic-devtools')
  const help = run(bin, ['--help'], installDir)
  if (help !== 'Usage: stackemic-devtools [--host HOST] [--port PORT] [--allow-remote]') throw new Error(`help failed: ${JSON.stringify(help)}`)
  if (run(bin, ['--version'], installDir) !== packageJson.version) throw new Error('version failed')
  const invalid = spawnSync(bin, ['--unknown'], { cwd: installDir, encoding: 'utf8', stdio: 'pipe' })
  if (invalid.status !== 2 || !invalid.stderr.includes('unknown option: --unknown')) {
    throw new Error(`invalid option handling failed: ${invalid.stderr}`)
  }

  const child = spawn(bin, ['--host', '127.0.0.1', '--port', '0'], { cwd: installDir, stdio: ['ignore', 'pipe', 'pipe'] })
  const output = await new Promise((resolve, reject) => {
    let text = ''
    const timer = setTimeout(() => reject(new Error('server did not start')), 10000)
    child.stdout.on('data', (chunk) => {
      text += chunk
      if (text.includes('listening on')) {
        clearTimeout(timer)
        resolve(text)
      }
    })
    child.on('error', reject)
  })
  const port = Number(String(output).match(/:(\d+)\s*$/m)?.[1])
  if (!port) throw new Error('server did not report port')
  const page = await fetch(`http://127.0.0.1:${port}/`)
  if (page.status !== 200 || !(await page.text()).includes('<div id="root">')) throw new Error('SPA request failed')
  const version = await fetch(`http://127.0.0.1:${port}/stackemic/version`)
  if (version.status !== 200 || (await version.json()).version !== packageJson.version) throw new Error('version endpoint failed')
  child.kill('SIGTERM')
  await new Promise((resolve) => child.once('exit', resolve))
} finally {
  await rm(smokeRoot, { recursive: true, force: true })
}
