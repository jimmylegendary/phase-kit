export const meta = /*@@META@@*/ { name: 'round-engine-template', description: 'Round engine template before generator substitution', phases: [{ title: 'Build', detail: 'Unit execution' }, { title: 'Gate', detail: 'End-of-round gates' }] }
const SPEC = /*@@SPEC@@*/ null
// [Round Engine — phase-kit] Generated from phase_kit/executors/round-engine.js.
// All runtime parameters come from SPEC with zero hardcoded project data. Wall-clock clock calls are prohibited for deterministic replay.

if (SPEC === null || typeof SPEC !== 'object') {
  throw new Error('This file is the uncompiled round-engine template — execute a script generated via the workflow-js adapter')
}
const OPT = Object.assign({
  reverify_skip_small: true,
  reverify_small_max_diff_lines: 50,
  reverify_small_max_diff_files: 3,
  stop_on_reverify_blocking: true,
  facts_max_chars: 9000,
}, SPEC.options || {})
const P = SPEC.prompts || {}
if (!P.common) throw new Error('SPEC.prompts.common is empty')
const COMMON = P.common
const GATE_COMMON = P.gate_common || ''
const VERIFY_RULE = P.verify_rule || ''
const GOLDFISH = P.goldfish || ''
const RET = P.ret_impl || ''
const RET_SMOKE = P.ret_smoke || ''
const RET_GATE = P.ret_gate || ''
const UNITS = SPEC.units || []
const GATES = SPEC.gates || []
const PRIOR = SPEC.prior || []

const REQ = { type: 'array', items: { type: 'object', properties: { item: { type: 'string' }, status: { type: 'string', enum: ['done', 'partial', 'not_started', 'blocked'] }, evidence: { type: 'string' }, why: { type: 'string' } }, required: ['item', 'status', 'evidence'] } }
const IMPL = { type: 'object', properties: { task: { type: 'string' }, verdict: { type: 'string', enum: ['done', 'partial', 'blocked'] }, files: { type: 'array', items: { type: 'string' } }, commits: { type: 'array', items: { type: 'string' } }, req_map: REQ, commands: { type: 'array', items: { type: 'object', properties: { cmd: { type: 'string' }, result: { type: 'string' } }, required: ['cmd', 'result'] } }, evidence: { type: 'array', items: { type: 'string' } }, blockers: { type: 'array', items: { type: 'string' } }, summary: { type: 'string' }, guide_delta: { type: 'string' }, diff_lines: { type: 'number' }, diff_files: { type: 'number' }, independent_diff_verified: { type: 'boolean' }, fail_to_pass: { type: 'array', items: { type: 'object', properties: { test: { type: 'string' }, before: { type: 'string' }, after: { type: 'string' } }, required: ['test', 'before', 'after'] } } }, required: ['task', 'verdict', 'files', 'commits', 'req_map', 'commands', 'evidence', 'blockers', 'summary', 'guide_delta'] }
const VERIFY4 = { type: 'object', properties: { task: { type: 'string' }, refuted: { type: 'boolean' }, checks: { type: 'array', items: { type: 'object', properties: { claim: { type: 'string' }, method: { type: 'string' }, ok: { type: 'boolean' }, note: { type: 'string' } }, required: ['claim', 'method', 'ok', 'note'] } }, blocking: { type: 'array', items: { type: 'string' } }, decision_request: { type: 'array', items: { type: 'string' } }, unverified: { type: 'array', items: { type: 'string' } }, note: { type: 'array', items: { type: 'string' } }, risky_spots: { type: 'array', items: { type: 'object', properties: { where: { type: 'string' }, why: { type: 'string' } }, required: ['where', 'why'] } }, guide_delta: { type: 'string' } }, required: ['task', 'refuted', 'checks', 'blocking', 'decision_request', 'unverified', 'note', 'risky_spots'] }
const SMOKE = { type: 'object', properties: { task: { type: 'string' }, verdict: { type: 'string', enum: ['pass', 'fail', 'partial', 'blocked'] }, budget_exceeded: { type: 'boolean' }, runs: { type: 'array', items: { type: 'object', properties: { what: { type: 'string' }, result: { type: 'string' }, seconds: { type: 'number' }, peak_mem_gib: { type: 'number' } }, required: ['what', 'result'] } }, evidence: { type: 'array', items: { type: 'string' } }, blockers: { type: 'array', items: { type: 'string' } }, summary: { type: 'string' }, guide_delta: { type: 'string' } }, required: ['task', 'verdict', 'runs', 'evidence', 'blockers', 'summary'] }

