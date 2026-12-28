// SPDX-FileCopyrightText: 2026 rurbot contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// The rurbot page in the app: health, backups, updates and recent changes, in plain words, with the
// everyday fixes as buttons. Everything goes through rurbot's backend (dashboard/plugin_api.py), which
// runs `rurbot panel`; nothing here needs the AI. Plain ESM with jsx() calls: the app loads it as is.
import { Button, host, ROUTES_AREA, SIDEBAR_NAV_AREA } from '@hermes/plugin-sdk'
import { useCallback, useEffect, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const MARK = { ok: '✓', warn: '!', fail: '✗' }
const TONE = { ok: 'text-(--ui-text-tertiary)', warn: 'text-amber-600', fail: 'text-red-600' }
const FIX_LABEL = {
  'memory-start': 'Start memory',
  backup: 'Back up now',
  snapshot: 'Save a snapshot'
}

// the backend's own words, without the app's transport prefix ("Error invoking remote method … 502: {…}")
function errorText(e) {
  const raw = (e && (e.detail || e.message)) || String(e)
  const m = /"detail"\s*:\s*"((?:[^"\\]|\\.)*)"/.exec(raw)
  return m ? m[1].replace(/\\"/g, '"') : raw.replace(/^Error invoking remote method '[^']*': (Error: )?/, '')
}

function Section({ title, children }) {
  return jsxs('section', {
    className: 'flex flex-col gap-2 rounded-lg border border-(--ui-border) p-4',
    children: [jsx('h2', { className: 'text-sm font-medium', children: title }), children]
  })
}

function Line({ children, tone }) {
  return jsx('div', { className: `flex items-center gap-2 text-sm ${tone || ''}`, children })
}

