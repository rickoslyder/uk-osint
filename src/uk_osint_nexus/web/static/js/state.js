// Pure UI state machine reducer, request-generation guards, and sanitizers (zero DOM).
// Loaded in the browser via <script src="/static/js/state.js"> and imported in Node 22 tests.

(function (root, factory) {
    const api = factory();
    if (typeof module === 'object' && module.exports) {
        module.exports = api;
    }
    if (root) {
        root.OSINTState = api;
    }
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
    'use strict';

    const TAB_ORDER = Object.freeze([
        'companies',
        'officers',
        'insolvency',
        'disqualified',
        'sanctions',
        'gazette',
        'legal',
        'charities',
        'fca',
        'contracts',
        'donations',
        'vehicles',
        'property',
        'food',
        'cqc',
        'crimes',
        'correlations',
    ]);

    const SOURCE_CHECKBOX_MAP = Object.freeze([
        { key: 'companies', param: 'companies', elementId: 'opt-companies', defaultChecked: true },
        { key: 'vehicles', param: 'vehicles', elementId: 'opt-vehicles', defaultChecked: true },
        { key: 'legal', param: 'legal', elementId: 'opt-legal', defaultChecked: true },
        { key: 'contracts', param: 'contracts', elementId: 'opt-contracts', defaultChecked: true },
        { key: 'charities', param: 'charities', elementId: 'opt-charities', defaultChecked: true },
        { key: 'fca', param: 'fca', elementId: 'opt-fca', defaultChecked: true },
        { key: 'dvla', param: 'dvla', elementId: 'opt-dvla', defaultChecked: true },
        { key: 'electoral', param: 'electoral', elementId: 'opt-electoral', defaultChecked: true },
        { key: 'police', param: 'police', elementId: 'opt-police', defaultChecked: false },
        { key: 'insolvency', param: 'insolvency', elementId: 'opt-insolvency', defaultChecked: true },
        { key: 'disqualified', param: 'disqualified', elementId: 'opt-disqualified', defaultChecked: true },
        { key: 'psc', param: 'psc', elementId: 'opt-psc', defaultChecked: false },
        { key: 'landRegistry', param: 'land_registry', elementId: 'opt-land-registry', defaultChecked: false },
        { key: 'sanctions', param: 'sanctions', elementId: 'opt-sanctions', defaultChecked: true },
        { key: 'food', param: 'food', elementId: 'opt-food', defaultChecked: false },
        { key: 'gazette', param: 'gazette', elementId: 'opt-gazette', defaultChecked: true },
        { key: 'cqc', param: 'cqc', elementId: 'opt-cqc', defaultChecked: false },
    ]);

    function escapeHtml(text) {
        if (text === null || text === undefined) return '';
        return String(text)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function sanitizeUrl(url) {
        if (typeof url !== 'string') return null;
        const trimmed = url.trim();
        const lower = trimmed.toLowerCase();
        if (lower.startsWith('https://') || lower.startsWith('http://')) {
            return trimmed;
        }
        return null;
    }

    function formatApiErrorDetail(detail, fallback = 'Request failed') {
        if (typeof detail === 'string' && detail.trim()) {
            return detail;
        }
        if (Array.isArray(detail)) {
            const messages = detail
                .map((item) => {
                    if (typeof item === 'string') return item;
                    if (item && typeof item === 'object') {
                        const loc = Array.isArray(item.loc) ? item.loc.join('.') : '';
                        const msg = item.msg || item.message || JSON.stringify(item);
                        return loc ? `${loc}: ${msg}` : String(msg);
                    }
                    return String(item);
                })
                .filter(Boolean);
            if (messages.length > 0) {
                return messages.join('; ');
            }
        }
        if (detail && typeof detail === 'object') {
            return detail.msg || detail.message || JSON.stringify(detail);
        }
        return fallback;
    }

    function getTabCounts(data) {
        if (!data || typeof data !== 'object') {
            return Object.fromEntries(TAB_ORDER.map((tab) => [tab, 0]));
        }
        return {
            companies: (data.companies || []).length,
            officers: (data.officers || []).length + (data.psc_records || []).length,
            vehicles: (data.vehicles || []).length,
            legal: (data.legal_cases || []).length,
            contracts: (data.contracts || []).length,
            charities: (data.charities || []).length,
            fca: (data.fca_firms || []).length + (data.fca_individuals || []).length,
            donations: (data.donations || []).length,
            crimes: (data.crimes || []).length,
            correlations: (data.correlations || []).length,
            insolvency: (data.insolvency_records || []).length,
            disqualified: (data.disqualified_directors || []).length,
            sanctions: (data.sanctioned_entities || []).length,
            gazette: (data.gazette_notices || []).length,
            property: (data.property_transactions || []).length,
            food: (data.food_establishments || []).length,
            cqc: (data.cqc_locations || []).length,
        };
    }

    function selectInitialTab(data) {
        const counts = getTabCounts(data);
        for (const tab of TAB_ORDER) {
            if (counts[tab] > 0) {
                return tab;
            }
        }
        return 'companies';
    }

    function buildSearchParams(query, optionValues, extra) {
        const params = new URLSearchParams();
        params.set('q', query);
        let enabledCount = 0;
        for (const entry of SOURCE_CHECKBOX_MAP) {
            const checked =
                optionValues && typeof optionValues[entry.key] === 'boolean'
                    ? optionValues[entry.key]
                    : entry.defaultChecked;
            params.set(entry.param, String(checked));
            if (checked) enabledCount += 1;
        }
        if (extra && typeof extra === 'object') {
            for (const [k, v] of Object.entries(extra)) {
                if (v !== undefined && v !== null) {
                    params.set(k, String(v));
                }
            }
        }
        return { params, enabledCount };
    }

    function createInitialState() {
        return {
            search: {
                phase: 'idle', // 'idle' | 'loading' | 'success' | 'partial' | 'error'
                requestId: 0,
                query: '',
                data: null,
                lastSuccessfulData: null,
                error: null,
            },
            activeTab: 'companies',
            modal: {
                phase: 'closed', // 'closed' | 'loading' | 'open' | 'error'
                requestId: 0,
                companyNumber: null,
                company: null,
                error: null,
            },
        };
    }

    function classifyResponsePhase(data) {
        if (!data || typeof data !== 'object') {
            return 'error';
        }
        const errorCount = Object.keys(data.errors || {}).length;
        const totalResults = Number(data.total_results || 0);
        if (data.search_status === 'failed' && totalResults === 0) {
            return 'error';
        }
        if (data.search_status === 'partial' || errorCount > 0) {
            return 'partial';
        }
        return 'success';
    }

    function reduceAppState(state, action) {
        if (!action || typeof action.type !== 'string') {
            return state;
        }

        switch (action.type) {
            case 'SEARCH_START': {
                const nextRequestId = state.search.requestId + 1;
                return {
                    ...state,
                    search: {
                        phase: 'loading',
                        requestId: nextRequestId,
                        query: String(action.query || ''),
                        data: state.search.data,
                        lastSuccessfulData: state.search.lastSuccessfulData,
                        error: null,
                    },
                };
            }

            case 'SEARCH_SUCCESS': {
                // Guard against out-of-order / stale HTTP responses
                if (action.requestId !== state.search.requestId) {
                    return state;
                }
                const data = action.data;
                const phase = classifyResponsePhase(data);
                if (phase === 'error') {
                    const failedSources = Object.keys((data && data.errors) || {});
                    const errSummary =
                        failedSources.length > 0
                            ? `All selected sources failed (${failedSources.join(', ')})`
                            : 'Search failed across selected sources';
                    const safeData =
                        data && typeof data === 'object' ? data : state.search.lastSuccessfulData;
                    return {
                        ...state,
                        search: {
                            phase: 'error',
                            requestId: state.search.requestId,
                            query: state.search.query,
                            data: safeData,
                            lastSuccessfulData: state.search.lastSuccessfulData,
                            error: errSummary,
                        },
                        activeTab: selectInitialTab(safeData),
                    };
                }
                return {
                    ...state,
                    search: {
                        phase,
                        requestId: state.search.requestId,
                        query: state.search.query,
                        data,
                        lastSuccessfulData: data,
                        error: null,
                    },
                    activeTab: selectInitialTab(data),
                };
            }

            case 'SEARCH_ERROR': {
                // Ignore errors and aborts from superseded/stale requests
                if (action.requestId !== state.search.requestId) {
                    return state;
                }
                if (action.isAbort) {
                    const restored = state.search.lastSuccessfulData;
                    const restoredPhase = restored ? classifyResponsePhase(restored) : 'idle';
                    return {
                        ...state,
                        search: {
                            phase: restoredPhase === 'error' ? 'idle' : restoredPhase,
                            requestId: state.search.requestId,
                            query: state.search.query,
                            data: restored,
                            lastSuccessfulData: restored,
                            error: null,
                        },
                    };
                }
                return {
                    ...state,
                    search: {
                        phase: 'error',
                        requestId: state.search.requestId,
                        query: state.search.query,
                        data: state.search.lastSuccessfulData,
                        lastSuccessfulData: state.search.lastSuccessfulData,
                        error: String(action.error || 'Search request failed'),
                    },
                };
            }

            case 'SEARCH_CANCEL': {
                if (state.search.phase !== 'loading') {
                    return state;
                }
                const restored = state.search.lastSuccessfulData;
                const restoredPhase = restored ? classifyResponsePhase(restored) : 'idle';
                return {
                    ...state,
                    search: {
                        phase: restoredPhase === 'error' ? 'idle' : restoredPhase,
                        requestId: state.search.requestId + 1,
                        query: state.search.query,
                        data: restored,
                        lastSuccessfulData: restored,
                        error: null,
                    },
                };
            }

            case 'SELECT_TAB': {
                const tab = String(action.tab || '');
                if (!TAB_ORDER.includes(tab)) {
                    return state;
                }
                return {
                    ...state,
                    activeTab: tab,
                };
            }

            case 'MODAL_START': {
                return {
                    ...state,
                    modal: {
                        phase: 'loading',
                        requestId: state.modal.requestId + 1,
                        companyNumber: String(action.companyNumber || ''),
                        company: null,
                        error: null,
                    },
                };
            }

            case 'MODAL_SUCCESS': {
                if (action.requestId !== state.modal.requestId) {
                    return state;
                }
                return {
                    ...state,
                    modal: {
                        phase: 'open',
                        requestId: state.modal.requestId,
                        companyNumber: state.modal.companyNumber,
                        company: action.company,
                        error: null,
                    },
                };
            }

            case 'MODAL_ERROR': {
                if (action.requestId !== state.modal.requestId) {
                    return state;
                }
                if (action.isAbort) {
                    return {
                        ...state,
                        modal: {
                            phase: 'closed',
                            requestId: state.modal.requestId,
                            companyNumber: null,
                            company: null,
                            error: null,
                        },
                    };
                }
                return {
                    ...state,
                    modal: {
                        phase: 'error',
                        requestId: state.modal.requestId,
                        companyNumber: state.modal.companyNumber,
                        company: null,
                        error: String(action.error || 'Failed to load company details'),
                    },
                };
            }

            case 'MODAL_CLOSE': {
                return {
                    ...state,
                    modal: {
                        phase: 'closed',
                        requestId: state.modal.requestId + 1,
                        companyNumber: null,
                        company: null,
                        error: null,
                    },
                };
            }

            default:
                return state;
        }
    }

    return {
        TAB_ORDER,
        SOURCE_CHECKBOX_MAP,
        escapeHtml,
        sanitizeUrl,
        formatApiErrorDetail,
        getTabCounts,
        selectInitialTab,
        buildSearchParams,
        createInitialState,
        classifyResponsePhase,
        reduceAppState,
    };
});
