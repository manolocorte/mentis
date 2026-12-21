import { useEffect, useState } from 'react'
import { Trash2 } from 'lucide-react'
import { addPolicy, deletePolicy, getHookTypes, listPolicies, setPolicyStatus } from '../api/client'
import type { HookType, Policy } from '../api/types'

const KIND = { rule: 'Rule', hook: 'Hook', skill: 'Skill' } as const

// Approve / reject a proposal. Shared with the chat's approval card.
export function ProposalActions({ p, onDone }: { p: Policy; onDone: (status: 'active' | 'rejected') => void }) {
  const [busy, setBusy] = useState(false)
  async function act(status: 'active' | 'rejected') {
    setBusy(true)
    try {
      await setPolicyStatus(p.id, status)
      onDone(status)
    } finally {
      setBusy(false)
    }
  }
  return (
    <span className="flex gap-2">
      <button disabled={busy} onClick={() => act('active')}
        className="rounded bg-mentis-700 px-2.5 py-1 text-xs text-white hover:bg-mentis-800 disabled:opacity-50">Approve</button>
      <button disabled={busy} onClick={() => act('rejected')}
        className="rounded border border-stone-300 dark:border-stone-700 px-2.5 py-1 text-xs text-stone-600 dark:text-stone-300 hover:border-red-400 hover:text-red-600 disabled:opacity-50">Reject</button>
    </span>
  )
}

export function PolicyLine({ p }: { p: Policy }) {
  return (
    <>
      <p className="text-[0.92rem] text-stone-800 dark:text-stone-100 leading-snug">
        <span className="font-mono text-[0.7rem] uppercase text-mentis-700 dark:text-mentis-300 mr-2">{KIND[p.kind]}</span>
        {p.title}
      </p>
      {p.body !== p.title && <p className="text-sm text-stone-600 dark:text-stone-400 mt-1 whitespace-pre-wrap">{p.body}</p>}
      <p className="font-mono text-[0.7rem] text-stone-500 mt-1">
        {p.global ? 'all projects' : 'this project'} · by {p.author === 'agent' ? 'Mentis' : 'you'} · {new Date(p.created_at * 1000).toLocaleDateString()}
        {p.status === 'off' && ' · off'}
      </p>
      {p.tainted && p.status === 'proposed' && (
        <p className="text-xs text-amber-700 dark:text-amber-400 mt-1">
          Proposed in a turn that read external web content. Check that it is what you asked for.
        </p>
      )}
    </>
  )
}

