import 'maplibre-gl/dist/maplibre-gl.css'
import './style.css'
import { addProtocol, setWorkerUrl, Map as MlMap, type MapGeoJSONFeature, type StyleSpecification } from 'maplibre-gl'
import { Protocol } from 'pmtiles'
import maplibreWorkerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url'
import { api, type SearchHit } from './api'
import { buildControls } from './controls'
import { hide, initDetail, onHierarchy, showLv, showSite } from './detail'
import { h } from './dom'
import { initGlossary } from './glossary'
import { maybeShowWelcome } from './help'
import { applyExtras, bindOperatorChips, extraLayerIds, extraPopup, highlightLine, resetExtras } from './extras'
import { addShapeImages } from './shapes'
import { addLayers, applyManifest, applyOutlines, applyState, refreshOutages, setHierarchy, type HierNode } from './layers'
import { connectLive, refreshNational, setBuiltAt } from './live'
import { onChange, reset as resetState, state } from './state'
import { gateOnSetup } from './setup'
import { initUpdates } from './updates'
import { nudgeKeys } from './keysnudge'
import { applySatellite, toggleSatellite } from './satellite'
import { applyThemeToDocument, basemap, INK, initialTheme, onTheme, setTheme, theme } from './theme'

await gateOnSetup() // first run of the packaged app: show setup progress until data + basemap exist

// MapLibre builds its worker URL at runtime, which Vite can't see: bundle the worker explicitly (worker + its
// shared chunk in one file) and hand MapLibre the URL. Without this the production build has no map.
setWorkerUrl(maplibreWorkerUrl)

const pmtiles = new Protocol()
addProtocol('pmtiles', pmtiles.tile)

applyThemeToDocument(initialTheme())
const base = basemap(initialTheme())
const style: StyleSpecification = {
  version: 8,
  glyphs: '/basemap/fonts/{fontstack}/{range}.pbf',
  sprite: base.sprite,
  sources: {
    protomaps: {
      type: 'vector',
      url: `pmtiles://${location.origin}/basemap/gb.pmtiles`,
      attribution: '© OpenStreetMap contributors · Protomaps',
    },
  },
  layers: base.layers,
}

const map = new MlMap({
  container: 'map',
  style,
  center: [-2.5, 54.5],
  zoom: 5.3,
  maxBounds: [[-16, 46], [8, 64]], // loose: lets Ireland and Shetland sit mid-screen beside the panel
  hash: 'map',
  attributionControl: { compact: true },
  fadeDuration: 0,
})
if (import.meta.env.DEV) (window as unknown as { __map: MlMap }).__map = map // perf checks
bindOperatorChips(map)
map.touchZoomRotate.disableRotation()
map.dragRotate.disable()

// ---- selection (feature-state, no re-render of data) ----
let selected: { source: string; sourceLayer?: string; id: string | number } | null = null
let hovered: string | number | null = null

function select(f: { source: string; sourceLayer?: string; id: string | number | undefined } | null) {
  if (selected) map.setFeatureState(selected, { selected: false })
  // features without an id (e.g. tiles built before promoteId) can't hold feature-state
  selected = f && f.id !== undefined && f.id !== null ? (f as typeof selected) : null
  if (selected) map.setFeatureState(selected, { selected: true })
}

initDetail(() => select(null), (siteId) => openSiteById(siteId, true))

function openSiteById(siteId: string, fly: boolean) {
  const f = map.querySourceFeatures('sites', { filter: ['==', ['get', 'sid'], siteId] })[0]
  if (f?.id !== undefined) {
    select({ source: 'sites', id: f.id })
    if (fly && f.geometry.type === 'Point') {
      map.flyTo({ center: f.geometry.coordinates as [number, number], zoom: Math.max(map.getZoom(), 10) })
    }
  }
  void showSite(siteId)
}

// a searched site opens when the fly-to ends, unless the user clicks something else first
let pendingSite: string | null = null
map.on('click', () => { pendingSite = null })

function onSearch(hit: SearchHit) {
  pendingSite = null
  if (hit.type === 'site') {
    pendingSite = hit.id
    map.once('idle', () => {
      if (pendingSite === hit.id) openSiteById(hit.id, false)
      pendingSite = null
    })
  } else {
    void showLv(hit.id, { op: hit.op })
  }
}

// images added at runtime (substation shape icons) are dropped when the style reloads (theme switch): re-add
map.on('styleimagemissing', (e) => { if (e.id.startsWith('shape-')) addShapeImages(map) })

onHierarchy((from, chain, children, how) =>
  setHierarchy(map, from, chain as unknown as HierNode[], children as unknown as HierNode[], how))