function RurbotPage({ ctx }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [job, setJob] = useState(null)
  const [sure, setSure] = useState('')

  const load = useCallback(() => {
    ctx
      .rest('/overview', { timeoutMs: 180000 })
      .then(d => {
        setData(d)
        setJob(d.job && d.job.action ? d.job : null)
        setError('')
      })
      .catch(e => setError(errorText(e)))
  }, [ctx])

  useEffect(load, [load])

  // while rurbot isn't answering, try again by itself (it may be starting, or Repair may have fixed it)
  useEffect(() => {
    if (!error || data) return undefined
    const t = setTimeout(load, 10000)
    return () => clearTimeout(t)
  }, [error, data, load])

  // follow a running job, then refresh what the page shows
  useEffect(() => {
    if (!job || job.state !== 'running') return undefined
    const t = setInterval(() => {
      ctx
        .rest('/job')
        .then(j => {
          setJob(j)
          if (j.state !== 'running') {
            host.notify({ kind: j.state === 'done' ? 'success' : 'error',
              message: `${j.label}: ${j.state === 'done' ? 'done' : 'didn’t work'}` })
            load()
          }
        })
        .catch(() => {})
    }, 2000)
    return () => clearInterval(t)
  }, [ctx, job, load])

  const run = (action, arg = '') => {
    setSure('')
    ctx
      .rest('/start', { method: 'POST', body: { action, arg } })
      .then(j => setJob(j))
      .catch(e => host.notify({ kind: 'error', message: errorText(e) }))
  }
  const busy = !!(job && job.state === 'running')

  if (error && !data) {
    return jsx('div', {
      className: 'flex flex-1 min-h-0 flex-col gap-3 overflow-auto p-6 text-sm',
      children: [
        jsx('p', { key: 'e', children: `rurbot didn’t answer: ${error}` }),
        jsx('p', { key: 'r', children: 'Close the app and open “rurbot Repair” from the menu to check and fix it.' }),
        jsx(Button, { key: 'b', onClick: load, children: 'Try again' })
      ]
    })
  }
  if (!data) return jsx('div', { className: 'p-6 text-sm', children: 'Checking…' })

  const bad = data.checks.filter(c => c.status !== 'ok')
  const b = data.backup
  const ai = data.checks.find(c => c.name === 'AI service')
  const openRepair = section => ctx
    .rest('/open-repair', { method: 'POST', body: { section } })
    .then(() => host.notify({ kind: 'info', message: 'rurbot Repair is opening in your web browser' }))
    .catch(e => host.notify({ kind: 'error', message: errorText(e) }))
  return jsxs('div', {
    className: 'flex flex-1 min-h-0 flex-col gap-4 overflow-auto p-6',
    children: [
      jsx('h1', {
        className: 'text-lg font-medium',
        children: bad.length ? `${data.name}: ${bad.length} thing${bad.length > 1 ? 's' : ''} need attention`
          : `${data.name} is working`
      }),
      ai && ai.status !== 'ok' && jsxs(Section, {
        title: 'Choose your AI service',
        children: [
          jsx(Line, { children: 'Your assistant needs an AI service before it can answer. Choosing it takes a minute: '
            + 'pick one, sign in or paste a key, and rurbot tests it before switching.' }),
          jsx('div', { children: jsx(Button, { onClick: () => openRepair('ai'), children: 'Choose the AI service' }) })
        ]
      }),
      job && jsx(Section, {
        title: busy ? `${job.label}…` : `${job.label}: ${job.state === 'done' ? 'done' : 'didn’t work'}`,
        children: job.output && jsx('pre', {
          className: 'max-h-48 overflow-auto whitespace-pre-wrap text-xs text-(--ui-text-tertiary)',
          children: job.output.trim().split('\n').slice(-12).join('\n')
        })
      }),
      jsxs(Section, {
        title: 'Health',
        children: [
          ...data.checks.map(c => jsxs(Line, {
            tone: TONE[c.status],
            children: [
              jsx('span', { className: 'w-4', children: MARK[c.status] }),
              jsx('span', { className: 'w-40 shrink-0', children: c.name }),
              jsx('span', { className: 'flex-1', children: c.detail }),
              c.fix && FIX_LABEL[c.fix] && jsx(Button, { size: 'sm', disabled: busy, onClick: () => run(c.fix),
                children: FIX_LABEL[c.fix] }),
              c.fix && !FIX_LABEL[c.fix] && jsx(Button, { size: 'sm', variant: 'outline',
                onClick: () => openRepair(c.fix === 'setup' ? 'ai' : c.fix === 'restore' ? 'restore' : ''),
                children: 'Fix in rurbot Repair' })
            ]
          }, c.name)),
          jsx('div', { children: jsx(Button, { size: 'sm', variant: 'outline', disabled: busy, onClick: () => run('check'),
            children: 'Check everything again' }) })
        ]
      }),
      jsxs(Section, {
        title: 'Backup',
        children: [
          jsx(Line, { children: !b.on ? 'Backups aren’t set up yet. Ask your assistant to set them up.'
            : b.last ? `Last backup ${b.last.slice(0, 16).replace('T', ' ')} UTC${b.kind === 'partial' ? ' (partial)' : ''}. Daily at ${b.time}.`
              : 'No backup has succeeded yet.' }),
          b.error && jsx(Line, { tone: TONE.warn, children: `Last attempt: ${b.error}` }),
          b.on && jsx('div', { children: jsx(Button, { size: 'sm', disabled: busy, onClick: () => run('backup'),
            children: 'Back up now' }) })
        ]
      }),
      jsxs(Section, {
        title: 'Updates',
        children: [
          jsx(Line, { children: data.update.available
            ? 'An update is ready. To install it, close the app and open “rurbot Repair” from the menu.'
            : 'No update waiting.' }),
          jsx('div', { children: jsx(Button, { size: 'sm', variant: 'outline', disabled: busy,
            onClick: () => run('update-check'), children: 'Look for an update' }) })
        ]
      }),
      jsxs(Section, {
        title: 'Recent changes',
        children: data.changes.length === 0 ? jsx(Line, { children: 'Nothing to undo.' })
          : data.changes.map(c => jsxs(Line, {
            children: [
              jsx('span', { className: 'w-28 shrink-0 text-(--ui-text-tertiary)', children: c.when }),
              jsx('span', { className: 'flex-1', children: c.summary }),
              sure === c.id
                ? jsx(Button, { size: 'sm', variant: 'destructive', disabled: busy, onClick: () => run('undo', c.id),
                  children: 'Yes, undo it' })
                : jsx(Button, { size: 'sm', variant: 'outline', disabled: busy, onClick: () => setSure(c.id),
                  children: 'Undo' })
            ]
          }, c.id))
      }),
      jsx('p', { className: 'text-xs text-(--ui-text-tertiary)',
        children: 'If the app itself misbehaves, close it and open “rurbot Repair” from the menu: it works '
          + 'without the app and without the AI. In a chat, /rurbot shows this summary too.' }),
      jsxs('div', { className: 'flex flex-wrap gap-2', children: [
        jsx(Button, { size: 'sm', variant: 'outline', onClick: () => openRepair(''), children: 'Open rurbot Repair' }),
        jsx(Button, { size: 'sm', variant: 'outline', onClick: () => openRepair('report'), children: 'Report a problem' })
      ] })
    ]
  })
}

export default {
  id: 'rurbot',
  name: 'rurbot',
  register(ctx) {
    ctx.registerMany([
      { id: 'page', area: ROUTES_AREA, data: { path: '/rurbot' }, render: () => jsx(RurbotPage, { ctx }) },
      { id: 'nav', area: SIDEBAR_NAV_AREA, data: { path: '/rurbot', label: 'Health & backup', codicon: 'pulse' } }
    ])
  }
}