export default function RulesPanel({ projectId }: { projectId: string }) {
  const [items, setItems] = useState<Policy[]>([])
  const [types, setTypes] = useState<HookType[]>([])
  const [kind, setKind] = useState<'rule' | 'hook' | 'skill'>('hook')
  const [hookType, setHookType] = useState('')
  const [value, setValue] = useState('')
  const [title, setTitle] = useState('')
  const [body, setBody] = useState('')
  const [global, setGlobal] = useState(false)
  const [error, setError] = useState('')

  const reload = () => listPolicies(projectId).then((r) => setItems(r.policies))
  useEffect(() => {
    reload()
    getHookTypes().then((r) => { setTypes(r.types); setHookType(r.types[0]?.type ?? '') })
  }, [projectId])

  async function add(e: React.FormEvent) {
    e.preventDefault()
    setError('')
    try {
      await addPolicy(projectId, { kind, title, body, hook_type: hookType, value, scope: global ? 'global' : 'project' })
      setValue(''); setTitle(''); setBody('')
      reload()
    } catch (err) {
      setError(String(err).replace(/^Error: \d+: /, ''))
    }
  }

  const pending = items.filter((p) => p.status === 'proposed')
  const rest = items.filter((p) => p.status !== 'proposed')
  const example = types.find((t) => t.type === hookType)?.example
  const field = 'rounded border border-stone-300 dark:border-stone-700 bg-white dark:bg-stone-900 px-2 py-1.5 text-sm'

  return (
    <div className="h-full overflow-y-auto px-10 py-8">
      <h2 className="font-serif text-2xl text-stone-900 dark:text-stone-50">Rules &amp; hooks</h2>
      <p className="text-sm text-stone-500 mt-1 mb-6 max-w-2xl">
        Rules are instructions Mentis always follows. Hooks are checks enforced in code, so they cannot be skipped. Skills are saved procedures.
        Mentis can propose any of these, but only you can approve them.
      </p>

      {pending.length > 0 && (
        <section className="mb-8 max-w-3xl">
          <h3 className="font-mono text-xs uppercase tracking-wide text-amber-700 dark:text-amber-400 mb-2">Waiting for your approval</h3>
          <ul className="divide-y divide-stone-200 dark:divide-stone-800 border-y border-amber-300 dark:border-amber-800">
            {pending.map((p) => (
              <li key={p.id} className="py-3 flex gap-3">
                <div className="flex-1"><PolicyLine p={p} /></div>
                <ProposalActions p={p} onDone={reload} />
              </li>
            ))}
          </ul>
        </section>
      )}

      <ul className="max-w-3xl divide-y divide-stone-200 dark:divide-stone-800 border-y border-stone-200 dark:border-stone-800 mb-8">
        {rest.length === 0 && <li className="py-3 text-sm text-stone-400">None yet.</li>}
        {rest.map((p) => (
          <li key={p.id} className={`py-3 group flex gap-3 ${p.status === 'off' ? 'opacity-50' : ''}`}>
            <div className="flex-1"><PolicyLine p={p} /></div>
            <label className="self-start flex items-center gap-1 text-xs text-stone-500">
              <input type="checkbox" checked={p.status === 'active'}
                onChange={(e) => setPolicyStatus(p.id, e.target.checked ? 'active' : 'off').then(reload)} />
              on
            </label>
            <button onClick={() => deletePolicy(p.id).then(reload)} title="Delete"
              className="self-start opacity-0 group-hover:opacity-100 text-stone-400 hover:text-red-600">
              <Trash2 size={14} />
            </button>
          </li>
        ))}
      </ul>

      <form onSubmit={add} className="max-w-3xl space-y-2">
        <h3 className="font-mono text-xs uppercase tracking-wide text-stone-500">Add</h3>
        <div className="flex flex-wrap gap-2 items-center">
          <select className={field} value={kind} onChange={(e) => setKind(e.target.value as typeof kind)}>
            <option value="hook">Hook (enforced)</option>
            <option value="rule">Rule</option>
            <option value="skill">Skill</option>
          </select>
          {kind === 'hook' && (
            <>
              <select className={field} value={hookType} onChange={(e) => setHookType(e.target.value)}>
                {types.map((t) => <option key={t.type} value={t.type}>{t.label}</option>)}
              </select>
              <input className={`${field} flex-1 min-w-[12rem]`} value={value} placeholder={example ? `e.g. ${example}` : ''}
                onChange={(e) => setValue(e.target.value)} />
            </>
          )}
          {kind === 'skill' && (
            <input className={`${field} flex-1`} value={title} placeholder="short-name" onChange={(e) => setTitle(e.target.value)} />
          )}
          <label className="flex items-center gap-1 text-xs text-stone-500">
            <input type="checkbox" checked={global} onChange={(e) => setGlobal(e.target.checked)} /> all projects
          </label>
        </div>
        {kind !== 'hook' && (
          <textarea className={`${field} w-full`} rows={kind === 'skill' ? 6 : 2} value={body}
            placeholder={kind === 'rule' ? 'e.g. Report temperatures in K and °C.' : 'description: one line\n1. first step\n2. …'}
            onChange={(e) => setBody(e.target.value)} />
        )}
        {error && <p className="text-xs text-red-600">{error}</p>}
        <button type="submit" className="rounded bg-mentis-700 px-3 py-1.5 text-sm text-white hover:bg-mentis-800">Add</button>
      </form>
    </div>
  )
}
