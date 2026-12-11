import { execFile } from 'node:child_process'
import { constants } from 'node:fs'
import { access, stat } from 'node:fs/promises'
import { homedir } from 'node:os'
import { isAbsolute, join } from 'node:path'

const WORKSPACE_TIMEOUT_MS = 450
const SPELLBOOK_TIMEOUT_MS = 900
const CACHE_TTL_MS = 700
const MAX_CACHE_ENTRIES = 100
const cache = new Map()
const WSL_PATH = /^(?:\\\\wsl\.localhost\\|\\\\wsl\$\\|\/\/wsl\.localhost\/)/i
const MAP_COMMAND = 'spellbook.map-project-profile'
const MAP_FAILURE_LOG = 'Spellbook project command could not be staged.'
const SAFE_DIAGNOSTIC_CODE = /^[A-Za-z0-9_:-]{1,40}$/
const SAFE_ERROR_CODES = new Set([
  'ABORT_ERR', 'EACCES', 'ECONNREFUSED', 'ECONNRESET', 'EISDIR', 'EINVAL', 'EIO',
  'EMFILE', 'ENFILE', 'ENOENT', 'ENOTDIR', 'EPIPE', 'EPERM', 'ETIMEDOUT',
  'ERR_CHILD_PROCESS_STDIO_MAXBUFFER', 'ERR_INVALID_ARG_TYPE', 'ERR_INVALID_ARG_VALUE',
  'action_failed', 'cancelled', 'capability_denied', 'invalid_params', 'timeout', 'unavailable',
])
const SAFE_SIGNALS = new Set([
  'SIGABRT', 'SIGALRM', 'SIGBUS', 'SIGFPE', 'SIGHUP', 'SIGILL', 'SIGINT', 'SIGKILL',
  'SIGPIPE', 'SIGQUIT', 'SIGSEGV', 'SIGTERM', 'SIGUSR1', 'SIGUSR2',
])

async function isRunnableFile(path) {
  try {
    if (!(await stat(path)).isFile()) return false
    await access(path, constants.X_OK)
    return true
  } catch {
    return false
  }
}

export async function chooseExecutable(setting, {
  homeDirectory = homedir(),
  isAbsolutePath = isAbsolute,
  isRunnable = isRunnableFile,
} = {}) {
  if (setting !== undefined && setting !== null && typeof setting !== 'string') {
    throw new Error('invalid Spellbook executable setting')
  }
  const configured = typeof setting === 'string' ? setting.trim() : ''
  if (configured) {
    if (!isAbsolutePath(configured)) throw new Error('invalid Spellbook executable setting')
    if (!(await isRunnable(configured))) throw new Error('invalid Spellbook executable setting')
    return configured
  }

  const defaultPath = join(homeDirectory, '.spellbook', 'engine', 'spellbook')
  if (await isRunnable(defaultPath)) return defaultPath
  return 'spellbook'
}

function cached(key) {
  const entry = cache.get(key)
  if (!entry || entry.expiresAt <= Date.now()) {
    cache.delete(key)
    return undefined
  }
  return entry.value
}

function remember(key, value) {
  if (cache.size >= MAX_CACHE_ENTRIES) {
    const oldest = cache.keys().next().value
    if (oldest !== undefined) cache.delete(oldest)
  }
  cache.set(key, { value, expiresAt: Date.now() + CACHE_TTL_MS })
}

async function workspaces(orca) {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), WORKSPACE_TIMEOUT_MS)
  try {
    return await orca.host.call('workspace.list', {}, { signal: controller.signal })
  } finally {
    clearTimeout(timer)
  }
}

function safeCode(value) {
  return typeof value === 'string' && SAFE_DIAGNOSTIC_CODE.test(value) ? value : null
}

