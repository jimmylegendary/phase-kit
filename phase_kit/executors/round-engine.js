export const meta = /*@@META@@*/ { name: 'round-engine-template', description: '엔진 템플릿 — 생성기가 채우기 전 모양', phases: [{ title: 'Build', detail: '단위 실행' }, { title: 'Gate', detail: '라운드 끝 gate' }] }
const SPEC = /*@@SPEC@@*/ null
// [라운드 엔진 — phase-kit] 이 코드는 phase_kit/executors/round-engine.js 템플릿에서 생성된다.
// 데이터는 SPEC 에서만 오며 프로젝트 고유 값이 없다. 워크플로 재개를 위해 시각 함수(Date)는 쓰지 않는다.

if (SPEC === null || typeof SPEC !== 'object') {
  throw new Error('이 파일은 엔진 템플릿입니다 — workflow-js 어댑터로 생성한 스크립트를 실행하세요')
}
const OPT = Object.assign({ reverify_skip_small: true, facts_max_chars: 9000 }, SPEC.options || {})
const P = SPEC.prompts || {}
if (!P.common) throw new Error('SPEC.prompts.common 이 비어 있습니다')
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
const IMPL = { type: 'object', properties: { task: { type: 'string' }, verdict: { type: 'string', enum: ['done', 'partial', 'blocked'] }, files: { type: 'array', items: { type: 'string' } }, commits: { type: 'array', items: { type: 'string' } }, req_map: REQ, commands: { type: 'array', items: { type: 'object', properties: { cmd: { type: 'string' }, result: { type: 'string' } }, required: ['cmd', 'result'] } }, evidence: { type: 'array', items: { type: 'string' } }, blockers: { type: 'array', items: { type: 'string' } }, summary: { type: 'string' }, guide_delta: { type: 'string' }, diff_lines: { type: 'number' }, diff_files: { type: 'number' }, fail_to_pass: { type: 'array', items: { type: 'object', properties: { test: { type: 'string' }, before: { type: 'string' }, after: { type: 'string' } }, required: ['test', 'before', 'after'] } } }, required: ['task', 'verdict', 'files', 'commits', 'req_map', 'commands', 'evidence', 'blockers', 'summary', 'guide_delta'] }
const VERIFY4 = { type: 'object', properties: { task: { type: 'string' }, refuted: { type: 'boolean' }, checks: { type: 'array', items: { type: 'object', properties: { claim: { type: 'string' }, method: { type: 'string' }, ok: { type: 'boolean' }, note: { type: 'string' } }, required: ['claim', 'method', 'ok', 'note'] } }, blocking: { type: 'array', items: { type: 'string' } }, decision_request: { type: 'array', items: { type: 'string' } }, unverified: { type: 'array', items: { type: 'string' } }, note: { type: 'array', items: { type: 'string' } }, risky_spots: { type: 'array', items: { type: 'object', properties: { where: { type: 'string' }, why: { type: 'string' } }, required: ['where', 'why'] } }, guide_delta: { type: 'string' } }, required: ['task', 'refuted', 'checks', 'blocking', 'decision_request', 'unverified', 'note', 'risky_spots'] }
const SMOKE = { type: 'object', properties: { task: { type: 'string' }, verdict: { type: 'string', enum: ['pass', 'fail', 'partial', 'blocked'] }, budget_exceeded: { type: 'boolean' }, runs: { type: 'array', items: { type: 'object', properties: { what: { type: 'string' }, result: { type: 'string' }, seconds: { type: 'number' }, peak_mem_gib: { type: 'number' } }, required: ['what', 'result'] } }, evidence: { type: 'array', items: { type: 'string' } }, blockers: { type: 'array', items: { type: 'string' } }, summary: { type: 'string' }, guide_delta: { type: 'string' } }, required: ['task', 'verdict', 'runs', 'evidence', 'blockers', 'summary'] }

function modelOf(x, stage) { return (x && x.models && x.models[stage]) || SPEC.default_model || 'haiku' }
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
  return s ? `\n[앞 에이전트·앞 run이 알아낸 운영 사실 — 다시 찾지 말고 그대로 쓴다]\n${s.slice(-Math.max(1, OPT.facts_max_chars | 0))}` : ''
}
function addCheck(x) { if (!gateChecklist.includes(x)) gateChecklist.push(x) }
for (const f of SPEC.facts || []) addFact(f.id, f.text)