function modelOf(x, stage) {
  const m = (x && x.models && x.models[stage]) || SPEC.default_model
  return (!m || m === 'default') ? 'haiku' : m
}
function effortOf(x, stage) { return (x && x.efforts && x.efforts[stage]) || SPEC.default_effort || 'max' }
function opts(model, effort, label, phaseName, schema) { return { agentType: 'worker', model, effort, label, phase: phaseName, schema } }

const reviews = PRIOR.map(p => ({ id: p.id, impl: { verdict: p.verdict, summary: p.summary }, cont: null, v: null, repair: null, reverify: null, reverifySkipped: true, smoke: null }))
const decisions = []
const gateChecklist = []
const notes = []
const facts = []
const gates = {}
let stopped = null

function addFact(id, g, max = 800) { if (g && String(g).trim()) facts.push(`${id}: ${String(g).trim().slice(0, max)}`) }
function addFactL(L, id, g, max = 800) { if (g && String(g).trim()) L.facts.push(`${id}: ${String(g).trim().slice(0, max)}`) }
function newLocal(peers) { return { facts: [], decisions: [], checks: [], notes: [], halt: null, rec: null, peers: peers || [] } }
function mergeLocal(L) {
  for (const f of L.facts) facts.push(f)
  for (const d of L.decisions) decisions.push(d)
  for (const c of L.checks) addCheck(c)
  for (const n of L.notes) notes.push(n)
  if (L.rec) reviews.push(L.rec)
  if (L.halt && !stopped) stopped = L.halt
}
function factsBlock(L) {
  const s = (L ? facts.concat(L.facts) : facts).join('\n')
  return s ? `\n[Operational Facts Discovered by Prior Agents/Runs — Reuse Directly]\n${s.slice(-Math.max(1, OPT.facts_max_chars | 0))}` : ''
}
function addCheck(x) { if (!gateChecklist.includes(x)) gateChecklist.push(x) }
for (const f of SPEC.facts || []) addFact(f.id, f.text)

function normItem(x) { const s = String(x); const m = s.match(/\((\d+)\)/) || s.match(/^\s*(\d+)/); return m ? `(${m[1]})` : s.trim() }
function doneItemsSet(impl) {
  const done = new Set()
  for (const r of (impl && impl.req_map) || []) {
    if (r && r.status === 'done' && String(r.evidence || '').trim().length > 0) {
      done.add(normItem(r.item))
    }
  }
  return done
}
function claimsOf(impl) { return { verdict: impl.verdict, commits: impl.commits || [], files: impl.files || [], req_map: (impl.req_map || []).map(r => ({ item: r.item, status: r.status, evidence: r.evidence, why: r.why })), blockers: impl.blockers || [] } }
function mergeImpl(a, b) {
  const byItem = new Map((a.req_map || []).map(r => [normItem(r.item), r]))
  for (const r of b.req_map || []) byItem.set(normItem(r.item), r)
  return { ...a, verdict: b.verdict, files: [...new Set([...(a.files || []), ...(b.files || [])])], commits: [...new Set([...(a.commits || []), ...(b.commits || [])])], req_map: [...byItem.values()], blockers: b.blockers || [], commands: [...(a.commands || []), ...(b.commands || [])], summary: `${a.summary} / continued: ${b.summary}`, diff_lines: (a.diff_lines || 0) + (b.diff_lines || 0), diff_files: (a.diff_files || 0) + (b.diff_files || 0) }
}