function logFailure(orca, stage, error = null, diagnostic = '') {
  const details = []
  const code = SAFE_ERROR_CODES.has(error?.code) ? error.code : null
  const exitCode = Number.isInteger(error?.exitCode)
    ? error.exitCode
    : Number.isInteger(error?.code) ? error.code : null
  const signal = SAFE_SIGNALS.has(error?.signal) ? error.signal : null

  if (code) details.push(`code=${code}`)
  details.push(`exit=${exitCode ?? 'none'}`)
  details.push(`signal=${signal ?? 'none'}`)
  if (typeof diagnostic === 'string' && /^[A-Za-z0-9=,._-]{1,160}$/.test(diagnostic)) {
    details.push(diagnostic)
  }

  const safeStage = safeCode(stage) ? stage : 'unknown'
  try {
    orca.log(`Spellbook project resolution failed; stage=${safeStage} ${details.join(' ')}; launch unchanged.`)
  } catch {
    // Logging must not change the launch decision.
  }
}

function isTimeout(error) {
  return error?.name === 'AbortError' || error?.killed === true ||
    ['ABORT_ERR', 'ETIMEDOUT', 'timeout', 'cancelled'].includes(error?.code)
}

function resolveSpellbook(executable, path, execute = execFile, onFailure = () => {}) {
  return new Promise((resolve) => {
    execute(executable, ['orca-project', 'resolve', path], {
      env: process.env,
      timeout: SPELLBOOK_TIMEOUT_MS,
      maxBuffer: 128 * 1024,
      windowsHide: true,
    }, (error, stdout) => {
      if (error) {
        const code = SAFE_ERROR_CODES.has(error.code) ? error.code : null
        const stage = isTimeout(error) ? 'timeout' : code ? `exec-error:${code}` : 'exec-error'
        onFailure(stage, error)
        return resolve(null)
      }
      try {
        const result = JSON.parse(stdout)
        if (!result || typeof result !== 'object' || typeof result.mapped !== 'boolean') {
          onFailure('parse')
          return resolve(null)
        }
        if (!result.mapped) return resolve({ mapped: false, env: {} })
        if (!result.env || typeof result.env !== 'object' || Array.isArray(result.env) ||
            !Object.values(result.env).every((value) => typeof value === 'string')) {
          onFailure('parse')
          return resolve(null)
        }
        return resolve({ mapped: true, env: result.env })
      } catch {
        onFailure('parse')
        return resolve(null)
      }
    })
  })
}

async function spellbookExecutable(orca, dependencies = {}) {
  const configured = await orca.settings.get('spellbookPath')
  return chooseExecutable(configured, dependencies)
}

export function findWorkspaceForEvent(listing, event) {
  const workspaces = Array.isArray(listing?.workspaces) ? listing.workspaces : []
  const exact = workspaces.find((item) => item?.id === event.workspaceId)
  if (exact) return exact

  const separator = typeof event.workspaceId === 'string'
    ? event.workspaceId.indexOf('::')
    : -1
  if (separator <= 0) return undefined

  const projectId = event.workspaceId.slice(0, separator)
  const workspacePath = event.workspaceId.slice(separator + 2)
  if (!isAbsolute(workspacePath)) return undefined

  const candidates = workspaces.filter((item) => item?.path === workspacePath &&
    ['local', null].includes(item.hostId))
  const projectCandidates = candidates.filter((item) => item.projectId === projectId)
  return projectCandidates.find((item) => item.kind === event.workspaceKind) ??
    projectCandidates[0] ?? candidates.find((item) => item.kind === event.workspaceKind) ??
    candidates[0]
}

function workspaceLookupDiagnostic(listing, event) {
  const rows = listing.workspaces
  const separator = typeof event.workspaceId === 'string'
    ? event.workspaceId.indexOf('::')
    : -1
  const path = separator > 0 ? event.workspaceId.slice(separator + 2) : ''
  const projectId = separator > 0 ? event.workspaceId.slice(0, separator) : ''
  const samePath = rows.filter((item) => item?.path === path)
  const sameKind = rows.filter((item) => item?.kind === event.workspaceKind)
  const local = rows.filter((item) => ['local', null].includes(item?.hostId))
  const exactId = rows.filter((item) => item?.id === event.workspaceId)
  const pathKind = samePath.filter((item) => item?.kind === event.workspaceKind)
  const pathLocal = samePath.filter((item) => ['local', null].includes(item?.hostId))
  const pathProject = samePath.filter((item) => item?.projectId === projectId)
  return `rows=${rows.length},truncated=${Boolean(listing.truncated)},pathMatches=${samePath.length},kindMatches=${sameKind.length},localRows=${local.length},idMatches=${exactId.length},pathKind=${pathKind.length},pathLocal=${pathLocal.length},pathProject=${pathProject.length}`
}

