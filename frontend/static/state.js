/**
 * Global application state + constants.
 * Loaded first — all other modules read/write `state`.
 */

const API = '/api';
let state = {
  candidates: [],
  total: 0,
  page: 1,
  perPage: 50,
  query: '',
  exactMatch: false,
  includeInterns: false,
  skipRejected: true,
  anonymize: false,
  showScatter: true,
  sortBy: 'applied_at:desc',
  filters: {},
  facets: {},
  view: 'list', // 'list' or 'detail'
  selectedId: null,
  detail: null,
  evaluations: {},
  vectorWeight: 0.6,
  annotations: [],
  agentFeedback: {},
  scatter: null,       // cached scatter data
  scatterXIdx: 0,
  scatterYIdx: 1,
  // Default axes resolved by key after scatter data loads (see
  // applyPendingAxes in scatter.js). Set here so the URL doesn't
  // need to carry them. Overridden by URL params if present.
  _pendingAxisX: 'application_age',
  _pendingAxisY: 'eval_score',
  scatterColorKey: 'tier',  // dimension for dot color (or 'tier' for screening tier)
  scatterSizeKey: '',       // dimension for dot size (empty = default recency-based)
  scatterWhiskers: false,   // show confidence whiskers on judge axes (off by default)
  scatterFilter: null,      // Set of candidate IDs from shift+drag selection
  scatterPinned: true,  // keep scatter visible on detail view
  scatterSelectedId: null, // selected dot candidate ID
  scatterZoom: null,    // {xMin, xMax, yMin, yMax} or null for auto
  crew: 'v2-default',  // active crew for evaluations
  crews: [],           // available crews
  reputation: null,    // {universities: {name: tier}, companies: {name: tier}}
  detailTierFilter: [],  // tier filter for prev/next navigation in detail view
  recentOnly: !document.body.dataset.demo,
};