async function unit(t, L) {
  const PN = L.peers.length > 0 ? `\n[Parallel Group ${t.group}] Running concurrently with unit(s) ${L.peers.join(', ')}. Create and edit strictly your own assigned paths and files.` : ''
  const prior = reviews.map(r => ({ id: r.id, verdict: r.impl && r.impl.verdict, summary: r.impl && r.impl.summary, smoke: r.smoke ? { verdict: r.smoke.verdict, summary: r.smoke.summary, blockers: r.smoke.blockers } : null }))
  const ctx = prior.length > 0 ? `\n[Prior Stage & Unit Summary] ${JSON.stringify(prior)}` : ''
  const ids = t.accept.map((_, i) => `(${i + 1})`)
  const acceptText = t.accept.map((s, i) => `(${i + 1}) ${s}`).join('\n')
  const unv = []
  let impl = await agent(`${COMMON}${ctx}${PN}${factsBlock(L)}\n\n${t.prompt}\n\nAcceptance criteria (one req_map entry per number):\n${acceptText}\n\n${RET}`, opts(modelOf(t, 'impl'), effortOf(t, 'impl'), `impl:${t.id}`, 'Build', IMPL))
  const rec = { id: t.id, impl, cont: null, v: null, repair: null, reverify: null, reverifySkipped: false, smoke: null }
  if (!impl) { L.halt = `${t.id} implementation agent exited without result — halting downstream units`; L.rec = rec; log(L.halt); return rec }
  addFactL(L, `${t.id}/impl`, impl.guide_delta)
  const doneInit = doneItemsSet(impl)
  const missing = ids.filter(i => !doneInit.has(i))
  if (missing.length > 0 && impl.verdict !== 'blocked') {
    const cont = await agent(`${COMMON}${PN}${factsBlock(L)}\n\n[Continue Implementation — ${t.id} ${t.title}] Remaining items: ${missing.join(', ')}.\nOriginal instructions: ${t.prompt}\nAcceptance criteria:\n${acceptText}\nPrior implementer claims: ${JSON.stringify(claimsOf(impl))}\n\n${RET}`, opts(modelOf(t, 'impl-cont'), effortOf(t, 'impl-cont'), `impl-cont:${t.id}`, 'Build', IMPL))
    rec.cont = cont
    if (!cont) {
      L.halt = `${t.id} continuation agent exited without result while items [${missing.join(', ')}] remained incomplete — halting downstream units`
      rec.impl = { ...impl, verdict: 'partial' }
      L.rec = rec
      log(L.halt)
      return rec
    }
    addFactL(L, `${t.id}/impl-cont`, cont.guide_delta)
    impl = mergeImpl(impl, cont)
    rec.impl = impl
  }
  const v = await agent(`${COMMON}${factsBlock(L)}\n\n[Independent Verification — ${t.id} ${t.title}]\n${GOLDFISH}\n${VERIFY_RULE}\nAcceptance criteria:\n${acceptText}\nWork instructions: ${t.prompt}\nImplementer claims: ${JSON.stringify(claimsOf(impl))}`, opts(modelOf(t, 'verify'), effortOf(t, 'verify'), `verify:${t.id}`, 'Build', VERIFY4))
  rec.v = v
  if (!v) { L.halt = `${t.id} verification agent exited without result — halting downstream units`; L.rec = rec; log(L.halt); return rec }
  addFactL(L, `${t.id}/verify`, v.guide_delta)
  for (const x of v.decision_request || []) L.decisions.push(`${t.id}: ${x}`)
  for (const x of v.unverified || []) { const s = `${t.id}: ${x}`; unv.push(s); L.checks.push(s) }
  for (const x of v.note || []) L.notes.push(`${t.id}: ${x}`)
  if ((v.blocking || []).length > 0) {
    const fix = await agent(`${COMMON}${PN}${factsBlock(L)}\n\n[Repair — ${t.id} ${t.title}] Fix strictly the blocking items.\nAcceptance criteria:\n${acceptText}\nBlocking items: ${JSON.stringify(v.blocking)}\n${RET}`, opts(modelOf(t, 'repair'), effortOf(t, 'repair'), `repair:${t.id}`, 'Build', IMPL))
    rec.repair = fix
    if (fix) {
      addFactL(L, `${t.id}/repair`, fix.guide_delta)
      impl = mergeImpl(impl, fix)
      rec.impl = impl
    }
    // Never skip independent re-verification solely on worker self-reported diff counts; require independent_diff_verified === true and non-empty executed commands.
    const small = (
      OPT.reverify_skip_small === true
      && fix
      && fix.independent_diff_verified === true
      && fix.verdict === 'done'
      && typeof fix.diff_lines === 'number'
      && fix.diff_lines <= OPT.reverify_small_max_diff_lines
      && typeof fix.diff_files === 'number'
      && fix.diff_files <= OPT.reverify_small_max_diff_files
      && (fix.commands || []).length > 0
      && (fix.fail_to_pass || []).length > 0
    )
    if (small) {
      rec.reverifySkipped = true
    } else if (fix) {
      const v2 = await agent(`${COMMON}${factsBlock(L)}\n\n[Independent Re-Verification — ${t.id}]\n${GOLDFISH}\n${VERIFY_RULE}\nBlocking items: ${JSON.stringify(v.blocking)}\nRepair claims: ${JSON.stringify(claimsOf(fix))}`, opts(modelOf(t, 'reverify'), effortOf(t, 'reverify'), `reverify:${t.id}`, 'Build', VERIFY4))
      rec.reverify = v2
      if (v2) {
        addFactL(L, `${t.id}/reverify`, v2.guide_delta)
        const nb = (v2.blocking || []).length
        if (nb > 0 && OPT.stop_on_reverify_blocking !== false) {
          L.halt = `${t.id} has ${nb} remaining blocking item(s) after reverify — halting downstream stages`
        }
      } else {
        L.halt = `${t.id} reverify agent exited without result — halting downstream stages`
      }
    } else {
      L.halt = `${t.id} repair agent exited without result — halting downstream units`
    }
  }
  const finalDone = doneItemsSet(rec.impl)
  const stillMissing = ids.filter(i => !finalDone.has(i))
  if (stillMissing.length > 0) {
    if (rec.impl && rec.impl.verdict === 'done') {
      rec.impl = { ...rec.impl, verdict: 'partial' }
    }
    if (!L.halt) {
      L.halt = `${t.id} acceptance criteria incomplete (${stillMissing.join(', ')}) — halting downstream stages`
    }
  }
  if (rec.impl && rec.impl.verdict === 'blocked' && t.stop_on_blocked && !L.halt) {
    L.halt = `${t.id} implementation blocked — halting downstream units`
  }
  if (t.smoke && !L.halt) {
    rec.smoke = await agent(`${COMMON}${factsBlock(L)}\n\n[Smoke — ${t.id}] ${t.smoke}\nChecklist items: ${JSON.stringify(unv)}\n${RET_SMOKE}`, opts(modelOf(t, 'smoke'), effortOf(t, 'smoke'), `smoke:${t.id}`, 'Build', SMOKE))
    if (rec.smoke) addFactL(L, `${t.id}/smoke`, rec.smoke.guide_delta)
    if (!rec.smoke) L.halt = `${t.id} smoke exited without result — halting`
    else if (rec.smoke.budget_exceeded) L.halt = `${t.id} smoke exceeded resource/time budget — lead decision required`
    else if (t.stop_on_smoke_fail && (rec.smoke.verdict === 'fail' || rec.smoke.verdict === 'blocked')) L.halt = `${t.id} smoke verdict=${rec.smoke.verdict} — halting`
  }
  L.rec = rec
  return rec
}