export function shellQuote(value) {
  return `'${String(value).replaceAll("'", "'\\''")}'`
}

export function mappingCommand(executable, workspacePath) {
  return `${shellQuote(executable)} orca-project set ${shellQuote(workspacePath)} '<profile>'`
}

export async function stageMappingCommand(orca, dependencies = {}) {
  const context = await orca.host.call('workspace.readContext', {})
  if (!context?.workspaceId) return false

  const listing = await orca.host.call('workspace.list', {})
  const workspace = findWorkspaceForEvent(listing, { workspaceId: context.workspaceId })
  if (!workspace || !['local', null].includes(workspace.hostId) ||
      typeof workspace.path !== 'string' || WSL_PATH.test(workspace.path)) {
    return false
  }

  const executable = await spellbookExecutable(orca, dependencies)
  const terminal = await orca.host.call('terminal.create', {
    workspaceId: workspace.id,
    title: 'Spellbook profile mapping',
  })
  if (!terminal?.terminalId) return false

  const command = mappingCommand(executable, workspace.path)
  const sent = await orca.host.call('terminal.sendText', {
    terminalId: terminal.terminalId,
    text: command,
    enter: false,
  })
  return sent?.accepted === true
}

export async function resolveForWorkspace(orca, path, dependencies = {}) {
  let stage = 'spellbook-setting'
  let logged = false
  try {
    const executable = await spellbookExecutable(orca, dependencies)
    stage = 'exec-error'
    const result = await resolveSpellbook(
      executable,
      path,
      dependencies.execFile ?? execFile,
      (failureStage, error) => {
        logged = true
        logFailure(orca, failureStage, error)
      },
    )
    if (result === null && !logged) logFailure(orca, 'parse')
    return result
  } catch (error) {
    logFailure(orca, stage, error)
    return null
  }
}

export function applyResolution(event, next, result) {
  if (!result?.mapped) return next(event)
  return next({ ...event, env: { ...event.env, ...result.env } })
}

export default function activate(orca) {
  orca.commands.register(MAP_COMMAND, async () => {
    try {
      await stageMappingCommand(orca)
    } catch {
      try {
        orca.log(MAP_FAILURE_LOG)
      } catch {
        // Logging must not change command handling.
      }
    }
  })

  orca.hooks.on('agent.launch.before', async (event, next) => {
    if (!event || !['claude', 'codex'].includes(String(event.agent).toLowerCase()) ||
        !event.workspaceId || !event.env || typeof event.env !== 'object') {
      return next(event)
    }

    let stage = 'workspace-list'
    try {
      const listing = await workspaces(orca)
      if (!Array.isArray(listing?.workspaces)) {
        logFailure(orca, 'workspace-list-shape')
        return next(event)
      }
      stage = 'workspace-lookup'
      const workspace = findWorkspaceForEvent(listing, event)
      if (!workspace) {
        logFailure(orca, 'workspace-not-found', null, workspaceLookupDiagnostic(listing, event))
        return next(event)
      }
      if (!['local', null].includes(workspace.hostId) ||
          typeof workspace.path !== 'string' || WSL_PATH.test(workspace.path)) {
        return next(event)
      }

      stage = 'workspace-resolution'
      const cacheKey = `${workspace.id ?? workspace.path}\0${workspace.path}`
      let result = cached(cacheKey)
      if (result === undefined) {
        result = await resolveForWorkspace(orca, workspace.path)
        if (result !== null) remember(cacheKey, result)
      }
      return applyResolution(event, next, result)
    } catch (error) {
      logFailure(orca, isTimeout(error) ? 'timeout' : stage, error)
      return next(event)
    }
  })
}
