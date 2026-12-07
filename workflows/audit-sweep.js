export const meta = {
  name: 'audit-sweep',
  description: 'Verified fan-out deep audit: N blind lenses fan out, 3 independent skeptics refute each candidate, loop-until-dry with a completeness critic. Read-only; returns a findings ledger (no code is written).',
  phases: [
    { title: 'Find', detail: 'one read-only finder per lens, blind to each other' },
    { title: 'Verify', detail: '3 independent skeptics refute each fresh candidate' },
    { title: 'Critic', detail: 'what area/modality was not examined → seeds next round' },
  ],
}

// --- config (single source of truth; one line to change) ---
const LENSES = [
  'concurrency/race', 'auth/RLS', 'money-path',
  'error-handling', 'input-validation', 'data-consistency',
]
const VERIFY_LENSES = ['correctness', 'does-it-reproduce', 'adr-conflict'] // 3 → perspective-diverse skeptics
const SKEPTICS = VERIFY_LENSES.length
const DRY_ROUNDS = 2
const MAX_ROUNDS = 12 // runaway backstop

const scope = (args && args.scope) || (typeof args === 'string' ? args : null) || 'the codebase'

// --- inlined pure logic (mirrored verbatim from lib/audit-sweep/pure.mjs;
//     `dotfiles doctor` asserts these stay in sync). ---
// >>> pure:dedupKey
function dedupKey(f) {
  const file = String(f.file || '').trim()
  const line = String(f.line ?? '').trim()
  const desc = String(f.description || '')
    .toLowerCase()
    .replace(/[^a-z0-9 ]+/g, '')
    .replace(/\s+/g, ' ')
    .trim()
    .split(' ')
    .slice(0, 6)
    .join(' ')
  return `${file}\x1f${line}|${desc}`
}
// <<< pure:dedupKey

// >>> pure:survives
function survives(refutations, skeptics = 3) {
  // Precision-first: a missing vote (dead skeptic) is NOT a confirmation.
  // Require a quorum of live votes, then majority-not-refuted among them.
  const live = (refutations || []).filter(r => r != null)
  const quorum = Math.ceil(skeptics / 2)
  if (live.length < quorum) return false
  const refuted = live.filter(r => r.verdict === 'refuted').length
  return refuted < quorum
}
// <<< pure:survives

// >>> pure:rankBySeverity
const SEVERITY_ORDER = { blocker: 0, bug: 1, quality: 2, nit: 3 }
function rankBySeverity(findings) {
  return [...(findings || [])].sort((a, b) =>
    (SEVERITY_ORDER[a.severity] ?? 99) - (SEVERITY_ORDER[b.severity] ?? 99))
}
// <<< pure:rankBySeverity

// --- schemas ---
const CANDIDATES_SCHEMA = {
  type: 'object',
  required: ['candidates'],
  properties: {
    candidates: {
      type: 'array',
      items: {
        type: 'object',
        required: ['file', 'line', 'severity', 'description'],
        properties: {
          file: { type: 'string' },
          line: { type: ['integer', 'string'] },
          severity: { type: 'string', enum: ['blocker', 'bug', 'quality', 'nit'] },
          description: { type: 'string' },
        },
      },
    },
  },
}
const VERDICT_SCHEMA = {
  type: 'object',
  required: ['verdict', 'reason'],
  properties: {
    verdict: { type: 'string', enum: ['refuted', 'stands'] },
    reason: { type: 'string' },
    fixSketch: { type: 'string' },
  },
}
const CRITIC_SCHEMA = {
  type: 'object',
  required: ['areasNotExamined'],
  properties: { areasNotExamined: { type: 'array', items: { type: 'string' } } },
}

const INVESTIGATE = 'DISCIPLINE: every claim about the code needs a directly observed source — cite file:line you actually read. Never infer from a filename or a related file. If you cannot cite it, do not claim it.'

const finderPrompt = (roundScope, lens) =>
  `You are a READ-ONLY audit finder. Scope: ${roundScope}\n\n` +
  `Examine ONLY through this single lens: "${lens}". Ignore issues outside it; other finders cover other lenses.\n` +
  `${INVESTIGATE}\n\n` +
  `Read the relevant code with Grep/Glob/Read. Produce a candidate list (NOT verdicts). ` +
  `For each: file, line, severity (blocker|bug|quality|nit), and a one-sentence description naming the concrete failure mode. ` +
  `A candidate with no observable failure mode is noise — omit it. Return via the structured tool.`