async function roundGate(g) {
  if (stopped) { log(`${g.name}: skipped — ${stopped}`); return null }
  const uniq = [...new Set(gateChecklist)]
  const list = g.with_checklist ? `\nChecklist items forwarded from unit verification (${uniq.length}): ${JSON.stringify(uniq)}` : ''
  const gModel = (!g.model || g.model === 'default') ? modelOf(null, 'gate') : g.model
  const res = await agent(`${COMMON}${factsBlock()}\n\n${GATE_COMMON}\n\n[${g.name}] ${g.prompt}${list}\n${RET_GATE}`, opts(gModel, g.effort || SPEC.default_effort || 'max', g.name, 'Gate', SMOKE))
  if (!res) { stopped = `${g.name} exited without result — halting subsequent gates`; return null }
  addFact(g.name, `${res.verdict}: ${res.summary} ${res.guide_delta || ''}`, 2000)
  if (g.stop_on_fail && res.verdict !== 'pass') stopped = `${g.name} verdict=${res.verdict} — halting`
  return res
}

phase('Build')
const runAll = (thunks) => (typeof parallel === 'function' ? parallel(thunks) : Promise.all(thunks.map(f => f())))
for (let i = 0; i < UNITS.length;) {
  const t = UNITS[i]
  if (stopped) { log(`${t.id}: skipped — ${stopped}`); i++; continue }
  if (t.group) {
    const batch = []
    while (i < UNITS.length && UNITS[i].group === t.group) batch.push(UNITS[i++])
    const locals = batch.map(u => newLocal(batch.filter(x => x !== u).map(x => x.id)))
    await runAll(batch.map((u, k) => () => unit(u, locals[k])))
    for (const L of locals) mergeLocal(L)
  } else {
    const L = newLocal([])
    await unit(t, L)
    mergeLocal(L)
    i++
  }
}
if (GATES.length > 0 && !stopped) phase('Gate')
for (const g of GATES) gates[g.name] = await roundGate(g)
return { reviews, decisions, gateChecklist, notes, facts, stopped, gates }
