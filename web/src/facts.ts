// Stats page: LV monitoring context. Cited facts (/api/report/facts) + our open-data metrics (/api/report/metrics).
// New figures come from YAML (src/gridmap/facts.d, metrics.d); this file only renders them.
import { h } from './dom'
import { getJson, num, table } from './pages'

interface Fact { id: string; topic: string; metric: string; operator: string; value: number; unit: string
  period: string; as_of: string; source: string; publisher: string; url: string; page: number | null
  quote: string; note: string | null }
interface Src { source_id: string; operator: string; url: string | null }
interface Metric { id: string; title: string; unit: string; note: string | null; dims: string[]
  rows: Record<string, string | number | null>[]; sources: Src[] }

const OPEN = new Set(['lv_monitoring'])
const COLS: [string, string][] = [['lv.substations', 'LV subs'], ['lv.monitored', 'In monitor lists'],
  ['lv.utilisation_published_pct', 'Utilisation published'], ['lv.util_85_plus_pct', '85%+ utilised'],
  ['lv.ground_pct', 'Ground-mounted'], ['lv.kva_median', 'Median kVA'], ['lv.customers_median', 'Median customers']]

export function fmt(v: number | null | undefined, unit: string): string {
  if (v === null || v === undefined) return '—'
  const n = Number.isInteger(v) || Math.abs(v) >= 1000 ? v.toLocaleString('en-GB', { maximumFractionDigits: 0 })
    : v.toLocaleString('en-GB', { maximumFractionDigits: 2 })
  const u: Record<string, string> = { GBP_m: `£${n}m`, GBP_bn: `£${n}bn`, pct: `${n}%`, pct_rore: `${n}% RoRE`,
    kV: `${n} kV`, MW: `${n} MW`, GW: `${n} GW`, MVA: `${n} MVA`, kVA: `${n} kVA`, km: `${n} km` }
  return u[unit] ?? n
}

const link = (text: string, url: string) => h('a', { href: url, target: '_blank', rel: 'noopener' }, text)

function source(f: Fact): HTMLElement {
  const a = link(`${f.publisher}${f.page ? ` p${f.page}` : ''}`, f.url)
  a.title = `${f.source}\n"${f.quote}"`
  return a
}

/** One row per operator, one column per open-data metric. */
function openData(ms: Metric[]): HTMLElement[] {
  const by = new Map(ms.map((m) => [m.id, m]))
  const ops = (by.get('lv.substations')?.rows ?? []).map((r) => String(r.operator))
  const val = (id: string, op: string) => {
    const m = by.get(id)
    const r = m?.rows.find((x) => x.operator === op)
    return r ? fmt(r.value as number, m!.unit) : '—'
  }
  const srcs = [...new Map(ms.flatMap((m) => m.sources).filter((s) => s.url).map((s) => [s.url, s])).values()]
  return [
    h('h2', {}, 'From operator open data'),
    table(['Operator', ...COLS.map(([, t]) => t)], ops.map((o) => [o, ...COLS.map(([id]) => val(id, o))])),
    h('p', { class: 'note' }, 'Monitor lists: substations the operator publishes as monitored. A lower bound. '
      + 'Utilisation 85%+: share of substations with a published figure. Mount inferred from kVA where not published.'),
    h('details', { class: 'mon-how' }, h('summary', {}, `Data sources (${srcs.length})`),
      h('p', { class: 'note' }, ...srcs.flatMap((s, i) => [i ? ' · ' : '', link(`${s.operator} ${s.source_id}`, s.url!)]))),
  ]
}

export async function lvContext(): Promise<HTMLElement[]> {
  const ids = COLS.map(([id]) => id).join(',')
  const [F, M] = await Promise.all([
    getJson<{ topics: Record<string, string>; facts: Fact[] }>('/api/report/facts'),
    getJson<{ metrics: Metric[] }>(`/api/report/metrics?ids=${ids}`).catch(() => ({ metrics: [] as Metric[] })),
  ])
  const topics = Object.entries(F.topics).map(([k, label]) => {
    const fs = F.facts.filter((f) => f.topic === k)
    if (!fs.length) return null
    const d = h('details', { class: 'mon-how' }, h('summary', {}, `${label} (${fs.length})`),
      table(['Metric', 'Operator', 'Value', 'Period', 'Source'], fs.map((f) => [
        f.note ? h('span', { title: f.note }, `${f.metric} *`) : f.metric, f.operator,
        h('b', {}, fmt(f.value, f.unit)), f.period, source(f)])))
    if (OPEN.has(k)) d.setAttribute('open', '')
    return d
  }).filter((x): x is HTMLElement => x !== null)
  return [
    h('h1', { class: 'h-detail' }, 'LV monitoring context'),
    h('p', { class: 'sub' }, `${num(F.facts.length)} published figures, each linked to its source. `
      + 'Hover a source for its title and quote. * hover for a note.'),
    ...(M.metrics.length ? openData(M.metrics) : []),
    h('h2', {}, 'Published figures'),
    ...topics,
  ]
}