// "Zoom in to see local substations" hint (LV tiles start at z11; newcomers otherwise think LV is missing)
const zoomHint = h('div', { class: 'zoom-hint', hidden: true }, 'Zoom in for LV substations')
document.body.append(zoomHint)
const updateHint = () => { zoomHint.hidden = !(state.kinds.includes(4) && !state.simple && map.getZoom() < 11) }
map.on('zoomend', updateHint)
onChange(updateHint)

map.on('load', async () => {
  updateHint()
  // start with the attribution collapsed to the (i) button; it lists many sources
  document.querySelector('.maplibregl-ctrl-attrib')?.classList.remove('maplibregl-compact-show')
  addLayers(map, state)
  const ink = () => {
    const c = INK[theme()]
    map.setPaintProperty('site-labels', 'text-color', c.text)
    map.setPaintProperty('site-labels', 'text-halo-color', c.halo)
    applyOutlines(map, theme())
    // extra-layer casings and label halos follow the theme (white glow on dark looks wrong)
    for (const l of map.getStyle().layers) {
      if (l.id.endsWith('_casing')) map.setPaintProperty(l.id, 'line-color', theme() === 'dark' ? 'rgba(15,20,25,0.8)' : 'rgba(255,255,255,0.7)')
      if (l.id.startsWith('x_') && l.id.endsWith('_label')) map.setPaintProperty(l.id, 'text-halo-color', c.halo)
    }
  }
  ink()
  onTheme(ink)
  window.addEventListener('gridmap:layers', ink)
  window.addEventListener('gridmap:reset', () => {
    hide()
    resetState()
    resetExtras(map)
    highlightLine(map, null, undefined)
    document.querySelectorAll('.maplibregl-popup').forEach((p) => p.remove())
    map.flyTo({ center: [-2.5, 54.5], zoom: 5.3, bearing: 0, pitch: 0 })
  })
  window.addEventListener('gridmap:toggle-theme', () => setTheme(map, theme() === 'dark' ? 'light' : 'dark'))
  applySatellite(map)
  onTheme(() => applySatellite(map)) // the theme swap rebuilds basemap layers: put imagery back under the labels
  window.addEventListener('gridmap:toggle-satellite', () => toggleSatellite(map))
  onChange((s) => applyState(map, s))

  map.on('mousemove', 'sites', (e) => {
    const f = e.features?.[0]
    if (!f || f.id === undefined) return
    if (hovered !== null && hovered !== f.id) map.setFeatureState({ source: 'sites', id: hovered }, { hover: false })
    hovered = f.id
    map.setFeatureState({ source: 'sites', id: hovered }, { hover: true })
    map.getCanvas().style.cursor = 'pointer'
  })
  map.on('mouseleave', 'sites', () => {
    if (hovered !== null) map.setFeatureState({ source: 'sites', id: hovered }, { hover: false })
    hovered = null
    map.getCanvas().style.cursor = ''
  })

  map.on('click', (e) => {
    const vis = (id: string) => map.getLayer(id) && map.getLayoutProperty(id, 'visibility') !== 'none'
    const xl = extraLayerIds().filter((id) => !id.includes('_hl') && vis(id))
    const hits = map.queryRenderedFeatures(e.point, { layers: ['sites', 'lv', 'outages', ...xl].filter((id) => vis(id)) })
    const site = pickSite(hits.filter((f) => f.layer.id === 'sites'), e.point)
    const lv = hits.find((f) => f.layer.id === 'lv')
    const out = hits.find((f) => f.layer.id === 'outages')
    // thin lines are hard to hit: look a few pixels around the click for them
    const { x: px, y: py } = e.point
    const lines = xl.filter((id) => map.getLayer(`${id.replace(/_line$/, '')}_hl`))
    // order: points and lines under the cursor, lines near it, then areas (fills cover everything)
    const area = (f: MapGeoJSONFeature) => /_(fill|casing)$/.test(f.layer.id) || f.geometry.type.endsWith('Polygon')
    const x = hits.find((f) => f.layer.id.startsWith('x_') && !area(f)) ?? (lines.length
      ? map.queryRenderedFeatures([[px - 5, py - 5], [px + 5, py + 5]], { layers: lines })[0] : undefined)
      ?? hits.find((f) => f.layer.id.startsWith('x_'))
    highlightLine(map, !site && !lv && !out && x ? x.layer.id : null, x?.id)
    if (site) {
      select({ source: 'sites', id: site.id as number })
      void showSite(String(site.properties.sid))
    } else if (lv) {
      select({ source: lv.layer.id, sourceLayer: lv.layer.id, id: lv.id as string })
      void showLv(String(lv.properties.id), lv.properties,
        lv.geometry.type === 'Point' ? (lv.geometry.coordinates as [number, number]) : undefined)
    } else if (out) {
      outagePopup(out)
    } else if (x) {
      const body = extraPopup(x.layer.id, x.properties)
      if (body) void import('maplibre-gl').then(({ Popup }) =>
        new Popup({ maxWidth: '280px' }).setLngLat(e.lngLat).setDOMContent(body).addTo(map))
    } else {
      hide()
    }
  })

  try {
    const m = await api.manifest()
    applyManifest(map, m, state)
    applyExtras(map, m.extras)
    applyState(map, state)
    window.dispatchEvent(new Event('gridmap:layers'))
    setBuiltAt(m.built_at)
  } catch {
    setBuiltAt(null)
  }
  refreshOutages(map)
  connectLive({
    manifest: (m) => { applyManifest(map, m, state); applyExtras(map, m.extras); applyState(map, state); window.dispatchEvent(new Event('gridmap:layers')) },
    live: (feed) => {
      if (feed === 'outages') refreshOutages(map)
      if (feed === 'national') void refreshNational()
    },
  })
})

