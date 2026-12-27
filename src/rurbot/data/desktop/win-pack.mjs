// SPDX-FileCopyrightText: 2026 rurbot contributors
// SPDX-License-Identifier: GPL-3.0-or-later
// Package Hermes' desktop app for Windows x64 on a Linux host. Usage: node win-pack.mjs <hermes checkout>
//
// The steps are the ones `pnpm run build` and `pnpm run builder --dir` take, using Hermes' own modules.
// Two of them insist on a Windows host, so they are done here: fetching get-windows' prebuilt binding for
// win32, and compiling the small C# keyboard helper (with Mono instead of the .NET Framework's compiler).
import { execFileSync, spawnSync } from 'node:child_process'
import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { dirname, join, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'

const repo = resolve(process.argv[2])
const app = join(repo, 'apps/desktop')
const scripts = join(app, 'scripts')
const nativeDeps = join(app, 'build/native-deps-win32-x64')
const output = join(app, 'build/rurbot-windows') // not release/, where the Linux build looks for its own app
const target = { platform: 'win32', arch: 'x64' }
const load = file => import(pathToFileURL(file).href)
const node = (file, args = [], env = process.env) =>
  execFileSync(process.execPath, [file, ...args], { cwd: app, env, stdio: 'inherit' })

const staging = await load(join(scripts, 'stage-native-deps.mjs'))
const { recordNativeInputs } = await load(join(scripts, 'prepared-native-deps.mjs'))
const { pinnedPackageRoot } = await load(join(scripts, 'prepare-packaging-tools.mjs'))

node(join(scripts, 'assert-root-install.mjs'))
node(join(scripts, 'write-build-stamp.mjs'))

// native modules for win32-x64: node-pty ships them in its package, get-windows downloads them
rmSync(nativeDeps, { recursive: true, force: true })
mkdirSync(nativeDeps, { recursive: true })
staging.stageNodePty({ ...target, source: repo, out: nativeDeps })
const windowsRoot = dirname(createRequire(join(app, 'package.json')).resolve('get-windows'))
const spawn = (command, [preGyp], options) => spawnSync(command,
  [preGyp, 'install', '--target_platform=win32', '--target_arch=x64', '--target_libc=unknown'], options)
staging.stageGetWindowsInto(windowsRoot, join(nativeDeps, 'get-windows'),
  { ...target, install: () => staging.installGetWindowsNativeBinding(windowsRoot, { spawn }) })
if (!existsSync(join(nativeDeps, 'get-windows/lib/binding'))) throw new Error('get-windows has no win32-x64 binding')

const { hudModifierBinaryRelativePath } = await load(join(scripts, 'build-hud-modifier-monitor.mjs'))
const helper = join(nativeDeps, hudModifierBinaryRelativePath(target.platform, target.arch))
mkdirSync(dirname(helper), { recursive: true })
execFileSync('mcs', ['-nologo', '-target:exe', '-platform:x64', '-optimize+', '-r:System.Windows.Forms.dll',
  `-out:${helper}`, join(app, 'electron/native/hud-modifier-monitor-win.cs'),
  join(app, 'electron/native/hud-modifier-gesture.cs')], { stdio: 'inherit' })
recordNativeInputs({ source: repo, out: nativeDeps, ...target })

node(join(repo, 'scripts/build/desktop.mjs'), ['--source', repo, '--icons', repo,
  '--stamp', join(app, 'build/install-stamp.json'), '--native-deps', nativeDeps, '--out', join(app, 'dist'),
  '--platform', 'win32'])

// electron-builder itself: it downloads the Windows Electron and writes the icon into it. Hermes' own extra icon
// stamp needs Wine and only warns without it; the check at the end makes sure the icon is there anyway.
const builder = pinnedPackageRoot(repo, 'electron-builder')
const bin = createRequire(join(builder, 'package.json'))('./package.json').bin['electron-builder']
rmSync(output, { recursive: true, force: true })
execFileSync(process.execPath, ['--import', pathToFileURL(join(scripts, 'patch-electron-builder-copy.mjs')).href,
  join(builder, bin), '--win', '--x64', '--dir', '--publish', 'never', '--config', 'electron-builder.config.cjs',
  `-c.directories.output=${output}`],
  { cwd: app, stdio: 'inherit', env: { ...process.env, HERMES_PREPARED_NATIVE_DEPS: nativeDeps,
    NODE_OPTIONS: `${process.env.NODE_OPTIONS ?? ''} --max-old-space-size=8192`.trim() } })

// The file stays Hermes.exe (rurbot and Hermes look for that name); Task Manager and the taskbar say rurbot.
const exe = join(output, 'win-unpacked', 'Hermes.exe')
const resedit = createRequire(join(pinnedPackageRoot(repo, 'app-builder-lib'), 'package.json')).resolve('resedit')
const ResEdit = await load(resedit)
const { NtExecutable, NtExecutableResource, Resource } = ResEdit.NtExecutable ? ResEdit : ResEdit.default
const program = NtExecutable.from(readFileSync(exe), { ignoreCert: true })
const resources = NtExecutableResource.from(program)
for (const info of Resource.VersionInfo.fromEntries(resources.entries)) {
  for (const language of info.getAllLanguagesForStringValues()) {
    info.setStringValues(language, { ProductName: 'rurbot', FileDescription: 'rurbot' })
  }
  info.outputToResourceEntries(resources.entries)
}
resources.outputResource(program)
writeFileSync(exe, Buffer.from(program.generate()))

// Hermes treats a failed icon stamp as cosmetic; a download with the stock Electron icon is not acceptable here
const ico = readFileSync(join(app, 'assets/icon.ico'))
const packed = readFileSync(exe)
for (let i = 0; i < ico.readUInt16LE(4); i++) {
  const size = ico.readUInt32LE(6 + i * 16 + 8)
  const offset = ico.readUInt32LE(6 + i * 16 + 12)
  if (!packed.includes(ico.subarray(offset, offset + size))) throw new Error('Hermes.exe did not get rurbot\'s icon')
}
