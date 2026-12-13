import { assert, mountWorker, mockHost, test } from 'orca/testing'
import * as workerModule from './worker.mjs'

const hook = 'agent.launch.before' as const
const mapCommand = 'spellbook.map-project-profile'
const event = {
  agent: 'claude',
  workspaceId: 'workspace-1',
  workspaceKind: 'worktree' as const,
  command: 'claude',
  env: { KEEP: 'yes' },
}

function mountLaunchWorker(host: ReturnType<typeof mockHost>) {
  return mountWorker(workerModule, { host, hooks: [hook], commands: [mapCommand] })
}

test('passes launches for agents outside Claude and Codex without looking up a workspace', async () => {
  const host = mockHost({ capabilities: ['workspace:read'] })
  const worker = await mountLaunchWorker(host)
  const other = { ...event, agent: 'gemini' }

  const decision = await worker.hooks.fire(hook, other)

  assert.deepEqual(decision, { kind: 'continue', event: other })
  assert.deepEqual(host.calls, [])
})

test('passes launches from WSL workspaces unchanged', async () => {
  const host = mockHost({
    capabilities: ['workspace:read'],
    results: {
      'workspace.list': {
        workspaces: [{
          id: event.workspaceId,
          kind: 'worktree',
          name: 'linux checkout',
          path: '\\\\wsl.localhost\\Ubuntu\\home\\repo',
          branch: 'main',
          hostId: 'local',
        }],
        truncated: false,
      },
    },
  })
  const worker = await mountLaunchWorker(host)

  const decision = await worker.hooks.fire(hook, event)

  assert.deepEqual(decision, { kind: 'continue', event })
  assert.equal(host.callsOf('workspace.list').length, 1)
})

test('passes launches for non-local hosts unchanged', async () => {
  const host = mockHost({
    capabilities: ['workspace:read'],
    results: {
      'workspace.list': {
        workspaces: [{
          id: event.workspaceId,
          kind: 'worktree',
          name: 'remote checkout',
          path: '/workspace/repo',
          branch: 'main',
          hostId: 'ssh:remote',
        }],
        truncated: false,
      },
    },
  })
  const worker = await mountLaunchWorker(host)

  const decision = await worker.hooks.fire(hook, event)

  assert.deepEqual(decision, { kind: 'continue', event })
  assert.equal(host.callsOf('workspace.list').length, 1)
})

test('matches composite launch workspace ids to listed paths when row ids differ', () => {
  const workspace = {
    id: 'listed-workspace-id',
    projectId: 'repo-1',
    kind: 'worktree',
    path: '/fixture/game',
    branch: null,
    hostId: 'local',
  }
  const found = workerModule.findWorkspaceForEvent({ workspaces: [workspace] }, {
    ...event,
    workspaceId: 'repo-1::/fixture/game',
    workspaceKind: 'folder',
  })

  assert.equal(found, workspace)
})

test('mapped launches merge only the resolved runtime variables into the existing environment', () => {
  const decision = workerModule.applyResolution(
    event,
    (updated) => ({ kind: 'continue', event: updated }),
    { mapped: true, env: { CLAUDE_CONFIG_DIR: '/runtime/claude/work/vanilla' } },
  )

  assert.deepEqual(decision, {
    kind: 'continue',
    event: {
      ...event,
      env: { KEEP: 'yes', CLAUDE_CONFIG_DIR: '/runtime/claude/work/vanilla' },
    },
  })
})

test('unmapped launches keep their original environment', () => {
  const decision = workerModule.applyResolution(
    event,
    (updated) => ({ kind: 'continue', event: updated }),
    { mapped: false, env: {} },
  )

  assert.deepEqual(decision, { kind: 'continue', event })
})

test('prefers a configured absolute executable', async () => {
  const checked: string[] = []
  const executable = await workerModule.chooseExecutable('/fixture/bin/spellbook', {
    homeDirectory: '/fixture/home',
    isRunnable: async (path: string) => {
      checked.push(path)
      return true
    },
  })

  assert.equal(executable, '/fixture/bin/spellbook')
  assert.deepEqual(checked, ['/fixture/bin/spellbook'])
})

test('reads spellbookPath from plugin settings and invokes that executable', async () => {
  const calls: string[] = []
  const result = await workerModule.resolveForWorkspace({
    settings: { get: async (key: string) => {
      assert.equal(key, 'spellbookPath')
      return '/fixture/bin/spellbook'
    } },
    log: () => assert.fail('successful resolution must not log'),
  }, '/fixture/project', {
    homeDirectory: '/fixture/home',
    isRunnable: async (path: string) => path === '/fixture/bin/spellbook',
    execFile: (executable: string, args: string[], _options: object,
      callback: (error: Error | null, stdout?: string) => void) => {
      calls.push(executable, ...args)
      callback(null, JSON.stringify({ mapped: false, env: {} }))
    },
  })

  assert.deepEqual(result, { mapped: false, env: {} })
  assert.deepEqual(calls, ['/fixture/bin/spellbook', 'orca-project', 'resolve', '/fixture/project'])
})