initGlossary()
buildControls(map, onSearch)
maybeShowWelcome()
initUpdates()
void nudgeKeys()
void refreshNational()
setInterval(refreshNational, 60_000)

/** The substation the click meant: nearest icon centre, not the first one the map lists (that picked a primary
 * under a NESO ring). Same spot (NESO ring around a DNO GSP): the centre picks the DNO, the ring edge picks NESO. */
function pickSite(hits: MapGeoJSONFeature[], at: { x: number; y: number }): MapGeoJSONFeature | undefined {
  const dist = (f: MapGeoJSONFeature) => {
    if (f.geometry.type !== 'Point') return Infinity
    const p = map.project(f.geometry.coordinates as [number, number])
    return Math.hypot(p.x - at.x, p.y - at.y)
  }
  const ranked = hits.map((f) => ({ f, d: dist(f) })).sort((a, b) => a.d - b.d)
  const best = ranked[0]
  if (!best) return undefined
  const twins = ranked.filter((r) => r.d - best.d < 1.5)
  if (twins.length < 2) return best.f
  const neso = twins.find((r) => r.f.properties.op === 'NESO')
  const dno = twins.find((r) => r.f.properties.op !== 'NESO')
  return best.d > 6 ? (neso ?? best).f : (dno ?? best).f
}

function outagePopup(f: MapGeoJSONFeature) {
  const p = f.properties
  void import('maplibre-gl').then(({ Popup }) => {
    if (f.geometry.type !== 'Point') return
    new Popup({ closeButton: true, maxWidth: '260px' })
      .setLngLat(f.geometry.coordinates as [number, number])
      .setDOMContent(h('div', { class: 'popup' },
        h('strong', {}, `${p.op ?? ''} ${p.kind === 'planned' ? 'planned work' : 'power cut'}`),
        h('div', {}, `Ref ${p.ref ?? '—'} · ${p.status ?? ''}`),
        p.cust ? h('div', {}, `${p.cust} customers affected`) : null,
        p.area ? h('div', { class: 'muted' }, `Postcode area ${p.area} (approximate location)`) : null,
        p.start ? h('div', { class: 'muted' }, `Since ${new Date(String(p.start)).toLocaleString()}`) : null,
        p.etr ? h('div', { class: 'muted' }, `Expected back ${new Date(String(p.etr)).toLocaleString()}`) : null))
      .addTo(map)
  })
}

// Attribution "sources" link -> freshness/licence table
document.addEventListener('click', async (e) => {
  const a = (e.target as HTMLElement).closest('[data-sources]')
  if (!a) return
  e.preventDefault()
  const dlg = h('dialog', { class: 'panel sources' }) as HTMLDialogElement
  dlg.append(h('h2', {}, 'Data sources'), h('p', { class: 'muted' }, 'Loading…'))
  document.body.append(dlg)
  dlg.addEventListener('close', () => dlg.remove())
  dlg.showModal()
  try {
    const rows = await api.sources()
    dlg.replaceChildren(
      h('header', { class: 'd-head' }, h('h2', {}, 'Data sources'),
        h('button', { type: 'button', class: 'close', 'aria-label': 'Close', onclick: () => dlg.close() }, '×')),
      h('div', { class: 'scroll' }, h('table', {},
        h('thead', {}, h('tr', {}, ...['Source', 'Operator', 'Status', 'Rows', 'Data as of', 'Fetched', 'Licence']
          .map((x) => h('th', {}, x)))),
        h('tbody', {}, ...rows.map((r) => h('tr', { title: r.attribution },
          h('td', {}, r.source_id), h('td', {}, r.operator), h('td', { class: `st-${r.status}` }, r.status),
          h('td', {}, r.rows?.toLocaleString() ?? '—'), h('td', {}, r.as_of?.slice(0, 10) ?? '—'),
          h('td', {}, r.fetched_at?.slice(0, 16).replace('T', ' ') ?? '—'), h('td', {}, r.licence)))))),
    )
  } catch {
    dlg.replaceChildren(h('p', {}, 'Could not load sources.'))
  }
})