function normItem(x) { const s = String(x); const m = s.match(/\((\d+)\)/) || s.match(/^\s*(\d+)/); return m ? `(${m[1]})` : s.trim() }
function claimsOf(impl) { return { verdict: impl.verdict, commits: impl.commits || [], files: impl.files || [], req_map: (impl.req_map || []).map(r => ({ item: r.item, status: r.status, evidence: r.evidence, why: r.why })), blockers: impl.blockers || [] } }
function mergeImpl(a, b) {
  const byItem = new Map((a.req_map || []).map(r => [normItem(r.item), r]))
  for (const r of b.req_map || []) byItem.set(normItem(r.item), r)
  return { ...a, verdict: b.verdict, files: [...new Set([...(a.files || []), ...(b.files || [])])], commits: [...(a.commits || []), ...(b.commits || [])], req_map: [...byItem.values()], blockers: b.blockers || [], commands: [...(a.commands || []), ...(b.commands || [])], summary: `${a.summary} / 이어서: ${b.summary}`, diff_lines: (a.diff_lines || 0) + (b.diff_lines || 0), diff_files: (a.diff_files || 0) + (b.diff_files || 0) }
}

async function unit(t, L) {
  const PN = L.peers.length > 0 ? `\n[병렬 묶음 ${t.group}] 이 단위는 ${L.peers.join('·')} 단위와 동시에 돈다. 지시가 정한 자기 경로·자기 파일만 만들고 고친다.` : ''
  const prior = reviews.map(r => ({ id: r.id, verdict: r.impl && r.impl.verdict, summary: r.impl && r.impl.summary, smoke: r.smoke ? { verdict: r.smoke.verdict, summary: r.smoke.summary, blockers: r.smoke.blockers } : null }))
  const ctx = prior.length > 0 ? `\n[앞 단계·앞 단위 요약] ${JSON.stringify(prior)}` : ''
  const ids = t.accept.map((_, i) => `(${i + 1})`)
  const acceptText = t.accept.map((s, i) => `(${i + 1}) ${s}`).join('\n')
  const unv = []
  let impl = await agent(`${COMMON}${ctx}${PN}${factsBlock(L)}\n\n${t.prompt}\n\n수용 기준(번호마다 req_map 한 줄):\n${acceptText}\n\n${RET}`, opts(modelOf(t, 'impl'), effortOf(t, 'impl'), `impl:${t.id}`, 'Build', IMPL))
  const rec = { id: t.id, impl, cont: null, v: null, repair: null, reverify: null, reverifySkipped: false, smoke: null }
  if (!impl) { L.halt = `${t.id} 구현 에이전트가 결과 없이 끝남 — 뒤 단위를 시작하지 않음`; L.rec = rec; log(L.halt); return rec }
  addFactL(L, `${t.id}/impl`, impl.guide_delta)
  const closed = new Set((impl.req_map || []).filter(r => r.status === 'done' || r.status === 'blocked').map(r => normItem(r.item)))
  const missing = ids.filter(i => !closed.has(i))
  if (missing.length > 0 && impl.verdict !== 'blocked') {
    const cont = await agent(`${COMMON}${PN}${factsBlock(L)}\n\n[이어서 구현 — ${t.id} ${t.title}] 미완료 항목: ${missing.join(', ')}.\n원래 지시: ${t.prompt}\n수용 기준:\n${acceptText}\n앞 구현자 주장: ${JSON.stringify(claimsOf(impl))}\n\n${RET}`, opts(modelOf(t, 'impl-cont'), effortOf(t, 'impl-cont'), `impl-cont:${t.id}`, 'Build', IMPL))
    rec.cont = cont
    if (cont) { addFactL(L, `${t.id}/impl-cont`, cont.guide_delta); impl = mergeImpl(impl, cont); rec.impl = impl }
  }
  const v = await agent(`${COMMON}${factsBlock(L)}\n\n[독립 검증 — ${t.id} ${t.title}]\n${GOLDFISH}\n${VERIFY_RULE}\n수용 기준:\n${acceptText}\n작업 지시: ${t.prompt}\n구현자 주장: ${JSON.stringify(claimsOf(impl))}`, opts(modelOf(t, 'verify'), effortOf(t, 'verify'), `verify:${t.id}`, 'Build', VERIFY4))
  rec.v = v
  if (!v) { L.halt = `${t.id} 검증 에이전트가 결과 없이 끝남 — 뒤 단위를 시작하지 않음`; L.rec = rec; log(L.halt); return rec }
  addFactL(L, `${t.id}/verify`, v.guide_delta)
  for (const x of v.decision_request || []) L.decisions.push(`${t.id}: ${x}`)
  for (const x of v.unverified || []) { const s = `${t.id}: ${x}`; unv.push(s); L.checks.push(s) }
  for (const x of v.note || []) L.notes.push(`${t.id}: ${x}`)
  if ((v.blocking || []).length > 0) {
    const fix = await agent(`${COMMON}${PN}${factsBlock(L)}\n\n[수리 — ${t.id} ${t.title}] 차단 항목만 고친다.\n수용 기준:\n${acceptText}\n차단 항목: ${JSON.stringify(v.blocking)}\n${RET}`, opts(modelOf(t, 'repair'), effortOf(t, 'repair'), `repair:${t.id}`, 'Build', IMPL))
    rec.repair = fix
    if (fix) addFactL(L, `${t.id}/repair`, fix.guide_delta)
    const small = OPT.reverify_skip_small && fix && fix.verdict === 'done' && typeof fix.diff_lines === 'number' && fix.diff_lines <= 50 && typeof fix.diff_files === 'number' && fix.diff_files <= 3 && (fix.fail_to_pass || []).length > 0
    if (small) {
      rec.reverifySkipped = true
    } else if (fix) {
      const v2 = await agent(`${COMMON}${factsBlock(L)}\n\n[독립 재검증 — ${t.id}]\n${GOLDFISH}\n${VERIFY_RULE}\n차단 항목: ${JSON.stringify(v.blocking)}\n수리 주장: ${JSON.stringify(claimsOf(fix))}`, opts(modelOf(t, 'reverify'), effortOf(t, 'reverify'), `reverify:${t.id}`, 'Build', VERIFY4))
      rec.reverify = v2
      if (v2) {
        addFactL(L, `${t.id}/reverify`, v2.guide_delta)
        const nb = (v2.blocking || []).length
        if (nb > 0) L.halt = `${t.id} 재검증에 차단 ${nb}건이 남음 — 뒤 단계를 시작하지 않음`
      } else {
        L.halt = `${t.id} 재검증 에이전트가 결과 없이 끝남 — 뒤 단계를 시작하지 않음`
      }
    } else {
      L.halt = `${t.id} 수리 에이전트가 결과 없이 끝남 — 뒤 단위를 시작하지 않음`
    }
  }
  if (impl.verdict === 'blocked' && t.stop_on_blocked && !L.halt) L.halt = `${t.id} 구현이 blocked — 뒤 단위를 시작하지 않음`
  if (t.smoke && !L.halt) {
    rec.smoke = await agent(`${COMMON}${factsBlock(L)}\n\n[smoke — ${t.id}] ${t.smoke}\n확인 항목: ${JSON.stringify(unv)}\n${RET_SMOKE}`, opts(modelOf(t, 'smoke'), effortOf(t, 'smoke'), `smoke:${t.id}`, 'Build', SMOKE))
    if (rec.smoke) addFactL(L, `${t.id}/smoke`, rec.smoke.guide_delta)
    if (!rec.smoke) L.halt = `${t.id} smoke 결과 없음 — 멈춤`
    else if (rec.smoke.budget_exceeded) L.halt = `${t.id} smoke가 예산을 넘음 — 마스터 판단 필요`
    else if (t.stop_on_smoke_fail && (rec.smoke.verdict === 'fail' || rec.smoke.verdict === 'blocked')) L.halt = `${t.id} smoke ${rec.smoke.verdict} — 멈춤`
  }
  L.rec = rec
  return rec
}

