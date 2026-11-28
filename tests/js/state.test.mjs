import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import test from 'node:test';

const require = createRequire(import.meta.url);
const stateApi = require('../../src/uk_osint_nexus/web/static/js/state.js');

function makePayload(overrides = {}) {
    return {
        query: 'Acme',
        search_status: 'complete',
        timestamp: '2024-05-01T12:00:00Z',
        total_results: 1,
        companies: [{ company_number: '00000001', company_name: 'Acme Ltd' }],
        officers: [],
        vehicles: [],
        legal_cases: [],
        contracts: [],
        charities: [],
        fca_firms: [],
        fca_individuals: [],
        donations: [],
        crimes: [],
        insolvency_records: [],
        disqualified_directors: [],
        psc_records: [],
        property_transactions: [],
        sanctioned_entities: [],
        food_establishments: [],
        gazette_notices: [],
        cqc_locations: [],
        correlations: [],
        source_outcomes: [],
        errors: {},
        ...overrides,
    };
}

test('out-of-order search responses never overwrite newer search or clear spinner prematurely', () => {
    let s = stateApi.createInitialState();

    // Start search #1
    s = stateApi.reduceAppState(s, { type: 'SEARCH_START', query: 'First' });
    const req1 = s.search.requestId;
    assert.equal(req1, 1);
    assert.equal(s.search.phase, 'loading');

    // Start search #2 before #1 completes
    s = stateApi.reduceAppState(s, { type: 'SEARCH_START', query: 'Second' });
    const req2 = s.search.requestId;
    assert.equal(req2, 2);
    assert.equal(s.search.phase, 'loading');

    // Stale response #1 arrives late -> MUST BE IGNORED
    const data1 = makePayload({ query: 'First' });
    s = stateApi.reduceAppState(s, { type: 'SEARCH_SUCCESS', requestId: req1, data: data1 });
    assert.equal(s.search.phase, 'loading');
    assert.equal(s.search.data, null);

    // Stale error from #1 -> MUST BE IGNORED
    s = stateApi.reduceAppState(s, {
        type: 'SEARCH_ERROR',
        requestId: req1,
        isAbort: false,
        error: 'stale network error',
    });
    assert.equal(s.search.phase, 'loading');
    assert.equal(s.search.error, null);

    // Current response #2 arrives -> accepted cleanly
    const data2 = makePayload({ query: 'Second' });
    s = stateApi.reduceAppState(s, { type: 'SEARCH_SUCCESS', requestId: req2, data: data2 });
    assert.equal(s.search.phase, 'success');
    assert.equal(s.search.data.query, 'Second');
});

test('partial failure enters partial phase and activates first populated tab', () => {
    let s = stateApi.createInitialState();
    s = stateApi.reduceAppState(s, { type: 'SEARCH_START', query: 'Volkov' });

    const partialData = makePayload({
        query: 'Volkov',
        search_status: 'partial',
        companies: [],
        sanctioned_entities: [{ name: 'Alexei Volkov', entity_type: 'Individual' }],
        errors: { gazette: 'HTTP 503' },
    });
    s = stateApi.reduceAppState(s, {
        type: 'SEARCH_SUCCESS',
        requestId: s.search.requestId,
        data: partialData,
    });
    assert.equal(s.search.phase, 'partial');
    assert.equal(s.activeTab, 'sanctions');
    assert.equal(s.search.lastSuccessfulData.query, 'Volkov');
});

test('error never leaves blank screen and cancel restores previous results', () => {
    let s = stateApi.createInitialState();
    s = stateApi.reduceAppState(s, { type: 'SEARCH_START', query: 'Acme' });
    s = stateApi.reduceAppState(s, {
        type: 'SEARCH_SUCCESS',
        requestId: s.search.requestId,
        data: makePayload({ query: 'Acme' }),
    });
    assert.equal(s.search.phase, 'success');

    // Start second search, then cancel -> restores previous results cleanly
    s = stateApi.reduceAppState(s, { type: 'SEARCH_START', query: 'SlowQuery' });
    assert.equal(s.search.phase, 'loading');
    s = stateApi.reduceAppState(s, { type: 'SEARCH_CANCEL' });
    assert.equal(s.search.phase, 'success');
    assert.equal(s.search.data.query, 'Acme');

    // Start third search, fails -> explicit error phase while keeping lastSuccessfulData
    s = stateApi.reduceAppState(s, { type: 'SEARCH_START', query: 'Broken' });
    s = stateApi.reduceAppState(s, {
        type: 'SEARCH_ERROR',
        requestId: s.search.requestId,
        isAbort: false,
        error: 'Gateway Timeout',
    });
    assert.equal(s.search.phase, 'error');
    assert.equal(s.search.error, 'Gateway Timeout');
    assert.equal(s.search.data.query, 'Acme');

    // AbortError is silently ignored
    s = stateApi.reduceAppState(s, { type: 'SEARCH_START', query: 'Aborted' });
    s = stateApi.reduceAppState(s, {
        type: 'SEARCH_ERROR',
        requestId: s.search.requestId,
        isAbort: true,
        error: 'The operation was aborted',
    });
    assert.equal(s.search.phase, 'loading');
});

test('modal reducer drops stale company responses and closes cleanly', () => {
    let s = stateApi.createInitialState();
    s = stateApi.reduceAppState(s, { type: 'MODAL_START', companyNumber: '00000001' });
    const m1 = s.modal.requestId;
    s = stateApi.reduceAppState(s, { type: 'MODAL_START', companyNumber: '00000002' });
    const m2 = s.modal.requestId;

    // Response for company 1 arrives late -> ignored
    s = stateApi.reduceAppState(s, {
        type: 'MODAL_SUCCESS',
        requestId: m1,
        company: { company_number: '00000001' },
    });
    assert.equal(s.modal.phase, 'loading');

    // Response for company 2 arrives -> opens modal
    s = stateApi.reduceAppState(s, {
        type: 'MODAL_SUCCESS',
        requestId: m2,
        company: { company_number: '00000002' },
    });
    assert.equal(s.modal.phase, 'open');
    assert.equal(s.modal.company.company_number, '00000002');

    s = stateApi.reduceAppState(s, { type: 'MODAL_CLOSE' });
    assert.equal(s.modal.phase, 'closed');
});

test('escapeHtml neutralizes single/double quotes and sanitizeUrl blocks javascript:', () => {
    assert.equal(
        stateApi.escapeHtml(`O'Reilly & "Co" <script>`),
        'O&#39;Reilly &amp; &quot;Co&quot; &lt;script&gt;'
    );
    assert.equal(stateApi.sanitizeUrl('https://www.bailii.org/case/1'), 'https://www.bailii.org/case/1');
    assert.equal(stateApi.sanitizeUrl('http://example.com'), 'http://example.com');
    assert.equal(stateApi.sanitizeUrl('javascript:alert(1)'), null);
    assert.equal(stateApi.sanitizeUrl('data:text/html,<script>'), null);
    assert.equal(stateApi.sanitizeUrl(null), null);
});

test('buildSearchParams covers all 17 canonical sources', () => {
    assert.equal(stateApi.SOURCE_CHECKBOX_MAP.length, 17);
    const { params, enabledCount } = stateApi.buildSearchParams('Acme', {}, { max_results: 20 });
    assert.equal(params.get('q'), 'Acme');
    assert.equal(params.get('psc'), 'false');
    assert.equal(params.get('companies'), 'true');
    assert.ok(enabledCount >= 10);
});