test('rejects relative and missing configured executables', async () => {
  await assert.rejects(workerModule.chooseExecutable('bin/spellbook', {
    isRunnable: async () => true,
  }), /invalid Spellbook executable setting/)
  await assert.rejects(workerModule.chooseExecutable('/fixture/missing-spellbook', {
    isRunnable: async () => false,
  }), /invalid Spellbook executable setting/)
})

test('uses the default home location before PATH', async () => {
  const executable = await workerModule.chooseExecutable('', {
    homeDirectory: '/fixture/home',
    isRunnable: async (path: string) => path === '/fixture/home/.spellbook/engine/spellbook',
  })

  assert.equal(executable, '/fixture/home/.spellbook/engine/spellbook')
})

test('falls back to the spellbook command on PATH when the default is absent', async () => {
  const executable = await workerModule.chooseExecutable('', {
    homeDirectory: '/fixture/home',
    isRunnable: async () => false,
  })

  assert.equal(executable, 'spellbook')
})

test('logs a sanitized exec stage and leaves resolution unchanged when executable is missing', async () => {
  const logs: string[] = []
  const calls: string[] = []
  const result = await workerModule.resolveForWorkspace({
    settings: { get: async (key: string) => {
      assert.equal(key, 'spellbookPath')
      return ''
    } },
    log: (message: string) => logs.push(message),
  }, '/fixture/project', {
    homeDirectory: '/fixture/home',
    isRunnable: async () => false,
    execFile: (executable: string, _args: string[], _options: object, callback: (error: Error) => void) => {
      calls.push(executable)
      const error = Object.assign(new Error('secret /fixture/path and stderr content'), {
        code: 'ENOENT',
        signal: 'SIGTERM',
        stderr: 'secret output',
      })
      callback(error)
    },
  })

  assert.equal(result, null)
  assert.deepEqual(calls, ['spellbook'])
  assert.deepEqual(logs, [
    'Spellbook project resolution failed; stage=exec-error:ENOENT code=ENOENT exit=none signal=SIGTERM; launch unchanged.',
  ])
})

test('shell-quotes the executable and workspace path for the mapping command', () => {
  assert.equal(
    workerModule.mappingCommand('/fixture/My Spellbook/engine/spellbook', "/fixture/O'Brien Repo; echo unsafe"),
    "'/fixture/My Spellbook/engine/spellbook' orca-project set '/fixture/O'\\''Brien Repo; echo unsafe' '<profile>'",
  )
})

test('stages the command in a new terminal without executing it', async () => {
  const calls: { method: string; params: Record<string, unknown> }[] = []
  const workspacePath = "/fixture/O'Brien Repo"
  const workspaceId = `repo-1::${workspacePath}`
  const executable = '/fixture/My Spellbook/engine/spellbook'
  const orca = {
    host: {
      call: async (method: string, params: Record<string, unknown>) => {
        calls.push({ method, params })
        if (method === 'workspace.readContext') return { workspaceId }
        if (method === 'workspace.list') return {
          workspaces: [{
            id: 'listed-workspace-id',
            projectId: 'repo-1',
            kind: 'worktree',
            path: workspacePath,
            hostId: 'local',
          }],
          truncated: false,
        }
        if (method === 'terminal.create') return { terminalId: 'terminal-1' }
        if (method === 'terminal.sendText') return { accepted: true }
        return null
      },
    },
    settings: { get: async (key: string) => {
      assert.equal(key, 'spellbookPath')
      return executable
    } },
    log: () => assert.fail('successful staging must not log'),
  }

  const staged = await workerModule.stageMappingCommand(orca, {
    isRunnable: async (path: string) => path === executable,
  })

  assert.equal(staged, true)
  const create = calls.find((call) => call.method === 'terminal.create')
  const send = calls.find((call) => call.method === 'terminal.sendText')
  assert.ok(create)
  assert.ok(send)
  assert.equal(create.params.command, undefined)
  assert.deepEqual(send.params, {
    terminalId: 'terminal-1',
    text: workerModule.mappingCommand(executable, workspacePath),
    enter: false,
  })
  assert.equal((send.params.text as string).endsWith('\n'), false)
})

test('does not open a terminal when the current workspace is missing from the list', async () => {
  const calls: string[] = []
  const orca = {
    host: {
      call: async (method: string) => {
        calls.push(method)
        if (method === 'workspace.readContext') return { workspaceId: event.workspaceId }
        if (method === 'workspace.list') return { workspaces: [], truncated: false }
        return null
      },
    },
    settings: { get: async () => assert.fail('missing workspace must not resolve the executable') },
    log: () => assert.fail('missing workspace must not log'),
  }

  const staged = await workerModule.stageMappingCommand(orca)

  assert.equal(staged, false)
  assert.deepEqual(calls, ['workspace.readContext', 'workspace.list'])
})