const skepticPrompt = (c, vlens) =>
  `You are an independent SKEPTIC. A finder claims this issue:\n` +
  `  file: ${c.file}:${c.line}\n  severity: ${c.severity}\n  claim: ${c.description}\n\n` +
  `Your job is to REFUTE it through the "${vlens}" lens. Read the actual code at and around the cited line.\n` +
  `${INVESTIGATE}\n\n` +
  `Rules:\n` +
  `- "${vlens}" = correctness: can you prove the failure mode is real from the code? does-it-reproduce: can you trace a concrete path that triggers it? adr-conflict: does an active ADR (in .claude/DECISIONS.md, if the project has one) sanction the current behavior (if so it is refuted)?\n` +
  `- Default to verdict "refuted" if you CANNOT independently confirm the failure mode from what you read.\n` +
  `- Only return "stands" if the cited code genuinely exhibits the claimed problem.\n` +
  `If it stands and you can see the minimal fix, put a one-line direction in fixSketch. Return via the structured tool.`

const criticPrompt = (baseScope, confirmed, alreadyFlagged) =>
  `You are a completeness critic for an audit of: ${baseScope}\n\n` +
  `So far ${confirmed.length} findings are confirmed. Areas already flagged for follow-up: ${alreadyFlagged.join('; ') || '(none)'}.\n` +
  `${INVESTIGATE}\n\n` +
  `Identify concrete areas/files/modalities NOT yet examined that a thorough audit of this scope must cover ` +
  `(e.g. "the cron handlers in src/cron", "the webhook signature path", "the admin override route"). ` +
  `Return ONLY genuinely-unexamined areas, most important first; empty if coverage is complete. Use the structured tool.`

// --- the loop ---
const seen = new Set()
const confirmed = []
let dropped = 0
let dryStreak = 0
let round = 0
let extraScope = []
const allAreasNotExamined = []

while (dryStreak < DRY_ROUNDS && round < MAX_ROUNDS) {
  round++
  const roundScope = extraScope.length
    ? `${scope}\nThis round, ALSO specifically examine: ${extraScope.join('; ')}`
    : scope

  phase('Find')
  const finderResults = await parallel(LENSES.map(lens => () =>
    agent(finderPrompt(roundScope, lens), { label: `find:${lens}`, phase: 'Find', agentType: 'Explore', schema: CANDIDATES_SCHEMA })
  ))
  // finderResults preserves LENSES order (parallel returns in input order, null for a dead finder).
  // Attach each finding's lens authoritatively from the finder that produced it.
  const candidates = finderResults.flatMap((r, i) =>
    (r && r.candidates ? r.candidates.map(c => ({ ...c, lens: LENSES[i] })) : []))

  const fresh = []
  for (const c of candidates) {
    const k = dedupKey(c)
    if (!seen.has(k)) { seen.add(k); fresh.push(c) }
  }

  if (!fresh.length) {
    dryStreak++
    log(`Round ${round}: 0 fresh candidates (dry ${dryStreak}/${DRY_ROUNDS})`)
  } else {
    dryStreak = 0
    phase('Verify')
    const verified = await parallel(fresh.map(c => () =>
      parallel(VERIFY_LENSES.map(vl => () =>
        agent(skepticPrompt(c, vl), { label: `verify:${c.file}:${c.line}`, phase: 'Verify', agentType: 'Explore', schema: VERDICT_SCHEMA })
      )).then(votes => {
        const refs = votes.filter(Boolean)
        if (!survives(refs, SKEPTICS)) return null
        const failed = refs.filter(r => r.verdict !== 'refuted').length
        const sketch = refs.map(r => r.fixSketch).find(Boolean)
        return { ...c, survivalScore: failed, liveSkeptics: refs.length, refutations: refs, ...(sketch ? { fixSketch: sketch } : {}) }
      })
    ))
    const survivors = verified.filter(Boolean)
    dropped += fresh.length - survivors.length
    confirmed.push(...survivors)
    log(`Round ${round}: ${fresh.length} fresh → ${survivors.length} survived, ${fresh.length - survivors.length} dropped`)
  }

  phase('Critic')
  const critic = await agent(criticPrompt(scope, confirmed, allAreasNotExamined), { label: `critic:r${round}`, phase: 'Critic', agentType: 'Explore', schema: CRITIC_SCHEMA })
  extraScope = (critic && critic.areasNotExamined) || []
  for (const a of extraScope) if (!allAreasNotExamined.includes(a)) allAreasNotExamined.push(a)
}

if (round >= MAX_ROUNDS) log(`Stopped at MAX_ROUNDS=${MAX_ROUNDS} (safety backstop)`)

return {
  scope,
  rounds: round,
  skeptics: SKEPTICS,
  confirmed: rankBySeverity(confirmed),
  droppedAsNoise: dropped,
  areasNotExamined: allAreasNotExamined,
}