async function roundGate(g) {
  if (stopped) { log(`${g.name}: 시작 안 함 — ${stopped}`); return null }
  const uniq = [...new Set(gateChecklist)]
  const list = g.with_checklist ? `\n앞 단위 검증이 넘긴 확인 항목(${uniq.length}개): ${JSON.stringify(uniq)}` : ''
  const res = await agent(`${COMMON}${factsBlock()}\n\n${GATE_COMMON}\n\n[${g.name}] ${g.prompt}${list}\n${RET_GATE}`, opts(g.model || SPEC.default_model || 'haiku', g.effort || SPEC.default_effort || 'max', g.name, 'Gate', SMOKE))
  if (!res) { stopped = `${g.name} 결과 없음 — 뒤 gate를 시작하지 않음`; return null }
  addFact(g.name, `${res.verdict}: ${res.summary} ${res.guide_delta || ''}`, 2000)
  if (g.stop_on_fail && res.verdict !== 'pass') stopped = `${g.name} 판정 ${res.verdict} — 멈춤`
  return res
}

phase('Build')
const runAll = (thunks) => (typeof parallel === 'function' ? parallel(thunks) : Promise.all(thunks.map(f => f())))
for (let i = 0; i < UNITS.length;) {
  const t = UNITS[i]
  if (stopped) { log(`${t.id}: 시작 안 함 — ${stopped}`); i++; continue }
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
